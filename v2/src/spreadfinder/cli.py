"""Operational command line entrypoint."""

import json

import typer
from alembic import command
from alembic.config import Config as AlembicConfig

from spreadfinder.brokers.alpaca import AlpacaPaperAdapter
from spreadfinder.config import BrokerOperationalLevel, get_settings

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
