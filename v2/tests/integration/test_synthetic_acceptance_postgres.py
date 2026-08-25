from __future__ import annotations

import os
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.db.models import AuditLog, ReportRun, RiskState
from spreadfinder.synthetic_acceptance import run_synthetic_acceptance

pytestmark = [pytest.mark.integration, pytest.mark.e2e]


@pytest.fixture
def sessions() -> sessionmaker[Session]:
    url = os.environ.get("SPREADFINDER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SPREADFINDER_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    connection: Connection = engine.connect()
    outer = connection.begin()
    factory = sessionmaker(
        connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    yield factory
    outer.rollback()
    connection.close()
    engine.dispose()


def test_complete_synthetic_acceptance_and_idempotent_rerun(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        session.execute(delete(RiskState))
        session.add(
            RiskState(
                scope="global",
                open_risk=Decimal("0"),
                new_risk_today=Decimal("0"),
                active_kill_switch=False,
                reason="isolated synthetic acceptance database",
                changed_by="synthetic_acceptance_harness",
            )
        )
    first = run_synthetic_acceptance(sessions, code_commit="synthetic-acceptance-test")
    assert not first.rerun
    assert first.early_close_verified
    assert first.candidates > first.eligible_candidates >= 2
    assert (first.signals, first.order_intents, first.fills, first.positions) == (1, 1, 2, 1)
    assert first.broker_orders == 1
    assert first.realized_pnl is not None

    second = run_synthetic_acceptance(sessions, code_commit="synthetic-acceptance-test")
    assert second.rerun
    assert second.as_dict() | {"rerun": False} == first.as_dict()

    with sessions.begin() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "synthetic_acceptance.complete")
            )
            == 1
        )
        report_types = set(session.scalars(select(ReportRun.report_type)))
        assert {"counterfactual", "daily_operations", "weekly_experiment"} <= report_types
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None
        assert not risk.active_kill_switch
        assert risk.changed_by == "synthetic_acceptance_harness"


def test_synthetic_acceptance_refuses_an_unprepared_database(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        session.execute(delete(RiskState))

    with pytest.raises(
        AssertionError,
        match="requires an explicitly prepared isolated harness risk state",
    ):
        run_synthetic_acceptance(sessions, code_commit="synthetic-acceptance-test")

    with sessions.begin() as session:
        assert session.scalar(select(func.count()).select_from(RiskState)) == 0


@pytest.mark.parametrize("active_kill_switch", [False, True])
def test_synthetic_acceptance_refuses_a_non_harness_risk_state(
    sessions: sessionmaker[Session], active_kill_switch: bool
) -> None:
    with sessions.begin() as session:
        session.execute(delete(RiskState))
        session.add(
            RiskState(
                scope="global",
                active_kill_switch=active_kill_switch,
                reason="production safety state",
                changed_by="deployment_initializer",
            )
        )

    with pytest.raises(
        AssertionError,
        match="refuses to clear or bypass the database kill switch",
    ):
        run_synthetic_acceptance(sessions, code_commit="synthetic-acceptance-test")

    with sessions.begin() as session:
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None
        assert risk.active_kill_switch is active_kill_switch
        assert risk.changed_by == "deployment_initializer"
