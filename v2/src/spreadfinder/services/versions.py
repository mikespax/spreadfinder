"""Creation-only services for immutable strategy and risk-policy versions."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from spreadfinder.db.models import RiskPolicyVersion, StrategyVersion
from spreadfinder.domain.strategy import StrategyConfig, canonical_json_hash


def ensure_strategy_version(
    session: Session,
    config: StrategyConfig,
    *,
    code_commit: str,
    data_contract_version: str = "1",
) -> StrategyVersion:
    existing = session.scalar(
        select(StrategyVersion).where(
            StrategyVersion.strategy_identifier == config.strategy_identifier,
            StrategyVersion.semantic_version == config.semantic_version,
        )
    )
    if existing is not None:
        if existing.configuration_hash != config.configuration_hash:
            raise ValueError("a strategy semantic version cannot be rebound to new configuration")
        return existing
    version = StrategyVersion(
        strategy_identifier=config.strategy_identifier,
        human_name=config.label,
        semantic_version=config.semantic_version,
        canonical_configuration=config.canonical_configuration,
        configuration_hash=config.configuration_hash,
        activation_state="active",
        paper_only=True,
        management_policy_identifier=config.management_policy_identifier,
        code_commit=code_commit,
        data_contract_version=data_contract_version,
    )
    session.add(version)
    session.flush()
    return version


def ensure_risk_policy_version(
    session: Session, configuration: dict[str, Any]
) -> RiskPolicyVersion:
    identifier = str(configuration["policy_identifier"])
    semantic_version = str(configuration["semantic_version"])
    configuration_hash = canonical_json_hash(configuration)
    existing = session.scalar(
        select(RiskPolicyVersion).where(
            RiskPolicyVersion.policy_identifier == identifier,
            RiskPolicyVersion.semantic_version == semantic_version,
        )
    )
    if existing is not None:
        if existing.configuration_hash != configuration_hash:
            raise ValueError("a risk-policy semantic version cannot be rebound")
        return existing
    version = RiskPolicyVersion(
        policy_identifier=identifier,
        semantic_version=semantic_version,
        canonical_configuration=configuration,
        configuration_hash=configuration_hash,
    )
    session.add(version)
    session.flush()
    return version
