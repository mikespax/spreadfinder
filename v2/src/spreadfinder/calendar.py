"""US market-session calculations for earnings entry and expiration selection."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from typing import Any, cast

import exchange_calendars  # type: ignore[import-untyped]

from spreadfinder.db.enums import EarningsSession
from spreadfinder.providers.earnings import EarningsEventData, evaluate_earnings_eligibility


class IneligibleEventError(ValueError):
    """Raised when an event cannot produce an entry schedule."""


@dataclass(frozen=True, slots=True)
class EntryWindowConfig:
    scan_start_minutes_before_close: int = 30
    order_start_minutes_before_close: int = 20
    order_deadline_minutes_before_close: int = 5
    cancel_confirmation_deadline_minutes_before_close: int = 3

    def __post_init__(self) -> None:
        values = (
            self.scan_start_minutes_before_close,
            self.order_start_minutes_before_close,
            self.order_deadline_minutes_before_close,
            self.cancel_confirmation_deadline_minutes_before_close,
        )
        if any(value < 0 for value in values):
            raise ValueError("entry-window offsets cannot be negative")
        if not (
            self.scan_start_minutes_before_close
            >= self.order_start_minutes_before_close
            > self.order_deadline_minutes_before_close
            > self.cancel_confirmation_deadline_minutes_before_close
        ):
            raise ValueError("entry-window offsets must progress toward the market close")


DEFAULT_ENTRY_WINDOW = EntryWindowConfig()


@dataclass(frozen=True, slots=True)
class EntrySchedule:
    logical_event_id: str
    entry_session: date
    market_open_at: datetime
    market_close_at: datetime
    scan_start_at: datetime
    order_start_at: datetime
    order_deadline_at: datetime
    cancel_confirmation_deadline_at: datetime


@dataclass(frozen=True, slots=True)
class ExpirationEvaluation:
    expiration: date
    calendar_dte: int
    post_event_regular_minutes: int
    eligible: bool
    rejection_reasons: tuple[str, ...]


@dataclass(frozen=True)
class USMarketCalendar:
    calendar_name: str = "XNYS"

    @cached_property
    def _calendar(self) -> Any:
        return exchange_calendars.get_calendar(self.calendar_name)

    @staticmethod
    def _to_datetime(value: Any) -> datetime:
        result = value.to_pydatetime()
        if result.tzinfo is None:
            result = result.replace(tzinfo=UTC)
        return cast(datetime, result.astimezone(UTC))

    @staticmethod
    def _to_date(value: Any) -> date:
        return cast(date, value.date())

    def is_session(self, session_date: date) -> bool:
        return bool(self._calendar.is_session(session_date.isoformat()))

    def session_open(self, session_date: date) -> datetime:
        if not self.is_session(session_date):
            raise ValueError(f"{session_date.isoformat()} is not an XNYS session")
        return self._to_datetime(self._calendar.session_open(session_date.isoformat()))

    def session_close(self, session_date: date) -> datetime:
        if not self.is_session(session_date):
            raise ValueError(f"{session_date.isoformat()} is not an XNYS session")
        return self._to_datetime(self._calendar.session_close(session_date.isoformat()))

    def previous_session(self, day: date) -> date:
        if self.is_session(day):
            return self._to_date(self._calendar.previous_session(day.isoformat()))
        return self._to_date(self._calendar.date_to_session(day.isoformat(), direction="previous"))

    def next_session(self, day: date) -> date:
        if self.is_session(day):
            return self._to_date(self._calendar.next_session(day.isoformat()))
        return self._to_date(self._calendar.date_to_session(day.isoformat(), direction="next"))

    def entry_schedule(
        self,
        event: EarningsEventData,
        config: EntryWindowConfig = DEFAULT_ENTRY_WINDOW,
    ) -> EntrySchedule:
        eligibility = evaluate_earnings_eligibility(event)
        timestamp_reasons = self.event_timestamp_reasons(event)
        if timestamp_reasons:
            raise IneligibleEventError(
                "event timestamp contradicts session: " + ",".join(timestamp_reasons)
            )
        if not eligibility.eligible:
            raise IneligibleEventError(
                "event is not entry-eligible: " + ",".join(eligibility.reasons)
            )
        if event.session is EarningsSession.AMC:
            if not self.is_session(event.scheduled_date):
                raise IneligibleEventError("AMC event date is not an XNYS trading session")
            entry_session = event.scheduled_date
        elif event.session is EarningsSession.BMO:
            entry_session = self.previous_session(event.scheduled_date)
        else:  # eligibility already excludes this, retained as an explicit safety boundary
            raise IneligibleEventError("only BMO and AMC events may be scheduled")

        market_open = self.session_open(entry_session)
        market_close = self.session_close(entry_session)
        return EntrySchedule(
            logical_event_id=str(event.logical_event_id),
            entry_session=entry_session,
            market_open_at=market_open,
            market_close_at=market_close,
            scan_start_at=market_close - timedelta(minutes=config.scan_start_minutes_before_close),
            order_start_at=market_close
            - timedelta(minutes=config.order_start_minutes_before_close),
            order_deadline_at=market_close
            - timedelta(minutes=config.order_deadline_minutes_before_close),
            cancel_confirmation_deadline_at=market_close
            - timedelta(minutes=config.cancel_confirmation_deadline_minutes_before_close),
        )

    def event_timestamp_reasons(self, event: EarningsEventData) -> tuple[str, ...]:
        """Validate exact release timestamps against the actual XNYS session boundaries."""

        if event.scheduled_release_at is None:
            return ()
        timestamp = event.scheduled_release_at.astimezone(UTC)
        if event.session is EarningsSession.AMC:
            if not self.is_session(event.scheduled_date):
                return ("amc_date_not_exchange_session",)
            if timestamp < self.session_close(event.scheduled_date):
                return ("amc_timestamp_before_market_close",)
        elif event.session is EarningsSession.BMO:
            release_session = (
                event.scheduled_date
                if self.is_session(event.scheduled_date)
                else self.next_session(event.scheduled_date)
            )
            if timestamp >= self.session_open(release_session):
                return ("bmo_timestamp_not_before_market_open",)
        return ()

    def regular_minutes_after_event_before_expiration(
        self, event: EarningsEventData, expiration: date
    ) -> int:
        """Return post-release regular minutes available through expiration close."""

        if event.session is EarningsSession.BMO:
            first_day = event.scheduled_date
            if not self.is_session(first_day):
                first_day = self.next_session(first_day)
        elif event.session is EarningsSession.AMC:
            first_day = self.next_session(event.scheduled_date)
        else:
            return 0
        if expiration < first_day or not self.is_session(expiration):
            return 0
        sessions: Iterable[Any] = self._calendar.sessions_in_range(
            first_day.isoformat(), expiration.isoformat()
        )
        total = 0
        for session in sessions:
            session_date = self._to_date(session)
            total += int(
                (self.session_close(session_date) - self.session_open(session_date)).total_seconds()
                // 60
            )
        return total

    def select_earliest_expiration(
        self,
        event: EarningsEventData,
        listed_expirations: Iterable[date],
        *,
        minimum_post_event_regular_minutes: int = 180,
        maximum_entry_calendar_dte: int = 8,
        config: EntryWindowConfig = DEFAULT_ENTRY_WINDOW,
    ) -> date:
        evaluations = self.evaluate_expirations(
            event,
            listed_expirations,
            minimum_post_event_regular_minutes=minimum_post_event_regular_minutes,
            maximum_entry_calendar_dte=maximum_entry_calendar_dte,
            config=config,
        )
        for evaluation in evaluations:
            if evaluation.eligible:
                return evaluation.expiration
        raise ValueError("no listed expiration satisfies the post-event time and DTE policy")

    def evaluate_expirations(
        self,
        event: EarningsEventData,
        listed_expirations: Iterable[date],
        *,
        minimum_post_event_regular_minutes: int = 180,
        maximum_entry_calendar_dte: int = 8,
        config: EntryWindowConfig = DEFAULT_ENTRY_WINDOW,
    ) -> tuple[ExpirationEvaluation, ...]:
        """Return every time-based acceptance/rejection reason before liquidity checks."""

        schedule = self.entry_schedule(event, config)
        evaluations: list[ExpirationEvaluation] = []
        for expiration in sorted(set(listed_expirations)):
            calendar_dte = (expiration - schedule.entry_session).days
            minutes = self.regular_minutes_after_event_before_expiration(event, expiration)
            reasons: list[str] = []
            if calendar_dte < 0:
                reasons.append("expiration_precedes_entry_session")
            if calendar_dte > maximum_entry_calendar_dte:
                reasons.append("maximum_entry_calendar_dte_exceeded")
            if not self.is_session(expiration):
                reasons.append("expiration_not_exchange_session")
            if minutes < minimum_post_event_regular_minutes:
                reasons.append("insufficient_post_event_regular_minutes")
            evaluations.append(
                ExpirationEvaluation(
                    expiration=expiration,
                    calendar_dte=calendar_dte,
                    post_event_regular_minutes=minutes,
                    eligible=not reasons,
                    rejection_reasons=tuple(reasons),
                )
            )
        return tuple(evaluations)


def earnings_poll_interval(
    event: EarningsEventData,
    *,
    as_of: datetime,
    more_than_seven_days_seconds: int = 86_400,
    two_to_seven_days_seconds: int = 21_600,
    entry_day_seconds: int = 900,
) -> timedelta:
    """Configurable-policy default cadence, tightened as the event approaches."""

    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    event_anchor = event.scheduled_release_at or datetime.combine(
        event.scheduled_date, datetime.min.time(), tzinfo=UTC
    )
    remaining = event_anchor - as_of.astimezone(UTC)
    if remaining > timedelta(days=7):
        return timedelta(seconds=more_than_seven_days_seconds)
    if remaining > timedelta(days=1):
        return timedelta(seconds=two_to_seven_days_seconds)
    return timedelta(seconds=entry_day_seconds)
