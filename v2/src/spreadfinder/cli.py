"""Operational command line entrypoint."""

import json

import typer
from alembic import command
from alembic.config import Config as AlembicConfig

from spreadfinder.config import get_settings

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
