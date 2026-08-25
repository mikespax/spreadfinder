"""Append-oriented earnings revision ingestion and signal invalidation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from spreadfinder.calendar import USMarketCalendar
from spreadfinder.db.enums import EligibilityState, OrderDesiredState, SignalState
from spreadfinder.db.models import (
    EarningsEvent,
    EarningsEventRevision,
    OrderIntent,
    Signal,
)
from spreadfinder.jobs import enqueue_job
from spreadfinder.providers.earnings import EarningsEventData, evaluate_earnings_eligibility


@dataclass(frozen=True, slots=True)
class IngestedRevision:
    revision: EarningsEventRevision
    created: bool
    invalidated_signal_count: int


def _same_observation(current: EarningsEventRevision, event: EarningsEventData) -> bool:
    return (
        current.symbol == event.symbol
        and current.provider == event.provider
        and current.provider_event_id == event.provider_event_id
        and current.fiscal_period == event.fiscal_period
        and current.scheduled_date == event.scheduled_date
        and current.scheduled_release_at == event.scheduled_release_at
        and current.session == event.session
        and current.confirmation == event.confirmation
        and current.evidence_metadata == dict(event.evidence)
        and current.source_observed_at == event.source_observed_at
        and current.first_seen_at == event.first_seen_at
        and current.raw_payload_hash == event.raw_payload_hash
        and current.sanitized_payload == dict(event.sanitized_payload)
        and current.source_revision == event.source_revision
    )


def _invalidate_revision_execution(
    session: Session,
    revision: EarningsEventRevision,
    *,
    reason: str,
    due_at: datetime,
) -> int:
    invalidated = 0
    signals = list(
        session.scalars(
            select(Signal)
            .where(
                Signal.event_revision_id == revision.id,
                Signal.status != SignalState.INVALIDATED,
            )
            .with_for_update()
        )
    )
    for signal in signals:
        intents = list(
            session.scalars(
                select(OrderIntent).where(OrderIntent.signal_id == signal.id).with_for_update()
            )
        )
        for intent in intents:
            if intent.desired_state is not OrderDesiredState.TERMINAL:
                intent.desired_state = OrderDesiredState.CANCEL
                enqueue_job(
                    session,
                    job_type="cancel_order",
                    idempotency_key=f"cancel:event-revision:{revision.id}:intent:{intent.id}",
                    payload={"order_intent_id": str(intent.id), "reason": reason},
                    due_at=due_at,
                    priority=1,
                )
        signal.status = SignalState.INVALIDATED
        signal.invalidation_reason = reason
        invalidated += 1
    return invalidated


def ingest_earnings_revision(session: Session, event: EarningsEventData) -> IngestedRevision:
    """Insert a new point-in-time revision or return the identical current revision.

    Provider identity is locked before inspecting the current revision. This serializes
    concurrent observations for one logical event and preserves a single current row.
    """

    parent = session.get(EarningsEvent, event.logical_event_id, with_for_update=True)
    if parent is None:
        parent = EarningsEvent(
            id=event.logical_event_id,
            provider=event.provider,
            provider_event_id=event.provider_event_id,
        )
        session.add(parent)
        session.flush()
    elif parent.provider != event.provider or parent.provider_event_id != event.provider_event_id:
        raise ValueError("logical event identity does not match its stable provider identity")

    current = session.scalar(
        select(EarningsEventRevision)
        .where(
            EarningsEventRevision.logical_event_id == event.logical_event_id,
            EarningsEventRevision.superseded_at.is_(None),
        )
        .with_for_update()
    )
    if current is not None and _same_observation(current, event):
        return IngestedRevision(current, False, 0)
    if current is not None and event.source_observed_at < current.source_observed_at:
        raise ValueError("an older provider observation cannot supersede the current revision")

    eligibility = evaluate_earnings_eligibility(event)
    reasons = list(eligibility.reasons)
    reasons.extend(USMarketCalendar().event_timestamp_reasons(event))
    other_current = list(
        session.scalars(
            select(EarningsEventRevision)
            .where(
                EarningsEventRevision.symbol == event.symbol,
                EarningsEventRevision.provider != event.provider,
                EarningsEventRevision.superseded_at.is_(None),
            )
            .with_for_update()
        )
    )
    conflicts = [
        other
        for other in other_current
        if abs((other.scheduled_date - event.scheduled_date).days) <= 7
        and (
            other.scheduled_date != event.scheduled_date
            or other.session != event.session
            or (
                other.scheduled_release_at is not None
                and event.scheduled_release_at is not None
                and other.scheduled_release_at != event.scheduled_release_at
            )
        )
    ]
    if conflicts:
        reasons.append("provider_conflict")
    revision_id = uuid.uuid4()
    revision_number = 1 if current is None else current.revision_number + 1
    if current is not None:
        current.superseded_at = event.source_observed_at
        session.flush()

    revision = EarningsEventRevision(
        id=revision_id,
        logical_event_id=event.logical_event_id,
        revision_number=revision_number,
        symbol=event.symbol,
        provider=event.provider,
        provider_event_id=event.provider_event_id,
        source_revision=event.source_revision,
        fiscal_period=event.fiscal_period,
        scheduled_date=event.scheduled_date,
        scheduled_release_at=event.scheduled_release_at,
        session=event.session,
        confirmation=event.confirmation,
        evidence_metadata=dict(event.evidence),
        source_observed_at=event.source_observed_at,
        first_seen_at=event.first_seen_at,
        valid_from=event.source_observed_at,
        raw_payload_hash=event.raw_payload_hash,
        sanitized_payload=dict(event.sanitized_payload),
        eligibility_state=(
            EligibilityState.ELIGIBLE if not reasons else EligibilityState.INELIGIBLE
        ),
        ineligibility_reasons=sorted(set(reasons)),
    )
    session.add(revision)
    session.flush()
    invalidated = 0
    if current is not None:
        current.superseded_by_id = revision.id
        current.eligibility_state = EligibilityState.INVALIDATED
        previous_reasons = set(current.ineligibility_reasons)
        previous_reasons.add("event_revision_superseded")
        current.ineligibility_reasons = sorted(previous_reasons)
        invalidated += _invalidate_revision_execution(
            session,
            current,
            reason="earnings event revision changed",
            due_at=event.source_observed_at,
        )
    for conflict in conflicts:
        conflict.eligibility_state = EligibilityState.INELIGIBLE
        conflict_reasons = set(conflict.ineligibility_reasons)
        conflict_reasons.add("provider_conflict")
        conflict.ineligibility_reasons = sorted(conflict_reasons)
        invalidated += _invalidate_revision_execution(
            session,
            conflict,
            reason="earnings providers conflict",
            due_at=event.source_observed_at,
        )
    session.flush()
    return IngestedRevision(revision, True, invalidated)


def current_event_revision(
    session: Session, logical_event_id: uuid.UUID, *, for_update: bool = False
) -> EarningsEventRevision | None:
    statement = select(EarningsEventRevision).where(
        EarningsEventRevision.logical_event_id == logical_event_id,
        EarningsEventRevision.superseded_at.is_(None),
    )
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)
