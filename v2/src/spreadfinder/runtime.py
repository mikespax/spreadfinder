"""Long-running process roles backed by PostgreSQL rather than process memory."""

from __future__ import annotations

import shutil
import signal
import time
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import uvicorn

from spreadfinder.config import BrokerOperationalLevel, Settings
from spreadfinder.db.session import session_scope
from spreadfinder.observability import get_logger
from spreadfinder.operations import (
    persist_report_if_absent,
    process_due_jobs,
    prune_operational_telemetry,
    record_disabled_reconciliation,
    record_service_health,
    schedule_due_work,
)


class ServiceRole(StrEnum):
    API = "api"
    SCHEDULER = "scheduler"
    WORKER = "worker"
    RECONCILER = "reconciler"
    REPORTER = "reporter"


class _StopState:
    requested = False


def _request_stop(_signum: int, _frame: object) -> None:
    _StopState.requested = True


def _run_once(role: ServiceRole, settings: Settings) -> dict[str, object]:
    now = datetime.now(UTC)
    with session_scope(settings) as session:
        if role is ServiceRole.SCHEDULER:
            prune_result = prune_operational_telemetry(session, now=now)
            scheduler_result = schedule_due_work(session, now=now)
            record_service_health(
                session,
                service="scheduler",
                now=now,
                status="degraded" if scheduler_result.scheduling_errors else "healthy",
                details={
                    "event_jobs_created": scheduler_result.event_jobs_created,
                    "eligible_events_seen": scheduler_result.eligible_events_seen,
                    "scheduling_errors": len(scheduler_result.scheduling_errors),
                    "telemetry_rows_pruned": (
                        prune_result.health_rows
                        + prune_result.health_job_attempts
                        + prune_result.health_jobs
                        + prune_result.disabled_reconciliation_runs
                    ),
                },
            )
            return {
                "event_jobs_created": scheduler_result.event_jobs_created,
                "health_job_created": scheduler_result.health_job_created,
                "eligible_events_seen": scheduler_result.eligible_events_seen,
                "telemetry_rows_pruned": (
                    prune_result.health_rows
                    + prune_result.health_job_attempts
                    + prune_result.health_jobs
                    + prune_result.disabled_reconciliation_runs
                ),
            }
        if role is ServiceRole.WORKER:
            worker_result = process_due_jobs(session, now=now)
            return {
                "claimed": worker_result.claimed,
                "completed": worker_result.completed,
                "retried_or_failed": worker_result.retried_or_failed,
            }
        if role is ServiceRole.RECONCILER:
            if settings.broker_level is not BrokerOperationalLevel.DISABLED:
                record_service_health(
                    session,
                    service="reconciler",
                    now=now,
                    status="degraded",
                    details={
                        "reason": "external reconciliation requires explicit owner configuration",
                        "external_request_performed": False,
                    },
                )
                return {"status": "external_reconciliation_not_authorized"}
            record_disabled_reconciliation(session, now=now)
            return {"status": "broker_disabled", "external_request_performed": False}
        if role is ServiceRole.REPORTER:
            from spreadfinder.reports import build_daily_report, build_weekly_report

            disk = shutil.disk_usage("/")
            disk_used_percent = int((disk.used * 100) / disk.total)
            status = "degraded" if disk_used_percent >= settings.disk_warning_percent else "healthy"
            day_end = now.replace(hour=0, minute=0, second=0, microsecond=0)
            day_start = day_end - timedelta(days=1)
            week_end = day_end - timedelta(days=day_end.weekday())
            week_start = week_end - timedelta(days=7)
            daily_run = persist_report_if_absent(
                session,
                report=build_daily_report(
                    session,
                    period_start=day_start,
                    period_end=day_end,
                    generated_at=now,
                ),
                period_start=day_start,
                period_end=day_end,
            )
            weekly_run = persist_report_if_absent(
                session,
                report=build_weekly_report(
                    session,
                    period_start=week_start,
                    period_end=week_end,
                    generated_at=now,
                ),
                period_start=week_start,
                period_end=week_end,
            )
            record_service_health(
                session,
                service="reporter",
                now=now,
                status=status,
                details={
                    "disk_used_percent": disk_used_percent,
                    "disk_warning_percent": settings.disk_warning_percent,
                    "daily_report_run_id": str(daily_run.id),
                    "weekly_report_run_id": str(weekly_run.id),
                },
            )
            return {
                "status": status,
                "disk_used_percent": disk_used_percent,
                "daily_report_run_id": str(daily_run.id),
                "weekly_report_run_id": str(weekly_run.id),
            }
    raise ValueError(f"unsupported one-shot service role: {role}")


def _persist_service_failure(
    role: ServiceRole,
    settings: Settings,
    error: Exception,
    *,
    now: datetime | None = None,
) -> None:
    """Persist a sanitized degraded heartbeat in a fresh transaction."""

    with session_scope(settings) as session:
        record_service_health(
            session,
            service=role.value,
            now=now or datetime.now(UTC),
            status="degraded",
            details={
                "reason": "service_iteration_failed",
                "error_type": type(error).__name__,
            },
        )


def run_service(role: ServiceRole, settings: Settings, *, once: bool = False) -> None:
    """Run a service role; `once` is deterministic for tests and maintenance."""

    log = get_logger(service=role.value)
    if role is ServiceRole.API:
        if once:
            raise ValueError("the API role does not support --once")
        if settings.dashboard_token is None:
            raise RuntimeError("API startup requires SPREADFINDER_DASHBOARD_TOKEN")
        uvicorn.run(
            "spreadfinder.web:create_app",
            factory=True,
            host=settings.bind_host,
            port=settings.port,
            access_log=False,
            log_config=None,
        )
        return

    if once:
        result = _run_once(role, settings)
        log.info("service_iteration_completed", **result)
        return

    intervals = {
        ServiceRole.SCHEDULER: 30,
        ServiceRole.WORKER: 5,
        ServiceRole.RECONCILER: 30,
        ServiceRole.REPORTER: 60,
    }
    _StopState.requested = False
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    interval = intervals[role]
    while not _StopState.requested:
        try:
            result = _run_once(role, settings)
            log.info("service_iteration_completed", **result)
        except Exception as error:
            log.exception("service_iteration_failed")
            try:
                _persist_service_failure(role, settings, error)
            except Exception:
                log.exception("service_failure_health_persistence_failed")
        end_at = time.monotonic() + interval
        while not _StopState.requested and time.monotonic() < end_at:
            time.sleep(min(1.0, end_at - time.monotonic()))
    log.info("service_stopped")
