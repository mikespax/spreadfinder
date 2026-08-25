from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from spreadfinder.calendar import (
    EntryWindowConfig,
    IneligibleEventError,
    USMarketCalendar,
    earnings_poll_interval,
)
from spreadfinder.db.enums import ConfirmationClass, EarningsSession
from spreadfinder.providers.earnings import EarningsEventData


def event(
    scheduled: date,
    session: EarningsSession,
    *,
    confirmation: ConfirmationClass = ConfirmationClass.OFFICIAL,
    event_id: str = "ACME-2026-Q3",
) -> EarningsEventData:
    observed = datetime(2026, 1, 1, tzinfo=UTC)
    return EarningsEventData.from_observation(
        symbol="ACME",
        provider="fixture",
        provider_event_id=event_id,
        scheduled_date=scheduled,
        session=session,
        confirmation=confirmation,
        source_observed_at=observed,
        first_seen_at=observed,
        evidence={"reference": "fixture://release"},
        sanitized_payload={"id": event_id, "date": scheduled.isoformat()},
    )


def test_amc_uses_same_session_and_configured_window() -> None:
    schedule = USMarketCalendar().entry_schedule(event(date(2026, 10, 28), EarningsSession.AMC))

    assert schedule.entry_session == date(2026, 10, 28)
    assert schedule.market_close_at == datetime(2026, 10, 28, 20, tzinfo=UTC)
    assert schedule.scan_start_at == datetime(2026, 10, 28, 19, 30, tzinfo=UTC)
    assert schedule.order_start_at == datetime(2026, 10, 28, 19, 40, tzinfo=UTC)
    assert schedule.order_deadline_at == datetime(2026, 10, 28, 19, 55, tzinfo=UTC)
    assert schedule.cancel_confirmation_deadline_at == datetime(2026, 10, 28, 19, 57, tzinfo=UTC)


def test_bmo_uses_previous_valid_session() -> None:
    schedule = USMarketCalendar().entry_schedule(event(date(2026, 10, 28), EarningsSession.BMO))

    assert schedule.entry_session == date(2026, 10, 27)


def test_monday_bmo_skips_observed_independence_day_holiday() -> None:
    schedule = USMarketCalendar().entry_schedule(event(date(2026, 7, 6), EarningsSession.BMO))

    assert schedule.entry_session == date(2026, 7, 2)


def test_early_close_drives_entry_window() -> None:
    schedule = USMarketCalendar().entry_schedule(
        event(date(2026, 11, 27), EarningsSession.AMC, event_id="EARLY-CLOSE")
    )

    assert schedule.market_close_at == datetime(2026, 11, 27, 18, tzinfo=UTC)
    assert schedule.scan_start_at == datetime(2026, 11, 27, 17, 30, tzinfo=UTC)


def test_dst_transition_changes_utc_close_without_changing_eastern_close() -> None:
    calendar = USMarketCalendar()

    assert calendar.session_close(date(2026, 3, 6)) == datetime(2026, 3, 6, 21, tzinfo=UTC)
    assert calendar.session_close(date(2026, 3, 9)) == datetime(2026, 3, 9, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("session", "confirmation"),
    [
        (EarningsSession.DURING_MARKET, ConfirmationClass.OFFICIAL),
        (EarningsSession.UNKNOWN, ConfirmationClass.OFFICIAL),
        (EarningsSession.AMC, ConfirmationClass.ESTIMATED),
        (EarningsSession.AMC, ConfirmationClass.CONFLICT),
    ],
)
def test_ineligible_event_cannot_get_entry_schedule(
    session: EarningsSession, confirmation: ConfirmationClass
) -> None:
    with pytest.raises(IneligibleEventError, match="not entry-eligible"):
        USMarketCalendar().entry_schedule(
            event(date(2026, 10, 28), session, confirmation=confirmation)
        )


def test_friday_bmo_can_use_same_day_expiration_with_full_session() -> None:
    earnings = event(date(2026, 10, 30), EarningsSession.BMO)

    selected = USMarketCalendar().select_earliest_expiration(
        earnings, [date(2026, 10, 30), date(2026, 11, 6)]
    )

    assert selected == date(2026, 10, 30)
    assert (
        USMarketCalendar().regular_minutes_after_event_before_expiration(earnings, selected) == 390
    )


def test_friday_amc_rejects_same_day_expiration_and_selects_later_one() -> None:
    earnings = event(date(2026, 10, 30), EarningsSession.AMC)

    selected = USMarketCalendar().select_earliest_expiration(
        earnings, [date(2026, 10, 30), date(2026, 11, 6)]
    )

    assert selected == date(2026, 11, 6)
    assert (
        USMarketCalendar().regular_minutes_after_event_before_expiration(
            earnings, date(2026, 10, 30)
        )
        == 0
    )


def test_custom_windows_must_progress_toward_close() -> None:
    with pytest.raises(ValueError, match="progress"):
        EntryWindowConfig(
            scan_start_minutes_before_close=10,
            order_start_minutes_before_close=20,
        )


def test_expiration_ledger_preserves_each_rejection_reason() -> None:
    earnings = event(date(2026, 10, 30), EarningsSession.AMC)
    evaluations = USMarketCalendar().evaluate_expirations(
        earnings,
        [date(2026, 10, 30), date(2026, 11, 6), date(2026, 11, 20)],
    )
    assert evaluations[0].rejection_reasons == ("insufficient_post_event_regular_minutes",)
    assert evaluations[1].eligible
    assert "maximum_entry_calendar_dte_exceeded" in evaluations[2].rejection_reasons


@pytest.mark.parametrize(
    ("days_before", "expected"),
    [(10, timedelta(days=1)), (3, timedelta(hours=6)), (0, timedelta(minutes=15))],
)
def test_event_polling_tightens_as_entry_approaches(days_before: int, expected: timedelta) -> None:
    earnings = event(date(2026, 10, 30), EarningsSession.AMC)
    as_of = datetime(2026, 10, 30, tzinfo=UTC) - timedelta(days=days_before)
    assert earnings_poll_interval(earnings, as_of=as_of) == expected


def test_exact_timestamp_must_agree_with_bmo_or_amc_session() -> None:
    base = event(date(2026, 10, 28), EarningsSession.BMO)
    contradictory = replace(base, scheduled_release_at=datetime(2026, 10, 28, 20, tzinfo=UTC))
    with pytest.raises(IneligibleEventError, match="bmo_timestamp_not_before_market_open"):
        USMarketCalendar().entry_schedule(contradictory)
