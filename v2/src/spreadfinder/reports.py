"""Read-only operational and experiment reports over the immutable ledger."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from spreadfinder.db.enums import EligibilityState, JobState
from spreadfinder.db.models import (
    BrokerEvent,
    Candidate,
    DurableJob,
    EarningsEventRevision,
    Fill,
    KillSwitchEvent,
    OptionLegSnapshot,
    OrderIntent,
    Position,
    ProviderHealth,
    ReconciliationRun,
    ReportRun,
    Signal,
    StrategyVersion,
)

Report = dict[str, Any]


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _persisted_utc(value: datetime) -> datetime:
    """Normalize persisted UTC; SQLite test storage does not retain tzinfo."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _period(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    normalized = (_utc(start, "period_start"), _utc(end, "period_end"))
    if normalized[0] >= normalized[1]:
        raise ValueError("period_start must be before period_end")
    return normalized


def _decimal(value: Decimal | int | float | str | None) -> Decimal:
    return Decimal("0") if value is None else Decimal(str(value))


def _decimal_string(value: Decimal | int | float | str | None) -> str:
    return format(_decimal(value), "f")


def _average(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, Decimal("0")) / Decimal(len(values))


def _optional_decimal_string(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _count(session: Session, statement: Any) -> int:
    return int(session.scalar(statement) or 0)


def build_daily_report(
    session: Session,
    *,
    period_start: datetime,
    period_end: datetime,
    generated_at: datetime | None = None,
) -> Report:
    """Build a point-in-time daily operations report without changing the ledger."""

    start, end = _period(period_start, period_end)
    generated = _utc(generated_at or datetime.now(UTC), "generated_at")

    revision_count = _count(
        session,
        select(func.count())
        .select_from(EarningsEventRevision)
        .where(
            EarningsEventRevision.created_at >= start,
            EarningsEventRevision.created_at < end,
        ),
    )
    logical_events = _count(
        session,
        select(func.count(func.distinct(EarningsEventRevision.logical_event_id))).where(
            EarningsEventRevision.created_at >= start,
            EarningsEventRevision.created_at < end,
        ),
    )
    eligible_events = _count(
        session,
        select(func.count())
        .select_from(EarningsEventRevision)
        .where(
            EarningsEventRevision.created_at >= start,
            EarningsEventRevision.created_at < end,
            EarningsEventRevision.eligibility_state == EligibilityState.ELIGIBLE,
        ),
    )
    rejected_events = revision_count - eligible_events

    scan_jobs = list(
        session.scalars(
            select(DurableJob).where(
                DurableJob.created_at >= start,
                DurableJob.created_at < end,
                DurableJob.job_type.ilike("%scan%"),
            )
        )
    )
    candidate_count = _count(
        session,
        select(func.count())
        .select_from(Candidate)
        .where(Candidate.created_at >= start, Candidate.created_at < end),
    )
    eligible_candidates = _count(
        session,
        select(func.count())
        .select_from(Candidate)
        .where(
            Candidate.created_at >= start,
            Candidate.created_at < end,
            Candidate.eligible.is_(True),
        ),
    )
    signal_count = _count(
        session,
        select(func.count())
        .select_from(Signal)
        .where(Signal.signal_at >= start, Signal.signal_at < end),
    )
    order_count = _count(
        session,
        select(func.count())
        .select_from(OrderIntent)
        .where(OrderIntent.created_at >= start, OrderIntent.created_at < end),
    )
    broker_events = list(
        session.scalars(
            select(BrokerEvent).where(
                BrokerEvent.occurred_at >= start, BrokerEvent.occurred_at < end
            )
        )
    )
    fills = _count(
        session,
        select(func.count()).select_from(Fill).where(Fill.filled_at >= start, Fill.filled_at < end),
    )
    positions_opened = _count(
        session,
        select(func.count())
        .select_from(Position)
        .where(Position.opened_at >= start, Position.opened_at < end),
    )
    positions_closed = _count(
        session,
        select(func.count())
        .select_from(Position)
        .where(
            Position.closed_at.is_not(None), Position.closed_at >= start, Position.closed_at < end
        ),
    )
    reconciliations = list(
        session.scalars(
            select(ReconciliationRun).where(
                ReconciliationRun.started_at >= start, ReconciliationRun.started_at < end
            )
        )
    )
    provider_checks = list(
        session.scalars(
            select(ProviderHealth).where(
                ProviderHealth.checked_at >= start, ProviderHealth.checked_at < end
            )
        )
    )
    kill_switch_events = _count(
        session,
        select(func.count())
        .select_from(KillSwitchEvent)
        .where(KillSwitchEvent.created_at >= start, KillSwitchEvent.created_at < end),
    )
    failures = [item for item in provider_checks if item.status not in {"healthy", "ok"}]
    event_types: dict[str, int] = defaultdict(int)
    for event in broker_events:
        event_types[event.event_type] += 1

    terminal_nonfills = sum(
        event_types.get(name, 0) for name in ("order.canceled", "order.rejected", "order.expired")
    )
    report: Report = {
        "report_type": "daily_operations",
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "generated_at": generated.isoformat(),
        "events": {
            "logical_events_observed": logical_events,
            "revisions_ingested": revision_count,
            "eligible_revisions": eligible_events,
            "rejected_or_invalidated_revisions": rejected_events,
        },
        "scans": {
            "completed": sum(job.state is JobState.COMPLETED for job in scan_jobs),
            "missed_or_terminal_failed": sum(
                job.state is JobState.TERMINAL_FAILED for job in scan_jobs
            ),
            "scheduled": len(scan_jobs),
        },
        "strategy": {
            "candidates_generated": candidate_count,
            "eligible_candidates": eligible_candidates,
            "rejected_candidates": candidate_count - eligible_candidates,
            "signals_selected": signal_count,
        },
        "orders": {
            "intents_created": order_count,
            "submission_attempts": event_types.get("submission.attempted", 0)
            + event_types.get("submission.close_attempted", 0),
            "leg_fills": fills,
            "spread_positions_opened": positions_opened,
            "terminal_nonfills": terminal_nonfills,
            "cancellations": event_types.get("order.canceled", 0),
            "rejections": event_types.get("order.rejected", 0),
        },
        "positions": {
            "opened": positions_opened,
            "closed_or_expired": positions_closed,
            "unreconciled_current": _count(
                session,
                select(func.count())
                .select_from(Position)
                .where(Position.reconciliation_state != "reconciled"),
            ),
        },
        "operations": {
            "reconciliation_runs": len(reconciliations),
            "reconciliation_failures": sum(item.status != "success" for item in reconciliations),
            "provider_checks": len(provider_checks),
            "provider_failures": len(failures),
            "kill_switch_events": kill_switch_events,
            "job_queue_depth": _count(
                session,
                select(func.count())
                .select_from(DurableJob)
                .where(DurableJob.state.in_({JobState.PENDING, JobState.RETRY, JobState.LEASED})),
            ),
        },
        "limitations": [
            "Fill count is leg-level; spread positions opened is the spread-level fill measure.",
            "A missed scan is observable only when its durable scan job reaches terminal_failed.",
            "Backup and service health are append-only provider-health observations.",
        ],
    }
    return report


def _bucket_delta(value: Decimal | None) -> str:
    if value is None:
        return "missing"
    absolute = abs(value)
    if absolute <= Decimal("0.03"):
        return "0.00-0.03"
    if absolute <= Decimal("0.06"):
        return "0.03-0.06"
    return "0.06+"


def _bucket_implied_buffer(value: Decimal | None) -> str:
    if value is None:
        return "missing"
    if value < 0:
        return "below_implied_move"
    if value < Decimal("0.5"):
        return "0.0-0.5"
    if value < Decimal("1"):
        return "0.5-1.0"
    return "1.0+"


def _breakdown(records: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[Decimal]] = defaultdict(list)
    for record in records:
        grouped[str(record[key])].append(record["pnl"])
    return {
        label: {
            "count": len(values),
            "realized_pnl": _decimal_string(sum(values, Decimal("0"))),
            "expectancy_per_spread": _decimal_string(_average(values)),
        }
        for label, values in sorted(grouped.items())
    }


def _max_drawdown(values: list[Decimal]) -> Decimal:
    cumulative = Decimal("0")
    peak = Decimal("0")
    drawdown = Decimal("0")
    for value in values:
        cumulative += value
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
    return drawdown


def _counterfactual_summary(runs: list[ReportRun]) -> dict[str, dict[str, Any]]:
    results: dict[str, list[Decimal]] = defaultdict(list)
    missing: dict[str, int] = defaultdict(int)
    for run in runs:
        outcomes = run.result.get("outcomes", [])
        if not isinstance(outcomes, list):
            continue
        for raw in outcomes:
            if not isinstance(raw, dict):
                continue
            policy = str(raw.get("policy", "unknown"))
            if bool(raw.get("calculable")) and raw.get("pnl") is not None:
                results[policy].append(_decimal(raw["pnl"]))
            else:
                missing[policy] += 1
    policies = sorted(set(results) | set(missing))
    return {
        policy: {
            "calculable_positions": len(results[policy]),
            "missing_positions": missing[policy],
            "average_modeled_pnl": _optional_decimal_string(_average(results[policy])),
            "actual_fill": False,
        }
        for policy in policies
    }


def build_weekly_report(
    session: Session,
    *,
    period_start: datetime,
    period_end: datetime,
    generated_at: datetime | None = None,
) -> Report:
    """Build a cost-aware weekly experiment report from reconciled ledger facts."""

    start, end = _period(period_start, period_end)
    generated = _utc(generated_at or datetime.now(UTC), "generated_at")
    eligible_events = _count(
        session,
        select(func.count())
        .select_from(EarningsEventRevision)
        .where(
            EarningsEventRevision.created_at >= start,
            EarningsEventRevision.created_at < end,
            EarningsEventRevision.eligibility_state == EligibilityState.ELIGIBLE,
        ),
    )
    signals = _count(
        session,
        select(func.count())
        .select_from(Signal)
        .where(Signal.signal_at >= start, Signal.signal_at < end),
    )
    opened = list(
        session.scalars(
            select(Position)
            .join(Signal, Position.signal_id == Signal.id)
            .where(
                Signal.signal_at >= start,
                Signal.signal_at < end,
                Position.opened_at < end,
            )
            .order_by(Position.opened_at, Position.id)
        )
    )
    closed_rows = list(
        session.execute(
            select(
                Position,
                Signal,
                Candidate,
                EarningsEventRevision,
                StrategyVersion,
                OptionLegSnapshot,
            )
            .join(Signal, Position.signal_id == Signal.id)
            .join(Candidate, Signal.candidate_id == Candidate.id)
            .join(EarningsEventRevision, Position.event_revision_id == EarningsEventRevision.id)
            .join(StrategyVersion, Position.strategy_version_id == StrategyVersion.id)
            .join(OptionLegSnapshot, Candidate.short_leg_id == OptionLegSnapshot.id)
            .where(
                Position.closed_at.is_not(None),
                Position.closed_at >= start,
                Position.closed_at < end,
            )
            .order_by(Position.closed_at, Position.id)
        )
    )
    records: list[dict[str, Any]] = []
    missing_realized = 0
    missing_conservative = 0
    capital_durations: list[Decimal] = []
    pre_earnings_durations: list[Decimal] = []
    for position, signal, candidate, event, strategy, short_leg in closed_rows:
        if position.realized_pnl is None:
            missing_realized += 1
            continue
        if position.conservative_adjusted_pnl is None:
            missing_conservative += 1
        closed_at = position.closed_at
        if closed_at is not None:
            capital_durations.append(
                Decimal(
                    str(
                        (
                            _persisted_utc(closed_at) - _persisted_utc(position.opened_at)
                        ).total_seconds()
                    )
                )
            )
        if event.scheduled_release_at is not None:
            pre_earnings_durations.append(
                Decimal(
                    str(
                        (
                            _persisted_utc(event.scheduled_release_at)
                            - _persisted_utc(position.opened_at)
                        ).total_seconds()
                    )
                )
            )
        expiration_dte = (short_leg.expiration.date() - position.opened_at.date()).days
        signal_dte = (short_leg.expiration.date() - signal.signal_at.date()).days
        records.append(
            {
                "pnl": _decimal(position.realized_pnl),
                "conservative_pnl": (
                    None
                    if position.conservative_adjusted_pnl is None
                    else _decimal(position.conservative_adjusted_pnl)
                ),
                "side": candidate.side.value,
                "session": event.session.value,
                "entry_dte": signal_dte,
                "expiration_dte": expiration_dte,
                "delta_bucket": _bucket_delta(
                    None if candidate.short_delta is None else _decimal(candidate.short_delta)
                ),
                "spread_width": _decimal_string(candidate.spread_width),
                "implied_move_buffer": _bucket_implied_buffer(
                    None
                    if candidate.distance_beyond_expected_move is None
                    else _decimal(candidate.distance_beyond_expected_move)
                ),
                "event_source": event.provider,
                "strategy_version": (f"{strategy.strategy_identifier}@{strategy.semantic_version}"),
            }
        )

    realized = [record["pnl"] for record in records]
    conservative = [
        record["conservative_pnl"] for record in records if record["conservative_pnl"] is not None
    ]
    wins = [value for value in realized if value > 0]
    losses = [value for value in realized if value < 0]
    gross_profit = sum(wins, Decimal("0"))
    gross_loss = abs(sum(losses, Decimal("0")))

    opening_intents = list(
        session.scalars(
            select(OrderIntent)
            .join(Signal, OrderIntent.signal_id == Signal.id)
            .where(
                OrderIntent.action == "open_credit",
                Signal.signal_at >= start,
                Signal.signal_at < end,
                OrderIntent.created_at < end,
            )
            .order_by(OrderIntent.created_at, OrderIntent.id)
        )
    )
    requested_credits = [_decimal(intent.limit_price) for intent in opening_intents]
    recorded_entry_credits: list[Decimal] = []
    paired_requested_credits: list[Decimal] = []
    paired_signal_ids: set[object] = set()
    duplicate_opening_intents = 0
    entry_rows = session.execute(
        select(OrderIntent, Position, OptionLegSnapshot.multiplier)
        .join(Signal, OrderIntent.signal_id == Signal.id)
        .join(Position, Position.signal_id == OrderIntent.signal_id)
        .join(Candidate, Signal.candidate_id == Candidate.id)
        .join(OptionLegSnapshot, Candidate.short_leg_id == OptionLegSnapshot.id)
        .where(
            OrderIntent.action == "open_credit",
            Signal.signal_at >= start,
            Signal.signal_at < end,
            OrderIntent.created_at < end,
            Position.opened_at < end,
        )
        .order_by(OrderIntent.created_at, OrderIntent.id)
    )
    for intent, position, multiplier in entry_rows:
        if intent.signal_id in paired_signal_ids:
            duplicate_opening_intents += 1
            continue
        paired_signal_ids.add(intent.signal_id)
        if multiplier and intent.quantity > 0:
            paired_requested_credits.append(_decimal(intent.limit_price))
            recorded_entry_credits.append(
                _decimal(position.entry_cash_flow)
                / (Decimal(multiplier) * Decimal(intent.quantity))
            )
    paired_count = len(recorded_entry_credits)
    entry_shortfalls = [
        paired_requested_credits[index] - recorded_entry_credits[index]
        for index in range(paired_count)
    ]
    opening_signal_ids = {intent.signal_id for intent in opening_intents}
    filled_opening_signal_ids = {
        position.signal_id for position in opened if position.signal_id in opening_signal_ids
    }
    fees = _decimal(
        session.scalar(
            select(func.coalesce(func.sum(Fill.fee), 0)).where(
                Fill.filled_at >= start, Fill.filled_at < end
            )
        )
    )
    counterfactual_runs = list(
        session.scalars(
            select(ReportRun).where(
                ReportRun.report_type == "counterfactual",
                ReportRun.period_end >= start,
                ReportRun.period_end < end,
            )
        )
    )
    report: Report = {
        "report_type": "weekly_experiment",
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "generated_at": generated.isoformat(),
        "sample": {
            "eligible_event_revisions": eligible_events,
            "signals": signals,
            "opening_order_intents": len(opening_signal_ids),
            "filled_spreads": len(filled_opening_signal_ids),
            "fill_rate": (
                None
                if not opening_signal_ids
                else _decimal_string(
                    Decimal(len(filled_opening_signal_ids)) / Decimal(len(opening_signal_ids))
                )
            ),
            "signal_to_fill_rate": (
                None
                if signals == 0
                else _decimal_string(Decimal(len(filled_opening_signal_ids)) / Decimal(signals))
            ),
            "fill_rate_cohort": "signals_created_in_period_with_opening_intent_before_period_end",
            "closed_spreads_with_realized_pnl": len(realized),
            "missing_realized_pnl": missing_realized,
        },
        "execution": {
            "average_requested_credit": _optional_decimal_string(
                _average(paired_requested_credits)
            ),
            "average_requested_credit_all_opening_intents": _optional_decimal_string(
                _average(requested_credits)
            ),
            "average_recorded_entry_credit": _optional_decimal_string(
                _average(recorded_entry_credits)
            ),
            "average_requested_to_recorded_shortfall": _optional_decimal_string(
                _average(entry_shortfalls)
            ),
            "fees_recorded_on_leg_fills": _decimal_string(fees),
            "paired_entry_observations": paired_count,
            "unpaired_opening_signals": len(opening_signal_ids - paired_signal_ids),
            "duplicate_opening_intents_excluded_from_pairing": duplicate_opening_intents,
        },
        "performance": {
            "realized_pnl": _decimal_string(sum(realized, Decimal("0"))),
            "conservative_adjusted_pnl": _decimal_string(sum(conservative, Decimal("0"))),
            "conservative_pnl_missing": missing_conservative,
            "win_rate": (
                None
                if not realized
                else _decimal_string(Decimal(len(wins)) / Decimal(len(realized)))
            ),
            "average_win": _optional_decimal_string(_average(wins)),
            "average_loss": _optional_decimal_string(_average(losses)),
            "profit_factor": (
                None if gross_loss == 0 else _decimal_string(gross_profit / gross_loss)
            ),
            "expectancy_per_spread": _optional_decimal_string(_average(realized)),
            "maximum_drawdown": _decimal_string(_max_drawdown(realized)),
            "maximum_loss": _optional_decimal_string(min(losses) if losses else None),
            "average_capital_at_risk_seconds": _optional_decimal_string(
                _average(capital_durations)
            ),
            "average_pre_earnings_holding_seconds": _optional_decimal_string(
                _average(pre_earnings_durations)
            ),
            "unreconciled_positions": _count(
                session,
                select(func.count())
                .select_from(Position)
                .where(Position.reconciliation_state != "reconciled"),
            ),
            "broker_internal_pnl_discrepancies": _count(
                session,
                select(func.count())
                .select_from(Position)
                .where(
                    Position.closed_at.is_not(None),
                    Position.closed_at >= start,
                    Position.closed_at < end,
                    Position.broker_reported_pnl.is_not(None),
                    Position.realized_pnl.is_not(None),
                    Position.broker_reported_pnl != Position.realized_pnl,
                ),
            ),
        },
        "breakdowns": {
            key: _breakdown(records, key)
            for key in (
                "side",
                "session",
                "entry_dte",
                "expiration_dte",
                "delta_bucket",
                "spread_width",
                "implied_move_buffer",
                "event_source",
                "strategy_version",
            )
        },
        "counterfactual_exit_policies": _counterfactual_summary(counterfactual_runs),
        "limitations": [
            "This is a paper-research report and is not evidence of profitability or safety.",
            (
                "Requested-to-recorded entry shortfall is a spread-level proxy, "
                "not venue queue attribution."
            ),
            (
                "Fill rate uses distinct opening intents for signals created in the period; "
                "fills after period_end are excluded."
            ),
            "Fees outside normalized fill records may be incomplete and are not inferred.",
            "Open positions are excluded from realized performance and drawdown.",
            "Counterfactual outcomes are quote-based models and never actual fills.",
            "Confidence intervals and market-regime labels require a larger versioned dataset.",
        ],
    }
    return report
