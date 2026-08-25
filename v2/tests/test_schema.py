from spreadfinder.db import models  # noqa: F401
from spreadfinder.db.base import Base


def test_required_ledger_tables_are_declared() -> None:
    required = {
        "earnings_event_revision",
        "earnings_event",
        "strategy_version",
        "risk_policy_version",
        "market_snapshot",
        "option_leg_snapshot",
        "candidate",
        "signal",
        "order_intent",
        "order_intent_leg",
        "broker_event",
        "fill",
        "position",
        "position_leg",
        "position_mark",
        "durable_job",
        "job_attempt",
        "risk_state",
        "kill_switch_event",
        "reconciliation_run",
        "provider_health",
        "report_run",
        "audit_log",
        "system_configuration_revision",
    }
    assert required <= set(Base.metadata.tables)


def test_signal_uniqueness_uses_stable_logical_event() -> None:
    signal = Base.metadata.tables["signal"]
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in signal.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("logical_event_id", "strategy_version_id") in unique_columns
    assert ("idempotency_key",) in unique_columns
