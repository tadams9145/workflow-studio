# Workstation commands only. Release qualification stays in scripts/gate.sh.
SHELL := /bin/bash
.DEFAULT_GOAL := help
.NOTPARALLEL:
export UV_PYTHON_DOWNLOADS := never
export UV_PROJECT_ENVIRONMENT := .venv
PY := .venv/bin/python
TSC := studio-ui/node_modules/.bin/tsc
CLIENT := packages/workflow-studio-client
export PORT

.PHONY: help doctor setup build dev demo check test test-ui test-sdk test-integration azure-validate verify
help: ## List local commands
	@awk -F ':|## ' '/^[a-z-]+:.*## / {printf "  make %-17s %s\n", $$1, $$3}' Makefile

doctor: ## Check required tools and report optional verification tools
	@set -eu; for tool in git uv node npm; do \
		command -v "$$tool" >/dev/null || { echo "Missing $$tool. See README.md"; exit 1; }; \
	done; \
	[[ $$(uv --version | cut -d' ' -f2) = 0.11.16 ]] || { echo 'Use uv 0.11.16'; exit 1; }; \
	[[ $$(node -p 'process.versions.node.split(".")[0]') = 24 ]] || { echo 'Use Node 24'; exit 1; }; \
	python=$$(uv python find "$$(cat .python-version)"); \
	"$$python" -I -c 'import platform, pathlib, sys; sys.exit(0 if platform.python_implementation()=="CPython" and platform.python_version()==pathlib.Path(".python-version").read_text().strip() else "Use CPython from .python-version")'; \
	"$$python" --version; uv --version; node --version; npm --version; git --version; \
	if [[ -x "$${STUDIO_BROWSER_EXECUTABLE:-}" && -f "$${STUDIO_BROWSER_EXECUTABLE:-}" ]]; then echo "Browser configured"; else echo "Keyboard check pending. Set STUDIO_BROWSER_EXECUTABLE"; fi; \
	if command -v bicep >/dev/null; then bicep --version; else echo "Template check pending. Install Bicep CLI 0.49.2"; fi

setup: doctor ## Install locked Python and UI dependencies
	uv sync --locked --all-packages --extra postgres --group dev
	cd studio-ui && npm ci --ignore-scripts --no-audit --no-fund

build: ## Rebuild UI, API reference and product guides
	cd studio-ui && npm run build
	@unset STUDIO_STORE_MAC_KEY_FILE; STUDIO_STORE_MAC_KEY="$$($(PY) -c 'import secrets; print(secrets.token_hex(32))')" \
		$(PY) scripts/build_api_docs.py --output studio-ui/dist/api-docs
	$(PY) scripts/build_guides.py --output studio-ui/dist/guides

dev: build ## Run disposable Studio on loopback, default PORT=8787
demo: build ## Run the seeded synthetic demo, default PORT=8788
dev demo:
	@set -eu; \
	if [[ -n "$${STUDIO_DATABASE_URL:-}" || "$${STUDIO_PROFILE:-development}" != development || "$${STUDIO_SIGN_IN_MODE:-local}" != local ]]; then \
		echo 'Use a local development shell with STUDIO_DATABASE_URL unset'; exit 1; \
	fi; \
	unset STUDIO_STORE_MAC_KEY STUDIO_STORE_MAC_KEY_FILE; \
	export BROKER_MODEL_ADAPTER=scripted; \
	exec .venv/bin/workflow-studio dev $(if $(filter demo,$@),--seeded) \
		--ui-directory studio-ui/dist --port "$${PORT:-$(if $(filter demo,$@),8788,8787)}"

check: ## Check types, style, documentation and generated contracts
	uv lock --check --offline
	.venv/bin/ruff check
	.venv/bin/ruff format --check
	$(PY) -m mypy
	cd studio-ui && npm run typecheck
	$(PY) scripts/check_doc_links.py
	$(PY) scripts/build_certified_types.py --check
	$(PY) scripts/build_type_parity.py --check
	$(PY) scripts/gate_support.py generated

test: ## Run the default Python suite
	$(PY) -m pytest -q -rs --tb=short

test-ui: ## Run the UI unit tests
	node --test studio-ui/tests/*.test.mjs

test-sdk: ## Compare compiled clients and test both SDKs
	@set -eu; out=$$(mktemp -d); trap 'rm -rf "$$out"' EXIT; \
	$(TSC) -p $(CLIENT) --noEmitOnError --outDir "$$out"; \
	diff -rq $(CLIENT)/dist "$$out" || { echo 'Rebuild client dist as described in CONTRIBUTING.md'; exit 1; }
	node --test $(CLIENT)/*.test.mjs
	$(PY) -m pytest -q --tb=short studio_tests/test_sdk*.py

test-integration: ## Run the synthetic VM suite and pricing cases
	bash scripts/vm/integration.sh

azure-validate: ## Check both parameter plans and compile Bicep offline
	$(PY) -m pipelines.scripts.platform_plan --target sandbox
	$(PY) -m pipelines.scripts.platform_plan --target vm
	$(PY) scripts/vm/check_templates.py

verify: doctor build check test-ui test-sdk test-integration azure-validate ## Run the complete local sequence including headless keyboard checks
	$(PY) scripts/vm/keyboard.py
	$(MAKE) test
