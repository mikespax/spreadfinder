import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.db.enums import JobState
from spreadfinder.db.models import DurableJob, JobAttempt
from spreadfinder.jobs import (
    IdempotencyConflictError,
    LeaseLostError,
    claim_jobs,
    complete_job,
    enqueue_job,
    fail_job,
)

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
            payload={"event": "one"},
            due_at=now,
        )
    with sessions() as session:
        assert len(list(session.scalars(select(DurableJob)))) == 1


def test_idempotency_key_collision_is_not_silently_accepted(
    sessions: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        assert enqueue_job(
            session,
            job_type="scan",
            idempotency_key="collision",
            payload={"event": "one"},
            due_at=now,
        )
        with pytest.raises(IdempotencyConflictError):
            enqueue_job(
                session,
                job_type="scan",
                idempotency_key="collision",
                payload={"event": "different"},
                due_at=now,
            )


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
    with sessions() as session:
        first_attempt = session.scalar(
            select(JobAttempt).where(
                JobAttempt.job_id == recovered[0].id,
                JobAttempt.attempt_number == 1,
            )
        )
        assert first_attempt is not None
        assert first_attempt.outcome == "lease_expired"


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


def test_final_attempt_worker_crash_is_terminalized(sessions: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        enqueue_job(
            session,
            job_type="reconcile",
            idempotency_key="final-attempt-crash",
            payload={},
            due_at=now,
            max_attempts=1,
        )
    with sessions.begin() as session:
        assert claim_jobs(session, worker_id="crashed", now=now, lease_seconds=5)
    with sessions.begin() as session:
        assert claim_jobs(session, worker_id="reaper", now=now + timedelta(seconds=6)) == []
    with sessions() as session:
        job = session.scalar(
            select(DurableJob).where(DurableJob.idempotency_key == "final-attempt-crash")
        )
        assert job is not None
        assert job.state is JobState.TERMINAL_FAILED
        assert job.lease_token is None


def test_stale_worker_cannot_complete_reclaimed_lease(sessions: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    with sessions.begin() as session:
        enqueue_job(
            session,
            job_type="scan",
            idempotency_key="stale-worker-fence",
            payload={},
            due_at=now,
        )
    stale_session = sessions()
    try:
        stale_session.begin()
        stale = claim_jobs(stale_session, worker_id="worker-a", now=now, lease_seconds=5)[0]
        stale_session.commit()
        old_token = stale.lease_token
        with sessions.begin() as active_session:
            active = claim_jobs(
                active_session,
                worker_id="worker-b",
                now=now + timedelta(seconds=6),
                lease_seconds=60,
            )[0]
            assert active.lease_token != old_token
        with pytest.raises(LeaseLostError):
            complete_job(stale_session, stale, now=now + timedelta(seconds=7))
        stale_session.rollback()
        with sessions() as verify:
            job = verify.get(DurableJob, stale.id)
            assert job is not None
            assert job.state is JobState.LEASED
            assert job.leased_by == "worker-b"
    finally:
        stale_session.close()
