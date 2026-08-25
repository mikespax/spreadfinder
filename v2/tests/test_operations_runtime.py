from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from spreadfinder.config import Settings
from spreadfinder.db.base import Base
from spreadfinder.db.enums import JobState
from spreadfinder.db.models import (
    DurableJob,
    JobAttempt,
    ProviderHealth,
    ReconciliationRun,
)
from spreadfinder.jobs import claim_jobs, complete_job, enqueue_job
from spreadfinder.operations import (
    SchedulerResult,
    TelemetryPruneResult,
    prune_operational_telemetry,
    record_disabled_reconciliation,
    record_service_health,
)
from spreadfinder.runtime import ServiceRole, _persist_service_failure, _run_once

NOW = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def sessions() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def test_service_health_coalesces_repetition_but_preserves_transitions(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        first = record_service_health(session, service="worker", now=NOW, details={"iteration": 1})
        repeated = record_service_health(
            session,
            service="worker",
            now=NOW + timedelta(minutes=1),
            details={"iteration": 2},
        )
        degraded = record_service_health(
            session,
            service="worker",
            now=NOW + timedelta(minutes=2),
            status="degraded",
            details={"error_type": "RuntimeError"},
        )
        repeated_failure = record_service_health(
            session,
            service="worker",
            now=NOW + timedelta(minutes=3),
            status="degraded",
            details={"error_type": "RuntimeError"},
        )
        different_failure = record_service_health(
            session,
            service="worker",
            now=NOW + timedelta(minutes=4),
            status="degraded",
            details={"error_type": "TimeoutError"},
        )

        assert repeated.id == first.id
        assert repeated.checked_at == NOW + timedelta(minutes=1)
        assert repeated.details == {"iteration": 2}
        assert repeated_failure.id == degraded.id
        assert repeated_failure.failure_count == 2
        assert different_failure.id != degraded.id
        assert session.scalar(select(func.count()).select_from(ProviderHealth)) == 3


def test_retention_removes_only_reconstructable_operational_rows(
    sessions: sessionmaker[Session],
) -> None:
    old = NOW - timedelta(days=40)
    old_job_time = NOW - timedelta(days=8)
    with sessions.begin() as session:
        session.add_all(
            [
                ProviderHealth(
                    provider="service:worker",
                    checked_at=old,
                    status="healthy",
                    failure_count=0,
                    details={},
                ),
                ProviderHealth(
                    provider="service:scheduler",
                    checked_at=old,
                    status="degraded",
                    failure_count=1,
                    details={"error_type": "RuntimeError"},
                ),
                ProviderHealth(
                    provider="market_data:fixture",
                    checked_at=old,
                    status="healthy",
                    failure_count=0,
                    details={},
                ),
                ReconciliationRun(
                    broker_adapter="disabled",
                    paper_account="unconfigured",
                    started_at=old,
                    completed_at=old,
                    status="skipped_broker_disabled",
                    discrepancies=[],
                ),
                ReconciliationRun(
                    broker_adapter="synthetic",
                    paper_account="SYNTHETIC-PAPER",
                    started_at=old,
                    completed_at=old,
                    status="success",
                    discrepancies=[],
                ),
            ]
        )
        enqueue_job(
            session,
            job_type="system_health_probe",
            idempotency_key="health:old",
            payload={},
            due_at=old_job_time,
        )
        health_job = claim_jobs(session, worker_id="retention-test", now=old_job_time, limit=1)[0]
        complete_job(session, health_job, now=old_job_time)
        enqueue_job(
            session,
            job_type="system_health_probe",
            idempotency_key="health:failed",
            payload={},
            due_at=old_job_time,
        )
        failed_job = session.scalar(
            select(DurableJob).where(DurableJob.idempotency_key == "health:failed")
        )
        assert failed_job is not None
        failed_job.state = JobState.TERMINAL_FAILED
        failed_job.completed_at = old_job_time

        result = prune_operational_telemetry(session, now=NOW)

        assert result.health_rows == 1
        assert result.health_job_attempts == 1
        assert result.health_jobs == 1
        assert result.disabled_reconciliation_runs == 1
        statuses = set(session.execute(select(ProviderHealth.provider, ProviderHealth.status)))
        assert statuses == {
            ("service:scheduler", "degraded"),
            ("market_data:fixture", "healthy"),
        }
        remaining_jobs = set(session.scalars(select(DurableJob.idempotency_key)))
        assert remaining_jobs == {"health:failed"}
        assert session.scalar(select(func.count()).select_from(JobAttempt)) == 0
        assert session.scalar(select(func.count()).select_from(ReconciliationRun)) == 1


def test_disabled_reconciliation_is_coalesced(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as session:
        first = record_disabled_reconciliation(session, now=NOW)
        second = record_disabled_reconciliation(session, now=NOW + timedelta(minutes=1))
        assert second.id == first.id
        assert second.completed_at == NOW + timedelta(minutes=1)
        assert session.scalar(select(func.count()).select_from(ReconciliationRun)) == 1
        health = session.scalar(
            select(ProviderHealth).where(ProviderHealth.provider == "service:reconciler")
        )
        assert health is not None and health.status == "disabled"
        assert health.failure_count == 0


def test_loop_failure_health_is_sanitized_and_durable(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def test_session_scope(_settings: Settings) -> Iterator[Session]:
        with sessions.begin() as session:
            yield session

    monkeypatch.setattr("spreadfinder.runtime.session_scope", test_session_scope)
    settings = Settings(database_url=SecretStr("sqlite+pysqlite://"))
    _persist_service_failure(
        ServiceRole.SCHEDULER,
        settings,
        RuntimeError("credential-like detail must not be stored"),
        now=NOW,
    )
    with sessions() as session:
        health = session.scalar(
            select(ProviderHealth).where(ProviderHealth.provider == "service:scheduler")
        )
        assert health is not None
        assert health.status == "degraded"
        assert health.details == {
            "reason": "service_iteration_failed",
            "error_type": "RuntimeError",
        }
        assert "credential-like" not in str(health.details)


def test_scheduler_health_is_degraded_when_any_event_cannot_be_scheduled(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def test_session_scope(_settings: Settings) -> Iterator[Session]:
        with sessions.begin() as session:
            yield session

    monkeypatch.setattr("spreadfinder.runtime.session_scope", test_session_scope)
    monkeypatch.setattr(
        "spreadfinder.runtime.prune_operational_telemetry",
        lambda _session, *, now: TelemetryPruneResult(0, 0, 0, 0),
    )
    monkeypatch.setattr(
        "spreadfinder.runtime.schedule_due_work",
        lambda _session, *, now: SchedulerResult(0, False, 1, ("event:ValueError",)),
    )

    result = _run_once(
        ServiceRole.SCHEDULER,
        Settings(database_url=SecretStr("sqlite+pysqlite://")),
    )

    assert result["eligible_events_seen"] == 1
    with sessions() as session:
        health = session.scalar(
            select(ProviderHealth).where(ProviderHealth.provider == "service:scheduler")
        )
        assert health is not None
        assert health.status == "degraded"
        assert health.details["scheduling_errors"] == 1
