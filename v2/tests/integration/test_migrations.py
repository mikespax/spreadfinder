from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from json import dumps
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateSchema, DropSchema

pytestmark = pytest.mark.integration

V2_ROOT = Path(__file__).resolve().parents[2]
MIGRATION = V2_ROOT / "migrations" / "versions" / "20260825_0001_initial_ledger.py"


def _run_alembic(database_url: str, *arguments: str) -> None:
    environment = os.environ.copy()
    environment["SPREADFINDER_DATABASE_URL"] = database_url
    completed = subprocess.run(  # noqa: S603 - executable and arguments are test-controlled
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *arguments],
        cwd=V2_ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, (
        f"alembic {' '.join(arguments)} failed\nstdout:\n{completed.stdout}\n"
        f"stderr:\n{completed.stderr}"
    )


@contextmanager
def _temporary_schema(base_url_value: str) -> Iterator[tuple[str, Engine]]:
    base_url = make_url(base_url_value)
    schema = f"sf_migration_{uuid.uuid4().hex}"
    scoped_url = base_url.update_query_dict({"options": f"-csearch_path={schema}"})
    scoped_url_value = scoped_url.render_as_string(hide_password=False)
    admin_engine = create_engine(base_url)
    scoped_engine = create_engine(scoped_url)

    try:
        with admin_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        yield scoped_url_value, scoped_engine
    finally:
        scoped_engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        admin_engine.dispose()


def test_initial_migration_is_frozen_from_runtime_models() -> None:
    source = MIGRATION.read_text()

    assert "spreadfinder.db" not in source
    assert "Base.metadata" not in source
    assert "op.create_table" in source
    assert "op.drop_table" in source


def test_clean_migration_roundtrip_matches_metadata() -> None:
    base_url_value = os.environ.get("SPREADFINDER_TEST_DATABASE_URL")
    if not base_url_value:
        pytest.skip("SPREADFINDER_TEST_DATABASE_URL is not configured")

    with _temporary_schema(base_url_value) as (scoped_url_value, scoped_engine):
        _run_alembic(scoped_url_value, "upgrade", "head")
        _run_alembic(scoped_url_value, "check")

        with scoped_engine.connect() as connection:
            inspector = inspect(connection)
            columns = {column["name"] for column in inspector.get_columns("durable_job")}
            assert {"lease_token", "lease_generation"} <= columns
            assert "source_revision" in {
                column["name"] for column in inspector.get_columns("earnings_event_revision")
            }
            assert "provider_response_at" in {
                column["name"] for column in inspector.get_columns("market_snapshot")
            }
            assert {"broker_supported", "corporate_action_flags"} <= {
                column["name"] for column in inspector.get_columns("option_leg_snapshot")
            }
            assert {"strategy_hash", "implied_move_metadata", "selection_context"} <= {
                column["name"] for column in inspector.get_columns("candidate")
            }

        _run_alembic(scoped_url_value, "downgrade", "base")
        with scoped_engine.connect() as connection:
            assert set(inspect(connection).get_table_names()) <= {"alembic_version"}

        _run_alembic(scoped_url_value, "upgrade", "head")
        with scoped_engine.connect() as connection:
            assert "durable_job" in inspect(connection).get_table_names()


