from pathlib import Path


def test_core_and_ledgers_do_not_import_alpaca_adapter() -> None:
    package = Path(__file__).parents[1] / "src" / "spreadfinder"
    neutral_paths = [
        package / "domain",
        package / "db",
        package / "services",
        package / "providers",
        package / "jobs.py",
        package / "calendar.py",
        package / "replay.py",
        package / "reports.py",
        package / "operations.py",
    ]
    violations: list[str] = []
    for path in neutral_paths:
        files = path.rglob("*.py") if path.is_dir() else (path,)
        for source in files:
            if "alpaca" in source.read_text().casefold():
                violations.append(str(source.relative_to(package)))
    assert violations == []


def test_alpaca_is_isolated_to_adapter_configuration_cli_docs_and_fixtures() -> None:
    root = Path(__file__).parents[1]
    source_mentions = [
        path.relative_to(root).as_posix()
        for path in (root / "src" / "spreadfinder").rglob("*.py")
        if "alpaca" in path.read_text().casefold()
    ]
    assert set(source_mentions) <= {
        "src/spreadfinder/brokers/alpaca.py",
        "src/spreadfinder/cli.py",
        "src/spreadfinder/config.py",
    }
