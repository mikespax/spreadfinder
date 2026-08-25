"""Authenticated, read-only FastAPI dashboard for paper research."""

from __future__ import annotations

import hmac
import shutil
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, aliased, sessionmaker

from spreadfinder.config import Settings, get_settings
from spreadfinder.db.enums import JobState
from spreadfinder.db.models import (
    BrokerEvent,
    Candidate,
    DurableJob,
    EarningsEventRevision,
    JobAttempt,
    KillSwitchEvent,
    OptionLegSnapshot,
    OrderIntent,
    Position,
    PositionMark,
    ProviderHealth,
    ReconciliationRun,
    ReportRun,
    RiskState,
    Signal,
)
from spreadfinder.db.session import build_session_factory
from spreadfinder.reports import Report, build_daily_report, build_weekly_report

PAPER_BANNER = "PAPER RESEARCH ONLY — NO LIVE TRADING"
_PACKAGE_DIR = Path(__file__).resolve().parent
_TEMPLATES = Jinja2Templates(directory=str(_PACKAGE_DIR / "templates"))
_SCHEDULER_EXPECTED_INTERVAL_SECONDS = 30
_SERVICE_HEALTH_MAX_AGE_SECONDS = {
    "service:scheduler": 90,
    "service:worker": 90,
    "service:reconciler": 90,
    "service:reporter": 180,
}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else _utc(value).isoformat()


def _count(session: Session, statement: Any) -> int:
    return int(session.scalar(statement) or 0)


def _latest_provider_health(session: Session) -> dict[str, ProviderHealth]:
    """Fetch one latest row for every provider without a global row limit."""

    names = list(session.scalars(select(ProviderHealth.provider).distinct()))
    latest: dict[str, ProviderHealth] = {}
    for name in names:
        row = session.scalar(
            select(ProviderHealth)
            .where(ProviderHealth.provider == name)
            .order_by(ProviderHealth.checked_at.desc(), ProviderHealth.id.desc())
            .limit(1)
        )
        if row is not None:
            latest[name] = row
    return latest


def _health_age_seconds(item: ProviderHealth, now: datetime) -> float:
    return max(0.0, (now - _utc(item.checked_at)).total_seconds())


def _effective_health_status(
    item: ProviderHealth,
    now: datetime,
    *,
    maximum_age_seconds: int,
) -> str:
    if _health_age_seconds(item, now) > maximum_age_seconds:
        return "stale"
    return item.status


def _aggregate_provider_health(
    items: list[ProviderHealth],
    now: datetime,
    *,
    maximum_age_seconds: int,
) -> str:
    if not items:
        return "unknown_no_recent_check"
    statuses = {
        _effective_health_status(item, now, maximum_age_seconds=maximum_age_seconds)
        for item in items
    }
    if "stale" in statuses:
        return "stale"
    return "healthy" if statuses <= {"healthy", "ok"} else "degraded"


