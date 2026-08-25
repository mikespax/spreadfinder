"""PostgreSQL-backed durable job scheduling and leasing."""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from spreadfinder.db.enums import JobState
from spreadfinder.db.models import DurableJob, JobAttempt


class LeaseLostError(RuntimeError):
    """Raised when a stale worker tries to mutate a lease it no longer owns."""


class IdempotencyConflictError(RuntimeError):
    """Raised when one idempotency key is reused for different work."""


def _payload_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode()).hexdigest()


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
    """Insert once; reject a key collision whose job content differs."""

    payload_hash = _payload_hash(payload)
    statement = (
        insert(DurableJob)
        .values(
            job_type=job_type,
            idempotency_key=idempotency_key,
            payload=payload,
            payload_hash=payload_hash,
            state=JobState.PENDING,
            priority=priority,
            attempts=0,
            max_attempts=max_attempts,
            next_attempt_at=due_at,
        )
        .on_conflict_do_nothing(index_elements=[DurableJob.idempotency_key])
        .returning(DurableJob.id)
    )
    if session.scalar(statement) is not None:
        return True
    existing = session.scalar(
        select(DurableJob).where(DurableJob.idempotency_key == idempotency_key)
    )
    if existing is None:
        raise RuntimeError("idempotency conflict lookup failed")
    if existing.job_type != job_type or existing.payload_hash != payload_hash:
        raise IdempotencyConflictError("idempotency key is already bound to different job content")
    return False


def claim_jobs(
    session: Session,
    *,
    worker_id: str,
    now: datetime,
    lease_seconds: int = 120,
    limit: int = 10,
) -> list[DurableJob]:
    """Claim due jobs transactionally without competing-worker duplication."""

    reap_expired_leases(session, now=now, limit=limit)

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
        if job.state is JobState.LEASED:
            abandoned = session.scalar(
                select(JobAttempt)
                .where(
                    JobAttempt.job_id == job.id,
                    JobAttempt.attempt_number == job.attempts,
                )
                .with_for_update()
            )
            if abandoned is not None and abandoned.finished_at is None:
                abandoned.finished_at = now
                abandoned.outcome = "lease_expired"
                abandoned.error = "worker lease expired before completion"
        job.state = JobState.LEASED
        job.leased_by = worker_id
        job.lease_token = uuid.uuid4()
        job.lease_generation += 1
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


def reap_expired_leases(session: Session, *, now: datetime, limit: int = 100) -> int:
    """Terminalize expired final-attempt leases; recoverable leases are claimed normally."""

    statement = (
        select(DurableJob)
        .where(
            DurableJob.state == JobState.LEASED,
            DurableJob.lease_expires_at < now,
            DurableJob.attempts >= DurableJob.max_attempts,
        )
        .order_by(DurableJob.lease_expires_at.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
    )
    jobs = list(session.scalars(statement))
    for job in jobs:
        previous_worker = job.leased_by
        previous_attempt = job.attempts
        job.state = JobState.TERMINAL_FAILED
        job.last_error = "worker lease expired after final allowed attempt"
        job.lease_expires_at = None
        job.leased_by = None
        job.lease_token = None
        attempt = session.scalar(
            select(JobAttempt)
            .where(
                JobAttempt.job_id == job.id,
                JobAttempt.attempt_number == previous_attempt,
                JobAttempt.worker_id == previous_worker,
            )
            .with_for_update()
        )
        if attempt is not None and attempt.finished_at is None:
            attempt.finished_at = now
            attempt.outcome = "terminal_failed"
            attempt.error = job.last_error
    session.flush()
    return len(jobs)


def _lease_identity(job: DurableJob) -> tuple[uuid.UUID, str, uuid.UUID, int]:
    if job.leased_by is None or job.lease_token is None:
        raise LeaseLostError("job object has no active lease identity")
    return job.id, job.leased_by, job.lease_token, job.attempts


def complete_job(session: Session, job: DurableJob, *, now: datetime | None = None) -> None:
    timestamp = now or datetime.now(UTC)
    job_id, worker_id, lease_token, attempt_number = _lease_identity(job)
    result = session.execute(
        update(DurableJob)
        .where(
            DurableJob.id == job_id,
            DurableJob.state == JobState.LEASED,
            DurableJob.leased_by == worker_id,
            DurableJob.lease_token == lease_token,
            DurableJob.lease_expires_at >= timestamp,
        )
        .values(
            state=JobState.COMPLETED,
            completed_at=timestamp,
            lease_expires_at=None,
            leased_by=None,
            lease_token=None,
        )
    )
    if getattr(result, "rowcount", 0) != 1:
        raise LeaseLostError("completion rejected because the worker lease is stale or expired")
    attempt = session.scalar(
        select(JobAttempt)
        .where(
            JobAttempt.job_id == job_id,
            JobAttempt.attempt_number == attempt_number,
            JobAttempt.worker_id == worker_id,
        )
        .with_for_update()
    )
    if attempt is None:
        raise RuntimeError("active job attempt ledger row is missing")
    attempt.finished_at = timestamp
    attempt.outcome = "completed"
    session.flush()
    session.refresh(job)


def fail_job(
    session: Session,
    job: DurableJob,
    *,
    error: str,
    retry_at: datetime,
    now: datetime | None = None,
) -> None:
    timestamp = now or datetime.now(UTC)
    job_id, worker_id, lease_token, attempt_number = _lease_identity(job)
    next_state = JobState.TERMINAL_FAILED if job.attempts >= job.max_attempts else JobState.RETRY
    values: dict[str, Any] = {
        "last_error": error[:4000],
        "lease_expires_at": None,
        "leased_by": None,
        "lease_token": None,
        "state": next_state,
    }
    if next_state is JobState.RETRY:
        values["next_attempt_at"] = retry_at
    result = session.execute(
        update(DurableJob)
        .where(
            DurableJob.id == job_id,
            DurableJob.state == JobState.LEASED,
            DurableJob.leased_by == worker_id,
            DurableJob.lease_token == lease_token,
            DurableJob.lease_expires_at >= timestamp,
        )
        .values(**values)
    )
    if getattr(result, "rowcount", 0) != 1:
        raise LeaseLostError("failure result rejected because the worker lease is stale or expired")
    attempt = session.scalar(
        select(JobAttempt)
        .where(
            JobAttempt.job_id == job_id,
            JobAttempt.attempt_number == attempt_number,
            JobAttempt.worker_id == worker_id,
        )
        .with_for_update()
    )
    if attempt is None:
        raise RuntimeError("active job attempt ledger row is missing")
    attempt.finished_at = timestamp
    attempt.outcome = next_state.value
    attempt.error = error[:4000]
    session.flush()
    session.refresh(job)
