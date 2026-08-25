import pytest
from pydantic import ValidationError

from spreadfinder.config import BrokerOperationalLevel, ExecutionMode, Settings

pytestmark = pytest.mark.safety


def test_defaults_cannot_transmit() -> None:
    settings = Settings()
    assert settings.execution_mode is ExecutionMode.SIMULATED
    assert settings.broker_level is BrokerOperationalLevel.DISABLED
    assert settings.allow_external_paper_orders is False
    assert settings.deployment_kill_switch is True
    with pytest.raises(PermissionError):
        settings.assert_external_paper_order_allowed("PAPER-1", settings.alpaca_base_url)


@pytest.mark.parametrize("mode", ["live", "production", "real"])
def test_live_like_modes_are_rejected(mode: str) -> None:
    with pytest.raises(ValidationError):
        Settings(execution_mode=mode)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "url",
    [
        "https://api.alpaca.markets",
        "https://example.invalid",
        "http://paper-api.alpaca.markets",
    ],
)
def test_live_and_unknown_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(alpaca_base_url=url)


def test_enabled_level_requires_every_gate() -> None:
    with pytest.raises(ValidationError):
        Settings(broker_level="paper_order_enabled", execution_mode="paper")
    with pytest.raises(ValidationError):
        Settings(
            broker_level="paper_order_enabled",
            execution_mode="paper",
            allow_external_paper_orders=True,
            deployment_kill_switch=False,
        )
    with pytest.raises(ValidationError):
        Settings(
            broker_level="paper_order_enabled",
            execution_mode="paper",
            allow_external_paper_orders=True,
            deployment_kill_switch=False,
            alpaca_account_id="PAPER-1",
            paper_account_allowlist_csv="PAPER-2",
        )


def test_all_gates_can_enable_only_allowlisted_paper_account() -> None:
    settings = Settings(
        broker_level="paper_order_enabled",
        execution_mode="paper",
        allow_external_paper_orders=True,
        deployment_kill_switch=False,
        alpaca_account_id="PAPER-1",
        paper_account_allowlist_csv="PAPER-1",
    )
    settings.assert_external_paper_order_allowed("PAPER-1", settings.alpaca_base_url)
    with pytest.raises(PermissionError):
        settings.assert_external_paper_order_allowed("PAPER-2", settings.alpaca_base_url)
