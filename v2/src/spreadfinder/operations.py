"""Durable scheduler and process-role primitives.

The default runtime can observe, schedule, report, and prove missed work, but it
cannot invent market data or enable an external broker. Scan jobs fail closed
until an eligible market-data adapter is deliberately configured.
"""

from __future__ import annotations

import socket
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from spreadfinder.calendar import EntryWindowConfig, IneligibleEventError, USMarketCalendar
from spreadfinder.db.enums import EligibilityState, JobState
from spreadfinder.db.models import (
    AuditLog,
    DurableJob,
    EarningsEventRevision,
    JobAttempt,
    ProviderHealth,
    ReconciliationRun,
    ReportRun,
    RiskState,
)
from spreadfinder.jobs import claim_jobs, complete_job, enqueue_job, fail_job
from spreadfinder.providers.earnings import EarningsEventData


@dataclass(frozen=True, slots=True)
class SchedulerResult:
    event_jobs_created: int
    health_job_created: bool
    eligible_events_seen: int
    scheduling_errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WorkerResult:
    claimed: int
    completed: int
    retried_or_failed: int


@dataclass(frozen=True, slots=True)
class TelemetryPruneResult:
    """Counts of explicitly transient records removed by the retention policy."""

    health_rows: int
    health_job_attempts: int
    health_jobs: int
    disabled_reconciliation_runs: int


_SERVICE_HEALTH_DEDUPE_WINDOW = timedelta(minutes=5)
_SERVICE_HEALTH_RETENTION = timedelta(days=30)
_HEALTH_JOB_RETENTION = timedelta(days=7)
_DISABLED_RECONCILIATION_RETENTION = timedelta(days=30)


