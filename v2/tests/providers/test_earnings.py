from datetime import UTC, date, datetime

import pytest

from spreadfinder.db.enums import ConfirmationClass, EarningsSession, EligibilityState
from spreadfinder.providers.earnings import (
    DisabledConfirmedEarningsProvider,
    EarningsEventData,
    FixtureEarningsProvider,
    ManualConfirmedEarningsProvider,
    ManualEarningsRecord,
    ProviderDisabledError,
    evaluate_earnings_eligibility,
)


def make_event(
    *,
    event_id: str = "ACME-2026-Q3",
    symbol: str = "ACME",
    scheduled: date = date(2026, 10, 28),
    session: EarningsSession = EarningsSession.AMC,
    confirmation: ConfirmationClass = ConfirmationClass.OFFICIAL,
    observed: datetime = datetime(2026, 10, 20, 12, tzinfo=UTC),
    revision: str = "1",
) -> EarningsEventData:
    return EarningsEventData.from_observation(
        symbol=symbol,
        provider="fixture_vendor",
        provider_event_id=event_id,
        scheduled_date=scheduled,
        session=session,
        confirmation=confirmation,
        source_observed_at=observed,
        first_seen_at=datetime(2026, 10, 1, 12, tzinfo=UTC),
        evidence={"source": "fixture release notice"},
        sanitized_payload={"event_id": event_id, "revision": revision},
        source_revision=revision,
    )


def test_stable_identity_survives_provider_revision() -> None:
    first = make_event(revision="1")
    revised = make_event(
        scheduled=date(2026, 10, 29),
        observed=datetime(2026, 10, 21, 12, tzinfo=UTC),
        revision="2",
    )

    assert first.logical_event_id == revised.logical_event_id
    assert first.raw_payload_hash != revised.raw_payload_hash
    assert first.scheduled_date != revised.scheduled_date


@pytest.mark.parametrize(
    ("confirmation", "reason"),
    [
        (ConfirmationClass.ESTIMATED, "confirmation_estimated_ineligible"),
        (ConfirmationClass.CORROBORATED, "confirmation_corroborated_ineligible"),
        (ConfirmationClass.CONFLICT, "confirmation_conflict_ineligible"),
        (ConfirmationClass.UNKNOWN, "confirmation_unknown_ineligible"),
    ],
)
def test_only_explicitly_allowed_confirmation_classes_are_eligible(
    confirmation: ConfirmationClass, reason: str
) -> None:
    result = evaluate_earnings_eligibility(make_event(confirmation=confirmation))

    assert result.state is EligibilityState.INELIGIBLE
    assert reason in result.reasons


@pytest.mark.parametrize(
    "confirmation", [ConfirmationClass.OFFICIAL, ConfirmationClass.VENDOR_CONFIRMED]
)
def test_official_and_vendor_confirmed_events_are_eligible(
    confirmation: ConfirmationClass,
) -> None:
    result = evaluate_earnings_eligibility(make_event(confirmation=confirmation))

    assert result.eligible
    assert result.reasons == ()


@pytest.mark.parametrize("session", [EarningsSession.DURING_MARKET, EarningsSession.UNKNOWN])
def test_during_market_and_unknown_sessions_are_rejected(session: EarningsSession) -> None:
    result = evaluate_earnings_eligibility(make_event(session=session))

    assert not result.eligible
    assert f"session_{session.value}_ineligible" in result.reasons


def test_superseded_and_conflicting_revision_is_invalidated() -> None:
    result = evaluate_earnings_eligibility(
        make_event(), is_current_revision=False, has_provider_conflict=True
    )

    assert result.state is EligibilityState.INVALIDATED
    assert result.reasons == ("event_revision_superseded", "provider_conflict")


def test_manual_provider_preserves_supplied_confirmation_without_promotion() -> None:
    record = ManualEarningsRecord(
        symbol="acme",
        provider_event_id="manual-acme-q3",
        scheduled_date=date(2026, 10, 28),
        session=EarningsSession.AMC,
        confirmation=ConfirmationClass.ESTIMATED,
        evidence_description="Date copied from an estimated calendar",
        source_reference="fixture://calendar/acme",
        supplied_by="test-fixture",
        created_at=datetime(2026, 10, 20, 12, tzinfo=UTC),
    )
    empty_provider = ManualConfirmedEarningsProvider()
    provider = empty_provider.with_record(record)
    event = provider.list_events(date(2026, 10, 1), date(2026, 11, 1))[0]

    assert empty_provider.records == ()
    assert event.confirmation is ConfirmationClass.ESTIMATED
    assert not evaluate_earnings_eligibility(event).eligible
    assert event.evidence["supplied_by"] == "test-fixture"


def test_manual_event_requires_evidence_and_supplier() -> None:
    with pytest.raises(ValueError, match="evidence"):
        ManualEarningsRecord(
            symbol="ACME",
            provider_event_id="manual-acme-q3",
            scheduled_date=date(2026, 10, 28),
            session=EarningsSession.AMC,
            confirmation=ConfirmationClass.OFFICIAL,
            evidence_description="",
            source_reference="",
            supplied_by="",
            created_at=datetime(2026, 10, 20, 12, tzinfo=UTC),
        )


def test_fixture_provider_filters_and_sorts_without_network() -> None:
    late = make_event(event_id="LATE", symbol="ZZZ", scheduled=date(2026, 11, 2))
    early = make_event(event_id="EARLY", symbol="AAA", scheduled=date(2026, 10, 28))
    provider = FixtureEarningsProvider((late, early))

    assert provider.list_events(date(2026, 10, 28), date(2026, 10, 31)) == (early,)


def test_event_requires_utc_timestamps() -> None:
    with pytest.raises(ValueError, match="source_observed_at must be timezone-aware"):
        make_event(observed=datetime(2026, 10, 20, 12))


def test_real_confirmed_provider_scaffold_fails_closed() -> None:
    with pytest.raises(ProviderDisabledError, match="no confirmed-event subscription"):
        DisabledConfirmedEarningsProvider().list_events(date(2026, 10, 1), date(2026, 11, 1))
