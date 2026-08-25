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
        "https://broker-api.sandbox.alpaca.markets",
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


def test_deployment_kill_blocks_entry_but_not_explicit_risk_reduction() -> None:
    settings = Settings(
        broker_level="paper_order_enabled",
        execution_mode="paper",
        allow_external_paper_orders=True,
        deployment_kill_switch=True,
        alpaca_account_id="PAPER-1",
        paper_account_allowlist_csv="PAPER-1",
    )
    with pytest.raises(PermissionError, match="kill switch"):
        settings.assert_external_paper_order_allowed("PAPER-1", settings.alpaca_base_url)
    settings.assert_external_paper_order_allowed(
        "PAPER-1", settings.alpaca_base_url, risk_reducing=True
    )


def test_runtime_account_must_equal_configured_account_even_if_both_allowlisted() -> None:
    settings = Settings(
        broker_level="paper_order_enabled",
        execution_mode="paper",
        allow_external_paper_orders=True,
        deployment_kill_switch=False,
        alpaca_account_id="EXPECTED-A",
        paper_account_allowlist_csv="EXPECTED-A,OTHER-B",
    )
    with pytest.raises(PermissionError, match="configured account"):
        settings.assert_external_paper_order_allowed("OTHER-B", settings.alpaca_base_url)


def test_settings_cannot_be_mutated_after_validation() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.alpaca_base_url = "https://api.alpaca.markets"


def test_runtime_url_must_equal_configured_paper_url() -> None:
    settings = Settings(
        broker_level="paper_order_enabled",
        execution_mode="paper",
        allow_external_paper_orders=True,
        deployment_kill_switch=False,
        alpaca_account_id="PAPER-1",
        paper_account_allowlist_csv="PAPER-1",
        alpaca_base_url="https://paper-api.alpaca.markets",
    )
    with pytest.raises(PermissionError, match="configured endpoint"):
        settings.assert_external_paper_order_allowed(
            "PAPER-1", "https://broker-api.sandbox.alpaca.markets"
        )


def test_empty_optional_broker_values_from_compose_are_absent() -> None:
    settings = Settings(
        alpaca_account_id=" ",
        alpaca_api_key="",
        alpaca_secret_key="   ",
    )
    assert settings.alpaca_account_id is None
    assert settings.alpaca_api_key is None
    assert settings.alpaca_secret_key is None
