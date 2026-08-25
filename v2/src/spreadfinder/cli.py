"""Operational command line entrypoint."""

import json
from datetime import UTC, datetime

import httpx
import typer
from alembic import command
from alembic.config import Config as AlembicConfig

from spreadfinder.brokers.alpaca import AlpacaPaperAdapter
from spreadfinder.config import BrokerOperationalLevel, get_settings
from spreadfinder.db.session import build_session_factory
from spreadfinder.observability import configure_logging
from spreadfinder.operations import initialize_global_risk_state
from spreadfinder.runtime import ServiceRole, run_service
from spreadfinder.synthetic_acceptance import run_synthetic_acceptance

app = typer.Typer(no_args_is_help=True)


@app.command("config-check")
def config_check() -> None:
    """Validate settings and print only non-sensitive operational state."""

    settings = get_settings()
    typer.echo(
        json.dumps(
            {
                "execution_mode": settings.execution_mode.value,
                "broker_level": settings.broker_level.value,
                "external_paper_orders": settings.allow_external_paper_orders,
                "deployment_kill_switch": settings.deployment_kill_switch,
                "paper_account_allowlist_configured": bool(settings.paper_account_allowlist),
                "alpaca_credentials_configured": bool(
                    settings.alpaca_api_key and settings.alpaca_secret_key
                ),
                "bind_host": settings.bind_host,
                "port": settings.port,
            },
            sort_keys=True,
        )
    )


@app.command("db-upgrade")
def db_upgrade() -> None:
    """Apply committed migrations explicitly."""

    command.upgrade(AlembicConfig("alembic.ini"), "head")


@app.command("initialize-safety-state")
def initialize_safety_state() -> None:
    """Create the global database kill switch active; never clear an existing state."""

    settings = get_settings()
    sessions = build_session_factory(settings)
    with sessions.begin() as session:
        state, created = initialize_global_risk_state(session, now=datetime.now(UTC))
        result = {
            "created": created,
            "scope": state.scope,
            "database_kill_switch_active": state.active_kill_switch,
        }
    typer.echo(json.dumps(result, sort_keys=True))


@app.command("alpaca-diagnostic")
def alpaca_diagnostic() -> None:
    """Run only configured read-only paper account diagnostics; print no identifiers."""

    settings = get_settings()
    result: dict[str, object] = {
        "broker_level": settings.broker_level.value,
        "paper_endpoint_validated": True,
        "account_allowlist_configured": bool(settings.paper_account_allowlist),
        "credentials_configured": bool(settings.alpaca_api_key and settings.alpaca_secret_key),
        "network_check_performed": False,
    }
    if settings.broker_level is not BrokerOperationalLevel.DISABLED:
        account = AlpacaPaperAdapter(settings).account()
        result.update(
            {
                "network_check_performed": True,
                "account_id_matches": account.account_id == settings.alpaca_account_id,
                "account_status": account.status,
                "options_approved_level": account.approved_options_level,
                "options_level": account.options_level,
                "spread_permission_sufficient": account.options_level >= 3,
            }
        )
    typer.echo(json.dumps(result, sort_keys=True))


@app.command("service")
def service(role: ServiceRole, once: bool = typer.Option(False, "--once")) -> None:
    """Run one container process role."""

    settings = get_settings()
    configure_logging(settings.log_level)
    run_service(role, settings, once=once)


@app.command("healthcheck")
def healthcheck() -> None:
    """Container-local liveness probe with no secret-bearing output."""

    settings = get_settings()
    url = f"http://127.0.0.1:{settings.port}/healthz"
    try:
        response = httpx.get(url, timeout=2.0)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise typer.Exit(1) from exc
    typer.echo("healthy")


@app.command("synthetic-acceptance")
def synthetic_acceptance(code_commit: str = typer.Option("unknown", "--code-commit")) -> None:
    """Run the complete deterministic offline paper lifecycle and verify rerun safety."""

    settings = get_settings()
    result = run_synthetic_acceptance(build_session_factory(settings), code_commit=code_commit)
    typer.echo(json.dumps(result.as_dict(), sort_keys=True))
