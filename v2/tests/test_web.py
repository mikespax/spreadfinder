from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from spreadfinder.config import Settings
from spreadfinder.db.base import Base
from spreadfinder.web import PAPER_BANNER, create_app
from tests.test_reports import _seed_completed_position

_TEST_TOKEN = "private-test-token"


@pytest.fixture
def sessions() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _settings(token: str | None = _TEST_TOKEN) -> Settings:
    return Settings(
        database_url=SecretStr("sqlite+pysqlite://"),
        dashboard_token=None if token is None else SecretStr(token),
    )


def _client(sessions: sessionmaker[Session], token: str | None = _TEST_TOKEN) -> TestClient:
    return TestClient(create_app(settings=_settings(token), session_factory=sessions))


def test_dashboard_fails_closed_without_authentication(sessions: sessionmaker[Session]) -> None:
    with _client(sessions) as client:
        assert client.get("/healthz").json() == {"status": "ok", "paper_only": True}
        assert client.get("/").status_code == 401
        assert client.get("/", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/docs").status_code == 404
    with _client(sessions, token=None) as unconfigured:
        response = unconfigured.get("/", headers={"Authorization": "Bearer anything"})
        assert response.status_code == 503
        assert "anything" not in response.text


def test_all_dashboard_pages_are_read_only_and_show_paper_banner(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        _seed_completed_position(session)
    headers = {"Authorization": "Bearer private-test-token"}
    with _client(sessions) as client:
        assert client.get("/readyz").json() == {"status": "ready", "paper_only": True}
        for path in (
            "/",
            "/events",
            "/candidates",
            "/orders",
            "/positions",
            "/reports",
            "/kill-switches",
        ):
            response = client.get(path, headers=headers)
            assert response.status_code == 200, path
            assert PAPER_BANNER in response.text
            assert "<form" not in response.text
            assert "private-test-token" not in response.text
            assert "sqlite+pysqlite" not in response.text
            assert "SYNTHETIC-PAPER" not in response.text
        for path in ("/orders", "/positions", "/kill-switches"):
            assert client.post(path, headers=headers).status_code == 405


def test_private_report_api_and_metrics_are_sanitized(sessions: sessionmaker[Session]) -> None:
    headers = {"Authorization": "Bearer private-test-token"}
    start = datetime(2026, 8, 17, tzinfo=UTC)
    end = start + timedelta(days=7)
    params = {"period_start": start.isoformat(), "period_end": end.isoformat()}
    with _client(sessions) as client:
        daily = client.get("/api/reports/daily", params=params, headers=headers)
        assert daily.status_code == 200
        assert daily.json()["report_type"] == "daily_operations"
        weekly = client.get("/api/reports/weekly", params=params, headers=headers)
        assert weekly.status_code == 200
        assert weekly.json()["report_type"] == "weekly_experiment"
        metrics = client.get("/metrics", headers=headers)
        assert metrics.status_code == 200
        assert "spreadfinder_kill_switch_active" in metrics.text
        combined = daily.text + weekly.text + metrics.text
        assert "private-test-token" not in combined
        assert "sqlite+pysqlite" not in combined


def test_report_api_rejects_naive_and_reversed_ranges(sessions: sessionmaker[Session]) -> None:
    headers = {"Authorization": "Bearer private-test-token"}
    with _client(sessions) as client:
        naive = client.get(
            "/api/reports/daily",
            params={"period_start": "2026-08-01T00:00:00", "period_end": "2026-08-02T00:00:00"},
            headers=headers,
        )
        assert naive.status_code == 422
        reversed_period = client.get(
            "/api/reports/weekly",
            params={
                "period_start": "2026-08-02T00:00:00Z",
                "period_end": "2026-08-01T00:00:00Z",
            },
            headers=headers,
        )
        assert reversed_period.status_code == 422
