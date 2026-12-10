PYTHON ?= .venv/bin/python
PYTHONPATH := shared/python:services/api:tests

.PHONY: test test-core test-deployed lint compose-config fixture e2e-google-docs e2e-google-docs-api

test-deployed:
	@test -n "$$DOCUMENT_TEST_URL" -a -n "$$DOCUMENT_TEST_PASSWORD_FILE" || (echo "Set DOCUMENT_TEST_URL and DOCUMENT_TEST_PASSWORD_FILE" >&2; exit 2)
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m pytest tests/deployed -q

test-core:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m pytest tests/test_file*.py -q

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m pytest tests -q
	node --test writer-tests/*.test.mjs

lint:
	$(PYTHON) -m compileall -q shared/python services/api/app services/worker/app
	node --check services/writer/src/typing-plan.js
	node --check services/writer/src/cdp-typing.js
	node --check services/writer/src/browser-controller.js
	node --check services/writer/src/server.js
	node --check services/writer/src/writer-tasks.js
	node --check scripts/durable_google_docs_fixture.mjs
	bash -n scripts/install-native.sh
	node --check scripts/document_ui_smoke.mjs
	bash -n services/writer/browser-entrypoint.sh
	sh -n services/writer/entrypoint.sh
	git diff --check

compose-config:
	@if command -v docker >/dev/null 2>&1; then docker compose config >/dev/null && echo "docker compose config passed"; else $(PYTHON) -c "from pathlib import Path; import yaml; yaml.safe_load(Path('compose.yaml').read_text()); print('compose YAML structural check passed (docker unavailable)')"; fi

fixture:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m pytest tests/test_core.py -q

# Opt-in deployment-host checks: create fresh cloud test documents only.
e2e-google-docs:
	node scripts/google_docs_e2e.mjs

e2e-google-docs-api:
	$(PYTHON) scripts/google_docs_api_e2e.py
