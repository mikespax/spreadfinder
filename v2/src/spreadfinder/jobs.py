"""PostgreSQL-backed durable job scheduling and leasing."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from spreadfinder.db.enums import JobState
from spreadfinder.db.models import DurableJob, JobAttempt


def enqueue_job(
    session: Session,
    *,
    job_type: str,
    idempotency_key: str,
    payload: dict[str, Any],
    due_at: datetime,
    priority: int = 100,
    max_attempts: int = 5,
) -> bool:
    """Insert once; return False when the idempotency key already exists."""

    statement = (
        insert(DurableJob)
        .values(
            job_type=job_type,
            idempotency_key=idempotency_key,
            payload=payload,
            state=JobState.PENDING,
            priority=priority,
            attempts=0,
            max_attempts=max_attempts,
            next_attempt_at=due_at,
        )
        .on_conflict_do_nothing(index_elements=[DurableJob.idempotency_key])
        .returning(DurableJob.id)
    )
    return session.scalar(statement) is not None


def claim_jobs(
    session: Session,
    *,
    worker_id: str,
    now: datetime,
    lease_seconds: int = 120,
    limit: int = 10,
) -> list[DurableJob]:
    """Claim due jobs transactionally without competing-worker duplication."""

    claimable: Select[tuple[DurableJob]] = (
        select(DurableJob)
        .where(
            and_(
                DurableJob.attempts < DurableJob.max_attempts,
                DurableJob.next_attempt_at <= now,
                or_(
                    DurableJob.state.in_([JobState.PENDING, JobState.RETRY]),
                    and_(
                        DurableJob.state == JobState.LEASED,
                        DurableJob.lease_expires_at < now,
                    ),
                ),
            )
        )
        .order_by(DurableJob.priority.asc(), DurableJob.next_attempt_at.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
    )
    jobs = list(session.scalars(claimable))
    lease_until = now + timedelta(seconds=lease_seconds)
    for job in jobs:
        job.state = JobState.LEASED
        job.leased_by = worker_id
        job.lease_expires_at = lease_until
        job.attempts += 1
        session.add(
            JobAttempt(
                job_id=job.id,
                attempt_number=job.attempts,
                worker_id=worker_id,
                started_at=now,
            )
        )
    session.flush()
    return jobs


def complete_job(session: Session, job: DurableJob, *, now: datetime | None = None) -> None:
    timestamp = now or datetime.now(UTC)
    job.state = JobState.COMPLETED
    job.completed_at = timestamp
    job.lease_expires_at = None
    job.leased_by = None
    attempt = session.scalar(
        select(JobAttempt)
        .where(JobAttempt.job_id == job.id, JobAttempt.attempt_number == job.attempts)
        .with_for_update()
    )
    if attempt:
        attempt.finished_at = timestamp
        attempt.outcome = "completed"


def fail_job(
    session: Session,
    job: DurableJob,
    *,
    error: str,
    retry_at: datetime,
    now: datetime | None = None,
) -> None:
    timestamp = now or datetime.now(UTC)
    job.last_error = error[:4000]
    job.lease_expires_at = None
    job.leased_by = None
    if job.attempts >= job.max_attempts:
        job.state = JobState.TERMINAL_FAILED
    else:
        job.state = JobState.RETRY
        job.next_attempt_at = retry_at
    attempt = session.scalar(
        select(JobAttempt)
        .where(JobAttempt.job_id == job.id, JobAttempt.attempt_number == job.attempts)
        .with_for_update()
    )
    if attempt:
        attempt.finished_at = timestamp
        attempt.outcome = job.state.value
        attempt.error = error[:4000]
