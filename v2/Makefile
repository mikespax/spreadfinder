SHELL := /bin/bash
UV := .venv/bin/uv

.PHONY: sync format format-check lint typecheck test test-integration test-safety e2e-synthetic compose-validate smoke

sync:
	python3 -m venv .venv
	.venv/bin/python -m pip install --disable-pip-version-check uv
	$(UV) sync --frozen

format:
	$(UV) run ruff format src tests migrations
	$(UV) run ruff check --fix src tests migrations

format-check:
	$(UV) run ruff format --check src tests migrations

lint:
	$(UV) run ruff check src tests migrations

typecheck:
	$(UV) run mypy src

test:
	$(UV) run pytest -m "not integration and not e2e" \
		--cov=spreadfinder.domain --cov=spreadfinder.calendar \
		--cov=spreadfinder.providers --cov=spreadfinder.replay \
		--cov-report=term-missing

test-integration:
	@test -n "$${SPREADFINDER_TEST_DATABASE_URL:-}" || \
		{ echo "SPREADFINDER_TEST_DATABASE_URL is required" >&2; exit 2; }
	$(UV) run pytest -m integration

test-safety:
	$(UV) run pytest -m safety

e2e-synthetic:
	$(UV) run pytest -m e2e -vv

compose-validate:
	SPREADFINDER_DB_ADMIN_PASSWORD=compose-validation-admin-only \
	SPREADFINDER_DB_APP_PASSWORD=compose-validation-app-only \
	SPREADFINDER_DASHBOARD_TOKEN=compose-validation-only \
	docker compose --profile tools -p spreadfinder-paper-v2 -f compose.yaml config --quiet

smoke:
	./scripts/smoke.sh