def _mutation_rowcount(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def initialize_global_risk_state(
    session: Session,
    *,
    now: datetime,
    actor: str = "deployment_initializer",
) -> tuple[RiskState, bool]:
    """Create the global fail-closed state once; never alter an existing state."""

    existing = session.scalar(
        select(RiskState).where(RiskState.scope == "global").with_for_update()
    )
    if existing is not None:
        return existing, False
    state = RiskState(
        scope="global",
        open_risk=Decimal("0"),
        new_risk_today=Decimal("0"),
        active_kill_switch=True,
        reason="initial fail-closed deployment state",
        changed_by=actor,
    )
    session.add(state)
    session.flush()
    session.add(
        AuditLog(
            actor=actor,
            action="risk_state.initialized_fail_closed",
            object_type="risk_state",
            object_id=str(state.id),
            details={
                "scope": "global",
                "active_kill_switch": True,
                "initialized_at": now.isoformat(),
            },
        )
    )
    session.flush()
    return state, True


def _event_data(revision: EarningsEventRevision) -> EarningsEventData:
    return EarningsEventData(
        logical_event_id=revision.logical_event_id,
        symbol=revision.symbol,
        provider=revision.provider,
        provider_event_id=revision.provider_event_id,
        scheduled_date=revision.scheduled_date,
        scheduled_release_at=revision.scheduled_release_at,
        session=revision.session,
        confirmation=revision.confirmation,
        source_observed_at=revision.source_observed_at,
        first_seen_at=revision.first_seen_at,
        evidence=revision.evidence_metadata,
        raw_payload_hash=revision.raw_payload_hash,
        sanitized_payload=revision.sanitized_payload or {},
        fiscal_period=revision.fiscal_period,
        source_revision=revision.source_revision,
    )


def _minute_bucket(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(second=0, microsecond=0)


def schedule_due_work(
    session: Session,
    *,
    now: datetime,
    calendar: USMarketCalendar | None = None,
    window: EntryWindowConfig | None = None,
) -> SchedulerResult:
    """Insert idempotent event jobs and a minute-bucketed health probe."""

    if now.tzinfo is None:
        raise ValueError("scheduler timestamp must be timezone-aware")
    active_calendar = calendar or USMarketCalendar()
    active_window = window or EntryWindowConfig()
    revisions = list(
        session.scalars(
            select(EarningsEventRevision)
            .where(
                EarningsEventRevision.superseded_at.is_(None),
                EarningsEventRevision.eligibility_state == EligibilityState.ELIGIBLE,
                EarningsEventRevision.scheduled_date
                >= (now.astimezone(UTC) - timedelta(days=2)).date(),
                EarningsEventRevision.scheduled_date
                <= (now.astimezone(UTC) + timedelta(days=30)).date(),
            )
            .order_by(EarningsEventRevision.scheduled_date, EarningsEventRevision.symbol)
        )
    )
    created = 0
    errors: list[str] = []
    for revision in revisions:
        try:
            schedule = active_calendar.entry_schedule(_event_data(revision), active_window)
        except (IneligibleEventError, ValueError) as exc:
            errors.append(f"{revision.id}:{type(exc).__name__}")
            continue
        payload: dict[str, Any] = {
            "event_revision_id": str(revision.id),
            "logical_event_id": str(revision.logical_event_id),
            "symbol": revision.symbol,
            "scan_start_at": schedule.scan_start_at.isoformat(),
            "order_start_at": schedule.order_start_at.isoformat(),
            "order_deadline_at": schedule.order_deadline_at.isoformat(),
        }
        created += int(
            enqueue_job(
                session,
                job_type="scan_event",
                idempotency_key=f"scan:{revision.id}:{schedule.scan_start_at.isoformat()}",
                payload=payload,
                due_at=schedule.scan_start_at,
                priority=20,
                max_attempts=1,
            )
        )
        for label, due_at in (
            ("scan_window", schedule.scan_start_at),
            ("submission_window", schedule.order_start_at),
        ):
            created += int(
                enqueue_job(
                    session,
                    job_type="revalidate_event",
                    idempotency_key=f"revalidate:{revision.id}:{label}:{due_at.isoformat()}",
                    payload={**payload, "checkpoint": label},
                    due_at=due_at,
                    priority=10,
                    max_attempts=3,
                )
            )
    bucket = _minute_bucket(now)
    health_created = enqueue_job(
        session,
        job_type="system_health_probe",
        idempotency_key=f"health:{bucket.isoformat()}",
        payload={"scheduled_at": bucket.isoformat()},
        due_at=now,
        priority=100,
        max_attempts=3,
    )
    return SchedulerResult(created, health_created, len(revisions), tuple(errors))


def record_service_health(
    session: Session,
    *,
    service: str,
    now: datetime,
    status: str = "healthy",
    details: dict[str, Any] | None = None,
) -> ProviderHealth:
    """Record a heartbeat while coalescing repetitive operational telemetry.

    A status transition always creates a new row. Repeated healthy/disabled
    observations, or repeated failures with the same error type, share one
    five-minute row and retain a failure count. This bounds high-frequency
    process telemetry without deleting broker, market-data, earnings, backup,
    or audit ledgers.
    """

    normalized_details = details or {}
    earliest = now - _SERVICE_HEALTH_DEDUPE_WINDOW
    existing = session.scalar(
        select(ProviderHealth)
        .where(
            ProviderHealth.provider == f"service:{service}",
            ProviderHealth.status == status,
            ProviderHealth.checked_at >= earliest,
            ProviderHealth.checked_at <= now,
        )
        .order_by(ProviderHealth.checked_at.desc(), ProviderHealth.id.desc())
        .limit(1)
    )
    can_coalesce = existing is not None and (
        status in {"healthy", "disabled"}
        or existing.details.get("error_type") == normalized_details.get("error_type")
    )
    if can_coalesce and existing is not None:
        existing.checked_at = now
        existing.details = normalized_details
        if status not in {"healthy", "disabled"}:
            existing.failure_count += 1
        session.flush()
        return existing
    row = ProviderHealth(
        provider=f"service:{service}",
        checked_at=now,
        status=status,
        latency_ms=None,
        failure_count=0 if status in {"healthy", "disabled"} else 1,
        details=normalized_details,
    )
    session.add(row)
    session.flush()
    return row


def prune_operational_telemetry(
    session: Session,
    *,
    now: datetime,
) -> TelemetryPruneResult:
    """Apply retention only to reconstructable, non-audit operational rows.

    Degraded service health, failed health jobs, provider observations, broker
    events, audit logs, and real reconciliation results are retained. Completed
    heartbeat jobs and routine healthy/disabled process observations can be
    reconstructed from retained status transitions and reports.
    """

    if now.tzinfo is None:
        raise ValueError("telemetry retention timestamp must be timezone-aware")
    health_cutoff = now - _SERVICE_HEALTH_RETENTION
    jobs_cutoff = now - _HEALTH_JOB_RETENTION
    reconciliation_cutoff = now - _DISABLED_RECONCILIATION_RETENTION

    health_result = session.execute(
        delete(ProviderHealth).where(
            ProviderHealth.provider.like("service:%"),
            ProviderHealth.status.in_({"healthy", "disabled"}),
            ProviderHealth.checked_at < health_cutoff,
        )
    )
    completed_health_ids = select(DurableJob.id).where(
        DurableJob.job_type == "system_health_probe",
        DurableJob.state == JobState.COMPLETED,
        DurableJob.completed_at.is_not(None),
        DurableJob.completed_at < jobs_cutoff,
    )
    attempt_result = session.execute(
        delete(JobAttempt).where(JobAttempt.job_id.in_(completed_health_ids))
    )
    job_result = session.execute(delete(DurableJob).where(DurableJob.id.in_(completed_health_ids)))
    reconciliation_result = session.execute(
        delete(ReconciliationRun).where(
            ReconciliationRun.status == "skipped_broker_disabled",
            ReconciliationRun.completed_at.is_not(None),
            ReconciliationRun.completed_at < reconciliation_cutoff,
        )
    )
    session.flush()
    return TelemetryPruneResult(
        health_rows=_mutation_rowcount(health_result),
        health_job_attempts=_mutation_rowcount(attempt_result),
        health_jobs=_mutation_rowcount(job_result),
        disabled_reconciliation_runs=_mutation_rowcount(reconciliation_result),
    )


def _event_revision_current_and_eligible(session: Session, payload: dict[str, Any]) -> bool:
    revision_id = payload.get("event_revision_id")
    if not isinstance(revision_id, str):
        return False
    try:
        parsed_revision_id = uuid.UUID(revision_id)
    except ValueError:
        return False
    revision = session.get(EarningsEventRevision, parsed_revision_id)
    return bool(
        revision is not None
        and revision.superseded_at is None
        and revision.eligibility_state is EligibilityState.ELIGIBLE
    )


def process_due_jobs(
    session: Session,
    *,
    now: datetime,
    worker_id: str | None = None,
    limit: int = 10,
) -> WorkerResult:
    """Claim and dispatch a bounded batch without any external broker mutation."""

    identity = worker_id or f"{socket.gethostname()}:{id(session)}"
    jobs = claim_jobs(session, worker_id=identity, now=now, limit=limit)
    completed = 0
    failed = 0
    for job in jobs:
        if job.job_type == "system_health_probe":
            record_service_health(
                session,
                service="worker",
                now=now,
                details={"job_id": str(job.id), "worker_id": identity},
            )
            complete_job(session, job, now=now)
            completed += 1
        elif job.job_type == "revalidate_event":
            if _event_revision_current_and_eligible(session, job.payload):
                complete_job(session, job, now=now)
                completed += 1
            else:
                fail_job(
                    session,
                    job,
                    error="event revision is no longer current and eligible",
                    retry_at=now + timedelta(minutes=1),
                    now=now,
                )
                failed += 1
        elif job.job_type == "scan_event":
            deadline_text = job.payload.get("order_deadline_at")
            if isinstance(deadline_text, str) and now >= datetime.fromisoformat(deadline_text):
                error = "scan deadline missed before an eligible market-data adapter was available"
            else:
                error = "no eligible market-data adapter configured; scan failed closed"
            fail_job(
                session,
                job,
                error=error,
                retry_at=now + timedelta(minutes=1),
                now=now,
            )
            failed += 1
        else:
            fail_job(
                session,
                job,
                error=f"unsupported durable job type: {job.job_type}",
                retry_at=now + timedelta(minutes=1),
                now=now,
            )
            failed += 1
    return WorkerResult(len(jobs), completed, failed)


def record_disabled_reconciliation(session: Session, *, now: datetime) -> ReconciliationRun:
    """Persist why reconciliation did not contact an externally disabled broker."""

    row = session.scalar(
        select(ReconciliationRun)
        .where(
            ReconciliationRun.broker_adapter == "disabled",
            ReconciliationRun.status == "skipped_broker_disabled",
            ReconciliationRun.started_at >= now - _SERVICE_HEALTH_DEDUPE_WINDOW,
            ReconciliationRun.started_at <= now,
        )
        .order_by(ReconciliationRun.started_at.desc(), ReconciliationRun.id.desc())
        .limit(1)
    )
    if row is None:
        row = ReconciliationRun(
            broker_adapter="disabled",
            paper_account="unconfigured",
            started_at=now,
            completed_at=now,
            status="skipped_broker_disabled",
            discrepancies=[],
            evidence_hash=None,
        )
        session.add(row)
    else:
        row.completed_at = now
    record_service_health(
        session,
        service="reconciler",
        now=now,
        status="disabled",
        details={"reason": "broker_adapter_disabled", "external_request_performed": False},
    )
    session.flush()
    return row


def operational_counts(session: Session) -> dict[str, int]:
    """Small non-sensitive readiness counters shared by CLI and dashboard."""

    return {
        "pending_jobs": int(
            session.scalar(
                select(func.count())
                .select_from(DurableJob)
                .where(DurableJob.state.in_([JobState.PENDING, JobState.RETRY, JobState.LEASED]))
            )
            or 0
        ),
        "terminal_failed_jobs": int(
            session.scalar(
                select(func.count())
                .select_from(DurableJob)
                .where(DurableJob.state == JobState.TERMINAL_FAILED)
            )
            or 0
        ),
    }


def persist_report_if_absent(
    session: Session,
    *,
    report: dict[str, Any],
    period_start: datetime,
    period_end: datetime,
) -> ReportRun:
    """Persist one immutable report for an exact type and period."""

    report_type = report.get("report_type")
    if not isinstance(report_type, str) or not report_type:
        raise ValueError("report payload requires a report_type")
    existing = session.scalar(
        select(ReportRun).where(
            ReportRun.report_type == report_type,
            ReportRun.period_start == period_start,
            ReportRun.period_end == period_end,
        )
    )
    if existing is not None:
        return existing
    raw_limitations = report.get("limitations", [])
    limitations = (
        [str(item) for item in raw_limitations] if isinstance(raw_limitations, list) else []
    )
    row = ReportRun(
        report_type=report_type,
        period_start=period_start,
        period_end=period_end,
        status="complete",
        result=report,
        limitations=limitations,
    )
    session.add(row)
    session.flush()
    return row
