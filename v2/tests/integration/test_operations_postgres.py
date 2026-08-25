from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.db.enums import ConfirmationClass, EarningsSession, JobState
from spreadfinder.db.models import (
    AuditLog,
    DurableJob,
    JobAttempt,
    ProviderHealth,
    ReconciliationRun,
    RiskState,
)
from spreadfinder.operations import (
    initialize_global_risk_state,
    process_due_jobs,
    record_disabled_reconciliation,
    schedule_due_work,
)
from spreadfinder.providers.earnings import EarningsEventData
from spreadfinder.services.events import ingest_earnings_revision

pytestmark = pytest.mark.integration

NOW = datetime(2026, 11, 27, 17, 30, tzinfo=UTC)


@pytest.fixture
def sessions() -> sessionmaker[Session]:
    url = os.environ.get("SPREADFINDER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SPREADFINDER_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    connection: Connection = engine.connect()
    outer = connection.begin()
    factory = sessionmaker(
        connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    yield factory
    outer.rollback()
    connection.close()
    engine.dispose()


def _early_close_event() -> EarningsEventData:
    return EarningsEventData.from_observation(
        symbol="ACME",
        provider="fixture",
        provider_event_id="operations-early-close",
        scheduled_date=date(2026, 11, 27),
        scheduled_release_at=datetime(2026, 11, 27, 18, 5, tzinfo=UTC),
        session=EarningsSession.AMC,
        confirmation=ConfirmationClass.OFFICIAL,
        source_observed_at=NOW - timedelta(days=1),
        first_seen_at=NOW - timedelta(days=1),
        evidence={"reference": "fixture://operations"},
        sanitized_payload={"revision": "1"},
    )


def test_scheduler_uses_early_close_window_and_is_idempotent(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        session.execute(delete(JobAttempt))
        session.execute(delete(DurableJob))
        revision = ingest_earnings_revision(session, _early_close_event()).revision
        first = schedule_due_work(session, now=NOW)
        second = schedule_due_work(session, now=NOW)
        assert first.event_jobs_created == 3
        assert first.health_job_created
        assert second.event_jobs_created == 0
        assert not second.health_job_created
        scan = session.scalar(select(DurableJob).where(DurableJob.job_type == "scan_event"))
        assert scan is not None
        assert scan.payload["event_revision_id"] == str(revision.id)
        assert scan.payload["scan_start_at"] == "2026-11-27T17:30:00+00:00"
        assert scan.payload["order_start_at"] == "2026-11-27T17:40:00+00:00"
        assert scan.payload["order_deadline_at"] == "2026-11-27T17:55:00+00:00"
        assert session.scalar(select(func.count()).select_from(DurableJob)) == 4


def test_worker_completes_health_and_revalidation_but_scan_fails_closed(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        session.execute(delete(JobAttempt))
        session.execute(delete(DurableJob))
        ingest_earnings_revision(session, _early_close_event())
        schedule_due_work(session, now=NOW)
        result = process_due_jobs(session, now=NOW, worker_id="test-worker")
        assert result.claimed == 3
        assert result.completed == 2
        assert result.retried_or_failed == 1
        scan = session.scalar(select(DurableJob).where(DurableJob.job_type == "scan_event"))
        assert scan is not None and scan.state is JobState.TERMINAL_FAILED
        assert "market-data adapter" in str(scan.last_error)
        assert (
            session.scalar(
                select(func.count())
                .select_from(ProviderHealth)
                .where(ProviderHealth.provider == "service:worker")
            )
            == 1
        )


def test_disabled_reconciler_records_no_external_request(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        run = record_disabled_reconciliation(session, now=NOW)
        assert run.status == "skipped_broker_disabled"
        assert run.broker_adapter == "disabled"
        assert session.scalar(select(func.count()).select_from(ReconciliationRun)) == 1
        health = session.scalar(
            select(ProviderHealth).where(ProviderHealth.provider == "service:reconciler")
        )
        assert health is not None
        assert health.details["external_request_performed"] is False


def test_safety_initializer_is_active_and_never_overwrites_existing_state(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        session.execute(delete(RiskState))
        first, created = initialize_global_risk_state(session, now=NOW)
        assert created and first.active_kill_switch
        first.reason = "operator hold remains authoritative"
        second, duplicate_created = initialize_global_risk_state(
            session, now=NOW + timedelta(seconds=1)
        )
        assert not duplicate_created
        assert second.id == first.id
        assert second.active_kill_switch
        assert second.reason == "operator hold remains authoritative"
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "risk_state.initialized_fail_closed")
            )
            == 1
        )