def test_database_immutability_guards_reject_and_permit_expected_changes() -> None:
    base_url_value = os.environ.get("SPREADFINDER_TEST_DATABASE_URL")
    if not base_url_value:
        pytest.skip("SPREADFINDER_TEST_DATABASE_URL is not configured")

    now = datetime.now(UTC)
    ids = {
        name: uuid.uuid4()
        for name in (
            "audit",
            "strategy",
            "risk",
            "event",
            "revision_one",
            "revision_two",
            "snapshot",
            "short_leg",
            "long_leg",
            "candidate",
            "signal",
        )
    }

    with _temporary_schema(base_url_value) as (scoped_url_value, scoped_engine):
        _run_alembic(scoped_url_value, "upgrade", "head")
        with scoped_engine.begin() as connection:
            trigger_names = set(
                connection.scalars(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))
            )
            assert {
                "audit_log_append_only",
                "broker_event_append_only",
                "candidate_append_only",
                "earnings_event_immutable",
                "earnings_event_revision_immutable",
                "kill_switch_event_append_only",
                "market_snapshot_append_only",
                "option_leg_snapshot_append_only",
                "risk_policy_version_immutable",
                "signal_immutable",
                "strategy_version_immutable",
            } <= trigger_names

            connection.execute(
                text(
                    """
                    INSERT INTO audit_log
                        (actor, action, object_type, object_id, correlation_id, details, id,
                         created_at)
                    VALUES
                        ('test', 'insert', 'migration', NULL, NULL, CAST('{}' AS json), :id, :now)
                    """
                ),
                {"id": ids["audit"], "now": now},
            )
            with pytest.raises(DBAPIError, match="append-only"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("UPDATE audit_log SET action = 'mutated' WHERE id = :id"),
                        {"id": ids["audit"]},
                    )
            with pytest.raises(DBAPIError, match="append-only"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("DELETE FROM audit_log WHERE id = :id"), {"id": ids["audit"]}
                    )

            connection.execute(
                text(
                    """
                    INSERT INTO strategy_version
                        (strategy_identifier, human_name, semantic_version,
                         canonical_configuration, configuration_hash, activation_state,
                         paper_only, management_policy_identifier, code_commit,
                         data_contract_version, first_signal_at, id, created_at)
                    VALUES
                        ('er_credit_hold_v1', 'test', '1.0.0', CAST(:config AS json), :hash,
                         'inactive', true, 'hold_with_expiry_safety_v1', 'commit', '1', NULL,
                         :id, :now)
                    """
                ),
                {
                    "config": dumps({"quantity": 1}),
                    "hash": "a" * 64,
                    "id": ids["strategy"],
                    "now": now,
                },
            )
            connection.execute(
                text("UPDATE strategy_version SET activation_state = 'active' WHERE id = :id"),
                {"id": ids["strategy"]},
            )
            with pytest.raises(DBAPIError, match="immutable"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text(
                            "UPDATE strategy_version "
                            "SET canonical_configuration = CAST(:config AS json) WHERE id = :id"
                        ),
                        {"config": dumps({"quantity": 2}), "id": ids["strategy"]},
                    )
            with pytest.raises(DBAPIError, match="cannot be deleted"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("DELETE FROM strategy_version WHERE id = :id"),
                        {"id": ids["strategy"]},
                    )

            connection.execute(
                text(
                    """
                    INSERT INTO risk_policy_version
                        (policy_identifier, semantic_version, canonical_configuration,
                         configuration_hash, first_signal_at, id, created_at)
                    VALUES
                        ('paper_risk_v1', '1.0.0', CAST(:config AS json), :hash, NULL, :id, :now)
                    """
                ),
                {
                    "config": dumps({"maximum_quantity": 1}),
                    "hash": "b" * 64,
                    "id": ids["risk"],
                    "now": now,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO earnings_event (id, provider, provider_event_id, created_at)
                    VALUES (:id, 'fixture', 'fixture:event', :now)
                    """
                ),
                {"id": ids["event"], "now": now},
            )

            revision_values = {
                "logical_event_id": ids["event"],
                "symbol": "TEST",
                "provider": "fixture",
                "provider_event_id": "fixture:event",
                "scheduled_date": date(2026, 8, 25),
                "release_at": now + timedelta(hours=8),
                "observed_at": now,
                "first_seen_at": now,
                "valid_from": now,
                "payload_hash": "c" * 64,
                "created_at": now,
            }
            connection.execute(
                text(
                    """
                    INSERT INTO earnings_event_revision
                        (logical_event_id, revision_number, symbol, provider, provider_event_id,
                         source_revision, fiscal_period, scheduled_date, scheduled_release_at,
                         session,
                         confirmation, evidence_metadata, source_observed_at, first_seen_at,
                         valid_from, superseded_at, superseded_by_id, raw_payload_hash,
                         sanitized_payload, eligibility_state, ineligibility_reasons, id,
                         created_at)
                    VALUES
                        (:logical_event_id, 1, :symbol, :provider, :provider_event_id,
                         'fixture-r1', NULL,
                         :scheduled_date, :release_at, 'AMC', 'OFFICIAL', CAST('{}' AS json),
                         :observed_at, :first_seen_at, :valid_from, NULL, NULL, :payload_hash,
                         CAST('{}' AS json), 'ELIGIBLE', CAST('[]' AS json), :id, :created_at)
                    """
                ),
                {**revision_values, "id": ids["revision_one"]},
            )
            connection.execute(
                text(
                    """
                    UPDATE earnings_event_revision
                    SET superseded_at = :superseded_at,
                        eligibility_state = 'INVALIDATED',
                        ineligibility_reasons = CAST(:reasons AS json)
                    WHERE id = :id
                    """
                ),
                {
                    "superseded_at": now + timedelta(minutes=1),
                    "reasons": dumps(["superseded"]),
                    "id": ids["revision_one"],
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO earnings_event_revision
                        (logical_event_id, revision_number, symbol, provider, provider_event_id,
                         source_revision, fiscal_period, scheduled_date, scheduled_release_at,
                         session,
                         confirmation, evidence_metadata, source_observed_at, first_seen_at,
                         valid_from, superseded_at, superseded_by_id, raw_payload_hash,
                         sanitized_payload, eligibility_state, ineligibility_reasons, id,
                         created_at)
                    VALUES
                        (:logical_event_id, 2, :symbol, :provider, :provider_event_id,
                         'fixture-r2', NULL,
                         :scheduled_date, :release_at, 'AMC', 'OFFICIAL', CAST('{}' AS json),
                         :observed_at, :first_seen_at, :valid_from, NULL, NULL, :payload_hash,
                         CAST('{}' AS json), 'ELIGIBLE', CAST('[]' AS json), :id, :created_at)
                    """
                ),
                {**revision_values, "id": ids["revision_two"]},
            )
            connection.execute(
                text(
                    "UPDATE earnings_event_revision SET superseded_by_id = :new_id "
                    "WHERE id = :old_id"
                ),
                {"new_id": ids["revision_two"], "old_id": ids["revision_one"]},
            )
            with pytest.raises(DBAPIError, match="insert a new revision"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("UPDATE earnings_event_revision SET symbol = 'NOPE' WHERE id = :id"),
                        {"id": ids["revision_two"]},
                    )
            with pytest.raises(DBAPIError, match="cannot be deleted"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("DELETE FROM earnings_event_revision WHERE id = :id"),
                        {"id": ids["revision_two"]},
                    )

            connection.execute(
                text(
                    """
                    INSERT INTO market_snapshot
                        (symbol, snapshot_at, provider_response_at, source, feed_type, entitlement,
                         known_delay_seconds, stock_bid, stock_ask, stock_last, stock_bid_size,
                         stock_ask_size, stock_quote_at, option_expiration, raw_response_hash,
                         staleness_seconds, market_status, data_quality_flags, id, created_at)
                    VALUES
                        ('TEST', :now, :now, 'fixture', 'FIXTURE', 'fixture', 0, 99, 101, 100, 10,
                         10, :now, :expiration, :hash, 0, 'open', CAST('[]' AS json), :id, :now)
                    """
                ),
                {
                    "now": now,
                    "expiration": now + timedelta(days=3),
                    "hash": "d" * 64,
                    "id": ids["snapshot"],
                },
            )
            for leg_id, occ_symbol, strike, bid, ask, delta in (
                (ids["short_leg"], "TEST260828P00095000", 95, "0.50", "0.60", "-0.05"),
                (ids["long_leg"], "TEST260828P00090000", 90, "0.20", "0.25", "-0.02"),
            ):
                connection.execute(
                    text(
                        """
                        INSERT INTO option_leg_snapshot
                            (snapshot_id, occ_symbol, underlying, option_type, strike,
                             expiration, multiplier, bid, ask, bid_size, ask_size, last,
                             volume, open_interest, implied_volatility, delta, gamma, theta,
                             vega, quote_at, trade_at, greeks_at, source_feed, broker_supported,
                             corporate_action_flags, id)
                        VALUES
                            (:snapshot_id, :occ_symbol, 'TEST', 'PUT', :strike, :expiration,
                             100, :bid, :ask, 10, 10, NULL, 100, 1000, 0.50, :delta, 0.01,
                             -0.02, 0.10, :now, :now, :now, 'fixture', true,
                             CAST('[]' AS json), :id)
                        """
                    ),
                    {
                        "snapshot_id": ids["snapshot"],
                        "occ_symbol": occ_symbol,
                        "strike": strike,
                        "expiration": now + timedelta(days=3),
                        "bid": bid,
                        "ask": ask,
                        "delta": delta,
                        "now": now,
                        "id": leg_id,
                    },
                )
            connection.execute(
                text(
                    """
                    INSERT INTO candidate
                        (event_revision_id, strategy_version_id, strategy_hash, snapshot_id, side,
                         short_leg_id, long_leg_id, spread_width,
                         conservative_displayed_credit, mid_credit, best_displayed_credit,
                         maximum_profit, maximum_loss, return_on_risk, short_delta,
                         delta_provenance, expected_move, implied_move_metadata,
                         distance_beyond_expected_move,
                         liquidity_metrics, quote_width_metrics, eligible, rejection_reasons,
                         rank_components, selection_context, selection_rank, id, created_at)
                    VALUES
                        (:revision_id, :strategy_id, :strategy_hash, :snapshot_id, 'BULL_PUT',
                         :short_leg_id,
                         :long_leg_id, 5, 0.25, 0.325, 0.40, 25, 475, 0.05263158, -0.05,
                         'fixture', 4, CAST('{}' AS json), 0.25, CAST('{}' AS json),
                         CAST('{}' AS json), true, CAST('[]' AS json), CAST('{}' AS json),
                         CAST('{}' AS json), 1, :id, :now)
                    """
                ),
                {
                    "revision_id": ids["revision_two"],
                    "strategy_id": ids["strategy"],
                    "strategy_hash": "a" * 64,
                    "snapshot_id": ids["snapshot"],
                    "short_leg_id": ids["short_leg"],
                    "long_leg_id": ids["long_leg"],
                    "id": ids["candidate"],
                    "now": now,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO signal
                        (candidate_id, event_revision_id, logical_event_id,
                         strategy_version_id, risk_policy_version_id, signal_at,
                         scheduled_entry_start, order_deadline, strategy_hash,
                         risk_policy_result, decision_reasons, idempotency_key, status,
                         invalidation_reason, id, created_at)
                    VALUES
                        (:candidate_id, :revision_id, :event_id, :strategy_id, :risk_id,
                         :now, :now, :deadline, :strategy_hash, CAST('{}' AS json),
                         CAST('[]' AS json), 'signal:test', 'SELECTED', NULL, :id, :now)
                    """
                ),
                {
                    "candidate_id": ids["candidate"],
                    "revision_id": ids["revision_two"],
                    "event_id": ids["event"],
                    "strategy_id": ids["strategy"],
                    "risk_id": ids["risk"],
                    "now": now,
                    "deadline": now + timedelta(minutes=15),
                    "strategy_hash": "a" * 64,
                    "id": ids["signal"],
                },
            )
            connection.execute(
                text("UPDATE signal SET status = 'ORDER_INTENT_CREATED' WHERE id = :id"),
                {"id": ids["signal"]},
            )
            with pytest.raises(DBAPIError, match="decision fields are immutable"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("UPDATE signal SET strategy_hash = :hash WHERE id = :id"),
                        {"hash": "e" * 64, "id": ids["signal"]},
                    )
            with pytest.raises(DBAPIError, match="cannot be deleted"):  # noqa: SIM117
                with connection.begin_nested():
                    connection.execute(
                        text("DELETE FROM signal WHERE id = :id"), {"id": ids["signal"]}
                    )
