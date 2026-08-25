import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.db.enums import JobState
from spreadfinder.db.models import DurableJob, JobAttempt
from spreadfinder.jobs import claim_jobs, complete_job, enqueue_job, fail_job

pytestmark = pytest.mark.integration


@pytest.fixture
def sessions() -> sessionmaker[Session]:
    url = os.environ.get("SPREADFINDER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SPREADFINDER_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as session:
        session.execute(delete(JobAttempt))
        session.execute(delete(DurableJob))
    yield factory
    engine.dispose()


def test_duplicate_schedule_request_is_idempotent(sessions: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        assert enqueue_job(
            session,
            job_type="scan",
            idempotency_key="scan:event:strategy",
            payload={"event": "one"},
            due_at=now,
        )
        assert not enqueue_job(
            session,
            job_type="scan",
            idempotency_key="scan:event:strategy",
            payload={"event": "duplicate"},
            due_at=now,
        )
    with sessions() as session:
        assert len(list(session.scalars(select(DurableJob)))) == 1


def test_competing_worker_cannot_claim_locked_job(sessions: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        enqueue_job(
            session,
            job_type="scan",
            idempotency_key="competing-worker",
            payload={},
            due_at=now,
        )

    first = sessions()
    second = sessions()
    try:
        first.begin()
        claimed = claim_jobs(first, worker_id="worker-a", now=now, limit=1)
        assert len(claimed) == 1
        second.begin()
        assert claim_jobs(second, worker_id="worker-b", now=now, limit=1) == []
        second.rollback()
        complete_job(first, claimed[0], now=now)
        first.commit()
    finally:
        first.close()
        second.close()


def test_expired_lease_is_reclaimed_after_worker_crash(sessions: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        enqueue_job(
            session,
            job_type="reconcile",
            idempotency_key="reclaim-after-crash",
            payload={},
            due_at=now,
        )
    with sessions.begin() as session:
        first = claim_jobs(session, worker_id="crashed", now=now, lease_seconds=5)
        assert len(first) == 1
    with sessions.begin() as session:
        recovered = claim_jobs(
            session,
            worker_id="recovery",
            now=now + timedelta(seconds=6),
            limit=1,
        )
        assert len(recovered) == 1
        assert recovered[0].attempts == 2


def test_failure_retries_then_becomes_terminal(sessions: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        enqueue_job(
            session,
            job_type="report",
            idempotency_key="terminal-failure",
            payload={},
            due_at=now,
            max_attempts=1,
        )
    with sessions.begin() as session:
        job = claim_jobs(session, worker_id="worker", now=now)[0]
        fail_job(session, job, error="permanent", retry_at=now + timedelta(minutes=1))
        assert job.state is JobState.TERMINAL_FAILED
