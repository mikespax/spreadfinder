"""Fail-closed runtime configuration."""

from enum import StrEnum
from functools import lru_cache
from typing import Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ExecutionMode(StrEnum):
    SIMULATED = "simulated"
    PAPER = "paper"


class BrokerOperationalLevel(StrEnum):
    DISABLED = "disabled"
    READ_ONLY = "read_only"
    PAPER_ORDER_ENABLED = "paper_order_enabled"


ALLOWED_ALPACA_PAPER_URLS = frozenset(
    {
        "https://paper-api.alpaca.markets",
    }
)


class Settings(BaseSettings):
    """Environment settings whose defaults cannot transmit an external order."""

    model_config = SettingsConfigDict(
        env_prefix="SPREADFINDER_",
        env_file=None,
        extra="forbid",
        case_sensitive=False,
        frozen=True,
    )

    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://spreadfinder:spreadfinder@127.0.0.1:55432/spreadfinder"
    )
    execution_mode: ExecutionMode = ExecutionMode.SIMULATED
    broker_level: BrokerOperationalLevel = BrokerOperationalLevel.DISABLED
    alpaca_base_url: str = "https://paper-api.alpaca.markets"
    allow_external_paper_orders: bool = False
    paper_account_allowlist_csv: str = ""
    alpaca_account_id: str | None = None
    alpaca_api_key: SecretStr | None = None
    alpaca_secret_key: SecretStr | None = None
    deployment_kill_switch: bool = True
    bind_host: str = "127.0.0.1"
    port: int = Field(default=8766, ge=1024, le=65535)
    dashboard_token: SecretStr | None = None
    log_level: str = "INFO"
    reconciliation_max_age_seconds: int = Field(default=120, ge=1)
    disk_warning_percent: int = Field(default=85, ge=1, le=99)
    backup_max_age_seconds: int = Field(default=172_800, ge=60)

    @property
    def paper_account_allowlist(self) -> frozenset[str]:
        return frozenset(
            value.strip() for value in self.paper_account_allowlist_csv.split(",") if value.strip()
        )

    @model_validator(mode="after")
    def validate_paper_boundary(self) -> Self:
        if self.alpaca_base_url not in ALLOWED_ALPACA_PAPER_URLS:
            raise ValueError("alpaca_base_url is not an explicitly allowlisted paper endpoint")

        if self.broker_level is BrokerOperationalLevel.PAPER_ORDER_ENABLED:
            if self.execution_mode is not ExecutionMode.PAPER:
                raise ValueError("paper_order_enabled requires execution_mode=paper")
            if not self.allow_external_paper_orders:
                raise ValueError("paper_order_enabled requires ALLOW_EXTERNAL_PAPER_ORDERS=true")
            if not self.alpaca_account_id:
                raise ValueError("paper_order_enabled requires an explicit paper account ID")
            if self.alpaca_account_id not in self.paper_account_allowlist:
                raise ValueError("paper account ID is not allowlisted")
        return self

    @field_validator("alpaca_base_url", mode="before")
    @classmethod
    def normalize_alpaca_base_url(cls, value: object) -> object:
        return value.rstrip("/") if isinstance(value, str) else value

    @field_validator("alpaca_account_id", "alpaca_api_key", "alpaca_secret_key", mode="before")
    @classmethod
    def normalize_optional_alpaca_values(cls, value: object) -> object:
        """Treat Compose-safe empty optional values as absent credentials."""

        if isinstance(value, str):
            normalized = value.strip()
            return normalized or None
        return value

    def assert_external_paper_order_allowed(
        self, account_id: str, base_url: str, *, risk_reducing: bool = False
    ) -> None:
        """Recheck every independent gate immediately before transmission."""

        if self.execution_mode is not ExecutionMode.PAPER:
            raise PermissionError("execution mode is not paper")
        if self.broker_level is not BrokerOperationalLevel.PAPER_ORDER_ENABLED:
            raise PermissionError("broker operational level does not permit paper orders")
        if not self.allow_external_paper_orders:
            raise PermissionError("external paper-order gate is disabled")
        if self.deployment_kill_switch and not risk_reducing:
            raise PermissionError("deployment kill switch is active")
        if base_url.rstrip("/") != self.alpaca_base_url:
            raise PermissionError("broker URL does not match the validated configured endpoint")
        if account_id != self.alpaca_account_id:
            raise PermissionError("paper account does not match the validated configured account")
        if account_id not in self.paper_account_allowlist:
            raise PermissionError("configured paper account is not allowlisted")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
