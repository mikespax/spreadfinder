from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_generated_deployment_env_has_distinct_database_roles_and_closed_gates(
    tmp_path: Path,
) -> None:
    target = tmp_path / "deployment.env"
    generated = subprocess.run(  # noqa: S603 - committed local script with controlled arguments
        [str(ROOT / "scripts/generate-deployment-env.sh"), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )
    values = dict(line.split("=", 1) for line in target.read_text(encoding="utf-8").splitlines())
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert values["SPREADFINDER_DB_ADMIN_USER"] == "spreadfinder_admin"
    assert values["SPREADFINDER_DB_APP_USER"] == "spreadfinder_app"
    assert values["SPREADFINDER_DB_ADMIN_PASSWORD"]
    assert values["SPREADFINDER_DB_APP_PASSWORD"]
    assert values["SPREADFINDER_DB_ADMIN_PASSWORD"] != values["SPREADFINDER_DB_APP_PASSWORD"]
    assert values["SPREADFINDER_BROKER_LEVEL"] == "disabled"
    assert values["SPREADFINDER_ALLOW_EXTERNAL_PAPER_ORDERS"] == "false"
    assert values["SPREADFINDER_DEPLOYMENT_KILL_SWITCH"] == "true"
    assert values["SPREADFINDER_DB_ADMIN_PASSWORD"] not in generated.stdout
    assert values["SPREADFINDER_DB_APP_PASSWORD"] not in generated.stdout


def test_legacy_env_upgrade_is_atomic_and_preserves_bootstrap_identity(tmp_path: Path) -> None:
    target = tmp_path / "legacy.env"
    target.write_text(
        "SPREADFINDER_DB_PASSWORD=legacy-secret\nSPREADFINDER_BROKER_LEVEL=disabled\n",
        encoding="utf-8",
    )
    target.chmod(0o600)
    completed = subprocess.run(  # noqa: S603 - committed local script with controlled arguments
        [
            str(ROOT / "scripts/upgrade-legacy-env-role-split.sh"),
            str(target),
            "--confirm-existing-volume",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    upgraded = target.read_text(encoding="utf-8")
    assert "SPREADFINDER_DB_PASSWORD=" not in upgraded
    assert "SPREADFINDER_DB_ADMIN_USER=spreadfinder\n" in upgraded
    assert "SPREADFINDER_DB_ADMIN_PASSWORD=legacy-secret\n" in upgraded
    assert "SPREADFINDER_DB_APP_USER=spreadfinder_app\n" in upgraded
    assert "SPREADFINDER_BROKER_LEVEL=disabled\n" in upgraded
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    backups = list(tmp_path.glob("legacy.env.before-role-split.*"))
    assert len(backups) == 1
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    assert "legacy-secret" not in completed.stdout
    assert "legacy-secret" not in completed.stderr


def test_legacy_env_upgrade_refuses_partial_or_completed_role_split(tmp_path: Path) -> None:
    for suffix, role_line in (
        ("partial", "SPREADFINDER_DB_ADMIN_USER=spreadfinder\n"),
        ("complete", "SPREADFINDER_DB_APP_PASSWORD=already-set\n"),
    ):
        target = tmp_path / f"{suffix}.env"
        target.write_text(
            "SPREADFINDER_DB_PASSWORD=legacy-secret\n" + role_line,
            encoding="utf-8",
        )
        target.chmod(0o600)
        completed = subprocess.run(  # noqa: S603 - committed local script
            [
                str(ROOT / "scripts/upgrade-legacy-env-role-split.sh"),
                str(target),
                "--confirm-existing-volume",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 6
        assert "refusing a partial or repeated" in completed.stderr
        assert target.read_text(encoding="utf-8").endswith(role_line)


def test_restore_requires_confirmation_before_invoking_docker(tmp_path: Path) -> None:
    backup = tmp_path / "sample.dump"
    backup.write_bytes(b"fixture")
    env_file = tmp_path / "deployment.env"
    env_file.write_text("placeholder=true\n", encoding="utf-8")
    completed = subprocess.run(  # noqa: S603 - committed local script
        [str(ROOT / "scripts/restore-test.sh"), str(backup)],
        env={**os.environ, "SPREADFINDER_ENV_FILE": str(env_file)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 6
    assert "refusing database recreation" in completed.stderr


def test_restore_requires_checksum_sidecar_before_invoking_docker(tmp_path: Path) -> None:
    backup = tmp_path / "sample.dump"
    backup.write_bytes(b"fixture")
    env_file = tmp_path / "deployment.env"
    env_file.write_text("placeholder=true\n", encoding="utf-8")
    completed = subprocess.run(  # noqa: S603 - committed local script
        [str(ROOT / "scripts/restore-test.sh"), str(backup)],
        env={
            **os.environ,
            "SPREADFINDER_ENV_FILE": str(env_file),
            "SPREADFINDER_RESTORE_TEST_CONFIRM": ("drop-and-recreate:spreadfinder_restore_test"),
        },
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 7
    assert "SHA-256 sidecar is missing" in completed.stderr


def test_deployment_contract_keeps_runtime_role_and_broker_options_explicit() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "SPREADFINDER_DB_APP_PASSWORD" in compose
    assert "SPREADFINDER_DB_ADMIN_PASSWORD" in compose
    assert "SPREADFINDER_ALPACA_ACCOUNT_ID" in compose
    assert "SPREADFINDER_ALPACA_API_KEY" in compose
    assert "SPREADFINDER_ALPACA_SECRET_KEY" in compose
    assert "SPREADFINDER_PAPER_ACCOUNT_ALLOWLIST_CSV" in compose
    role_init = (ROOT / "scripts/postgres-role-init.sh").read_text(encoding="utf-8")
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION" in role_init
    assert "\\getenv app_password SPREADFINDER_DB_APP_PASSWORD" in role_init
    restore = (ROOT / "scripts/restore-test.sh").read_text(encoding="utf-8")
    assert 'audit_restore_action "restore_test.requested"' in restore
    assert 'audit_restore_action "restore_test.completed"' in restore