def _database_session(request: Request) -> Iterator[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        yield session


DatabaseSession = Annotated[Session, Depends(_database_session)]


def system_health_snapshot(session: Session, settings: Settings, now: datetime) -> dict[str, Any]:
    """Return a sanitized operational view without contacting any provider or broker."""

    current = _utc(now)
    risks = list(session.scalars(select(RiskState).order_by(RiskState.scope)))
    current_kills = [risk for risk in risks if risk.active_kill_switch]
    reconciliation = session.scalar(
        select(ReconciliationRun).order_by(ReconciliationRun.started_at.desc()).limit(1)
    )
    latest_attempt = session.scalar(
        select(JobAttempt).order_by(JobAttempt.started_at.desc()).limit(1)
    )
    latest_providers = _latest_provider_health(session)
    broker_checks = [item for name, item in latest_providers.items() if name.startswith("broker:")]
    market_data_checks = [
        item for name, item in latest_providers.items() if name.startswith("market_data:")
    ]
    earnings_checks = [
        item for name, item in latest_providers.items() if name.startswith("earnings:")
    ]
    queue_counts = {
        state.value: _count(
            session,
            select(func.count()).select_from(DurableJob).where(DurableJob.state == state),
        )
        for state in JobState
    }
    overdue = list(
        session.scalars(
            select(DurableJob).where(
                DurableJob.state.in_({JobState.PENDING, JobState.RETRY}),
                DurableJob.next_attempt_at < current,
            )
        )
    )
    oldest_due_job_lag = (
        max((current - _utc(item.next_attempt_at)).total_seconds() for item in overdue)
        if overdue
        else 0.0
    )
    scheduler_row = latest_providers.get("service:scheduler")
    scheduler_age = None if scheduler_row is None else _health_age_seconds(scheduler_row, current)
    scheduler_lag = (
        -1.0
        if scheduler_age is None
        else max(0.0, scheduler_age - _SCHEDULER_EXPECTED_INTERVAL_SECONDS)
    )
    if scheduler_row is None:
        scheduler_health = "unknown_no_heartbeat"
    elif (
        scheduler_age is not None
        and scheduler_age > _SERVICE_HEALTH_MAX_AGE_SECONDS["service:scheduler"]
    ):
        scheduler_health = "dead"
    elif scheduler_row.status not in {"healthy", "ok"}:
        scheduler_health = scheduler_row.status
    else:
        scheduler_health = "healthy"
    disk = shutil.disk_usage("/")
    disk_used_percent = round((disk.used / disk.total) * 100, 2) if disk.total else 100.0
    last_reconciliation_at = (
        None
        if reconciliation is None
        else (reconciliation.completed_at or reconciliation.started_at)
    )
    reconciliation_age = (
        None
        if last_reconciliation_at is None
        else max(0.0, (current - _utc(last_reconciliation_at)).total_seconds())
    )
    reconciliation_status = (
        None
        if reconciliation is None
        else (
            "stale"
            if reconciliation_age is not None
            and reconciliation_age > settings.reconciliation_max_age_seconds
            else reconciliation.status
        )
    )
    return {
        "execution_mode": settings.execution_mode.value,
        "broker_level": settings.broker_level.value,
        "external_paper_order_gate": settings.allow_external_paper_orders,
        "paper_account_allowlist_configured": bool(settings.paper_account_allowlist),
        "deployment_kill_switch": settings.deployment_kill_switch,
        "database_kill_switches": [
            {"scope": item.scope, "reason": item.reason, "changed_by": item.changed_by}
            for item in current_kills
        ],
        "open_risk": [
            {
                "scope": item.scope,
                "open_risk": str(item.open_risk),
                "new_risk_today": str(item.new_risk_today),
            }
            for item in risks
        ],
        "providers": [
            {
                "provider": item.provider,
                "status": _effective_health_status(
                    item,
                    current,
                    maximum_age_seconds=_SERVICE_HEALTH_MAX_AGE_SECONDS.get(
                        item.provider, settings.reconciliation_max_age_seconds
                    ),
                ),
                "observed_status": item.status,
                "checked_at": _iso(item.checked_at),
                "age_seconds": round(_health_age_seconds(item, current), 3),
                "latency_ms": item.latency_ms,
                "failure_count": item.failure_count,
            }
            for item in sorted(latest_providers.values(), key=lambda row: row.provider)
        ],
        "broker_health": _aggregate_provider_health(
            broker_checks,
            current,
            maximum_age_seconds=settings.reconciliation_max_age_seconds,
        ),
        "market_data_health": _aggregate_provider_health(
            market_data_checks,
            current,
            maximum_age_seconds=settings.reconciliation_max_age_seconds,
        ),
        "earnings_provider_health": _aggregate_provider_health(
            earnings_checks,
            current,
            maximum_age_seconds=settings.reconciliation_max_age_seconds,
        ),
        "scheduler_health": scheduler_health,
        "scheduler_lag_seconds": round(scheduler_lag, 3),
        "oldest_due_job_lag_seconds": round(oldest_due_job_lag, 3),
        "job_queue": queue_counts,
        "worker_last_attempt_at": None
        if latest_attempt is None
        else _iso(latest_attempt.started_at),
        "worker_health": (
            (
                "dead"
                if _health_age_seconds(latest_providers["service:worker"], current)
                > _SERVICE_HEALTH_MAX_AGE_SECONDS["service:worker"]
                else latest_providers["service:worker"].status
            )
            if "service:worker" in latest_providers
            else ("unknown_no_heartbeat" if latest_attempt is None else "last_activity_only")
        ),
        "last_reconciliation_at": _iso(last_reconciliation_at),
        "last_reconciliation_age_seconds": (
            None if reconciliation_age is None else round(reconciliation_age, 3)
        ),
        "last_reconciliation_status": reconciliation_status,
        "last_reconciliation_observed_status": (
            None if reconciliation is None else reconciliation.status
        ),
        "database_backup_status": (
            "unknown_no_backup_record"
            if "backup" not in latest_providers
            else (
                "stale"
                if (current - _utc(latest_providers["backup"].checked_at)).total_seconds()
                > settings.backup_max_age_seconds
                else latest_providers["backup"].status
            )
        ),
        "disk_used_percent": disk_used_percent,
        "disk_warning": disk_used_percent >= settings.disk_warning_percent,
        "observed_at": current.isoformat(),
    }


def create_app(
    *,
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> FastAPI:
    """Create the fail-closed private dashboard application."""

    active_settings = settings or get_settings()
    sessions = session_factory or build_session_factory(active_settings)
    app = FastAPI(
        title="Spreadfinder Paper Research",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        debug=False,
    )
    app.state.settings = active_settings
    app.state.session_factory = sessions
    app.mount("/static", StaticFiles(directory=str(_PACKAGE_DIR / "static")), name="static")

    def require_dashboard_access(request: Request) -> None:
        configured = active_settings.dashboard_token
        if configured is None or not configured.get_secret_value():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="private dashboard access is not configured",
            )
        authorization = request.headers.get("authorization", "")
        scheme, separator, supplied = authorization.partition(" ")
        valid = (
            bool(separator)
            and scheme.casefold() == "bearer"
            and hmac.compare_digest(supplied, configured.get_secret_value())
        )
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )

    protected = [Depends(require_dashboard_access)]

    def render(request: Request, name: str, context: dict[str, Any]) -> HTMLResponse:
        return _TEMPLATES.TemplateResponse(
            request=request,
            name=name,
            context={
                "banner": PAPER_BANNER,
                "execution_mode": active_settings.execution_mode.value,
                **context,
            },
        )

    @app.get("/healthz")
    def liveness() -> dict[str, object]:
        return {"status": "ok", "paper_only": True}

    @app.get("/readyz")
    def readiness(session: DatabaseSession) -> dict[str, object]:
        try:
            session.execute(text("SELECT 1"))
        except Exception as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="database unavailable",
            ) from error
        return {"status": "ready", "paper_only": True}

    @app.get("/", response_class=HTMLResponse, dependencies=protected)
    def overview(request: Request, session: DatabaseSession) -> HTMLResponse:
        health = system_health_snapshot(session, active_settings, datetime.now(UTC))
        counts = {
            "current_events": _count(
                session,
                select(func.count())
                .select_from(EarningsEventRevision)
                .where(EarningsEventRevision.superseded_at.is_(None)),
            ),
            "candidates": _count(session, select(func.count()).select_from(Candidate)),
            "order_intents": _count(session, select(func.count()).select_from(OrderIntent)),
            "open_positions": _count(
                session,
                select(func.count()).select_from(Position).where(Position.open_quantity > 0),
            ),
        }
        return render(request, "overview.html", {"health": health, "counts": counts})

    @app.get("/events", response_class=HTMLResponse, dependencies=protected)
    def events_page(request: Request, session: DatabaseSession) -> HTMLResponse:
        rows = list(
            session.scalars(
                select(EarningsEventRevision)
                .order_by(
                    EarningsEventRevision.scheduled_date,
                    EarningsEventRevision.symbol,
                    EarningsEventRevision.revision_number.desc(),
                )
                .limit(500)
            )
        )
        return render(request, "events.html", {"events": rows})

    @app.get("/candidates", response_class=HTMLResponse, dependencies=protected)
    def candidates_page(request: Request, session: DatabaseSession) -> HTMLResponse:
        short_leg = aliased(OptionLegSnapshot)
        long_leg = aliased(OptionLegSnapshot)
        rows = list(
            session.execute(
                select(Candidate, short_leg, long_leg, EarningsEventRevision, Signal)
                .join(short_leg, Candidate.short_leg_id == short_leg.id)
                .join(long_leg, Candidate.long_leg_id == long_leg.id)
                .join(
                    EarningsEventRevision, Candidate.event_revision_id == EarningsEventRevision.id
                )
                .outerjoin(Signal, Signal.candidate_id == Candidate.id)
                .order_by(Candidate.created_at.desc(), Candidate.id)
                .limit(500)
            )
        )
        return render(request, "candidates.html", {"candidates": rows})

    @app.get("/orders", response_class=HTMLResponse, dependencies=protected)
    def orders_page(request: Request, session: DatabaseSession) -> HTMLResponse:
        intents = list(
            session.scalars(select(OrderIntent).order_by(OrderIntent.created_at.desc()).limit(500))
        )
        history: dict[str, list[BrokerEvent]] = defaultdict(list)
        if intents:
            events = session.scalars(
                select(BrokerEvent)
                .where(BrokerEvent.order_intent_id.in_([item.id for item in intents]))
                .order_by(BrokerEvent.occurred_at, BrokerEvent.id)
            )
            for event in events:
                if event.order_intent_id is not None:
                    history[str(event.order_intent_id)].append(event)
        return render(
            request,
            "orders.html",
            {"orders": intents, "history": history},
        )

    @app.get("/positions", response_class=HTMLResponse, dependencies=protected)
    def positions_page(request: Request, session: DatabaseSession) -> HTMLResponse:
        positions = list(
            session.scalars(select(Position).order_by(Position.opened_at.desc()).limit(500))
        )
        marks: dict[str, PositionMark] = {}
        counterfactuals: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for position in positions:
            mark = session.scalar(
                select(PositionMark)
                .where(PositionMark.position_id == position.id)
                .order_by(PositionMark.marked_at.desc())
                .limit(1)
            )
            if mark is not None:
                marks[str(position.id)] = mark
        reports = session.scalars(
            select(ReportRun)
            .where(ReportRun.report_type == "counterfactual")
            .order_by(ReportRun.period_end.desc())
            .limit(1000)
        )
        for report in reports:
            position_id = report.result.get("position_id")
            outcomes = report.result.get("outcomes")
            if isinstance(position_id, str) and isinstance(outcomes, list):
                counterfactuals[position_id].extend(
                    item for item in outcomes if isinstance(item, dict)
                )
        return render(
            request,
            "positions.html",
            {"positions": positions, "marks": marks, "counterfactuals": counterfactuals},
        )

    @app.get("/reports", response_class=HTMLResponse, dependencies=protected)
    def reports_page(request: Request, session: DatabaseSession) -> HTMLResponse:
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        daily = build_daily_report(
            session,
            period_start=day_start,
            period_end=day_start + timedelta(days=1),
            generated_at=now,
        )
        weekly = build_weekly_report(
            session, period_start=day_start - timedelta(days=7), period_end=now, generated_at=now
        )
        return render(request, "reports.html", {"daily": daily, "weekly": weekly})

    @app.get("/api/reports/daily", dependencies=protected)
    def daily_report_api(
        period_start: datetime,
        period_end: datetime,
        session: DatabaseSession,
    ) -> Report:
        try:
            return build_daily_report(session, period_start=period_start, period_end=period_end)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/reports/weekly", dependencies=protected)
    def weekly_report_api(
        period_start: datetime,
        period_end: datetime,
        session: DatabaseSession,
    ) -> Report:
        try:
            return build_weekly_report(session, period_start=period_start, period_end=period_end)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/metrics", response_class=PlainTextResponse, dependencies=protected)
    def metrics(session: DatabaseSession) -> str:
        health = system_health_snapshot(session, active_settings, datetime.now(UTC))
        active_kills = len(health["database_kill_switches"])
        queue = health["job_queue"]
        return "\n".join(
            (
                "# HELP spreadfinder_info Paper research build information.",
                "# TYPE spreadfinder_info gauge",
                (f'spreadfinder_info{{execution_mode="{active_settings.execution_mode.value}"}} 1'),
                "# HELP spreadfinder_kill_switch_active Active database kill switches.",
                "# TYPE spreadfinder_kill_switch_active gauge",
                f"spreadfinder_kill_switch_active {active_kills}",
                (
                    "# HELP spreadfinder_scheduler_lag_seconds "
                    "Scheduler heartbeat delay beyond target."
                ),
                "# TYPE spreadfinder_scheduler_lag_seconds gauge",
                f"spreadfinder_scheduler_lag_seconds {health['scheduler_lag_seconds']}",
                "# HELP spreadfinder_oldest_due_job_lag_seconds Oldest runnable job lag.",
                "# TYPE spreadfinder_oldest_due_job_lag_seconds gauge",
                (f"spreadfinder_oldest_due_job_lag_seconds {health['oldest_due_job_lag_seconds']}"),
                "# HELP spreadfinder_job_queue_depth Durable jobs not terminal.",
                "# TYPE spreadfinder_job_queue_depth gauge",
                "spreadfinder_job_queue_depth "
                f"{sum(int(queue[state]) for state in ('pending', 'retry', 'leased'))}",
                "# HELP spreadfinder_disk_used_percent Root filesystem used percentage.",
                "# TYPE spreadfinder_disk_used_percent gauge",
                f"spreadfinder_disk_used_percent {health['disk_used_percent']}",
                "",
            )
        )

    @app.get("/kill-switches", response_class=HTMLResponse, dependencies=protected)
    def kill_switches_page(request: Request, session: DatabaseSession) -> HTMLResponse:
        states = list(session.scalars(select(RiskState).order_by(RiskState.scope)))
        events = list(
            session.scalars(
                select(KillSwitchEvent).order_by(KillSwitchEvent.created_at.desc()).limit(500)
            )
        )
        return render(
            request,
            "kill_switches.html",
            {"states": states, "kill_events": events},
        )

    return app
