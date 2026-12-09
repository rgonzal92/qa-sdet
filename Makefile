# Developer commands (docs/GUIDE.md "Development"). Python tools run from the repo-local .venv (uv); nothing is installed
# globally. CI runs these same targets. The plugin itself never uses any of this: it runs on the system python3.
ifndef CHECK_JOBS
.NOTPARALLEL:  # one target at a time, readable output (a shell alias may add -j); only `make check` runs its targets at once
endif
.DEFAULT_GOAL := check
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c

UV ?= uv
RUN := $(UV) run --locked
BIN := .venv/bin
# Release binaries, checked against these SHA-256 sums (from each release's checksums file, 2026-11-25). Linux x64.
GITLEAKS_VERSION := 8.30.1
GITLEAKS_SHA256 := 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
ACTIONLINT_VERSION := 1.7.12
ACTIONLINT_SHA256 := 8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
# make mutation: a bounded trial on the redactor, the host rules and the verdict (a few minutes)
MUTANTS ?= qa_sdet.scrub.* qa_sdet.core.x_url_allowed__* qa_sdet.core.x_allowed_hosts__* qa_sdet.results.x_verdict__*

.PHONY: setup hooks format lint typecheck typecheck-pi test test-runtime test-pi test-browser coverage security validate architecture mutation bump check

CHECKS := lint typecheck typecheck-pi test test-runtime validate security
check: ## the routine local gate: its targets at once (test-pi after them), each one's output kept together (CI runs the same pieces)
	@# -j only when no -j came from outside: under a jobserver the sub-make shares it, and a second -j warns
	@$(MAKE) --no-print-directory $(if $(findstring jobserver,$(MAKEFLAGS)),,-j) --output-sync=target CHECK_JOBS=1 $(CHECKS)
	@# after the rest, alone: its tests time children by the clock, and fail beside two suites on every core
	@$(MAKE) --no-print-directory test-pi

setup: ## .venv from uv.lock, plus the pinned gitleaks and actionlint
	$(UV) sync --locked
	@$(MAKE) --no-print-directory $(BIN)/gitleaks $(BIN)/actionlint

$(BIN)/gitleaks:
	curl -sSfL -o $@.tar.gz https://github.com/gitleaks/gitleaks/releases/download/v$(GITLEAKS_VERSION)/gitleaks_$(GITLEAKS_VERSION)_linux_x64.tar.gz
	echo "$(GITLEAKS_SHA256)  $@.tar.gz" | sha256sum -c --quiet -
	tar -xzf $@.tar.gz -C $(BIN) gitleaks
	rm -f $@.tar.gz

$(BIN)/actionlint:
	curl -sSfL -o $@.tar.gz https://github.com/rhysd/actionlint/releases/download/v$(ACTIONLINT_VERSION)/actionlint_$(ACTIONLINT_VERSION)_linux_amd64.tar.gz
	echo "$(ACTIONLINT_SHA256)  $@.tar.gz" | sha256sum -c --quiet -
	tar -xzf $@.tar.gz -C $(BIN) actionlint
	rm -f $@.tar.gz

hooks: ## install the Git pre-commit hooks (Git's; the plugin's Claude Code hooks are hooks/)
	$(RUN) pre-commit install

format: ## format and apply safe lint fixes
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

lint: ## ruff lint and format check, workflow lint
	$(RUN) ruff check .
	$(RUN) ruff format --check .
	$(BIN)/actionlint

typecheck: ## mypy against the Python 3.12 runtime floor
	$(RUN) mypy lib/qa_sdet hooks bin/qa-mem tools

test: ## the unittest suite in .venv (property tests included), a process per test file (tools/run_tests.py)
	$(RUN) python tools/run_tests.py

test-runtime: ## the runtime contract: the same suite on Python 3.12 with the standard library only
	$(UV) run --no-project --python 3.12 python tools/run_tests.py

# Pi's own install carries the types pi/ imports (its peer dependencies); the repo keeps zero npm dependencies
PI_HOME ?= $(HOME)/.pi/agent/install
PI_MODULES ?= $(PI_HOME)/releases/$(shell cat $(PI_HOME)/current-version 2>/dev/null)/node_modules

typecheck-pi: ## tsc --noEmit on pi/ and tests/pi/ against an installed Pi's types (TypeScript pinned, fetched by npx)
	@if [ -d "$(PI_MODULES)/@earendil-works/pi-coding-agent" ] && command -v npx >/dev/null; then \
		npx -y -p typescript@5.9.3 tsc -p pi/tsconfig.json --baseUrl "$(PI_MODULES)" --typeRoots "$(PI_MODULES)/@types"; \
	else echo "typecheck-pi: no Pi install at $(PI_MODULES) or no npx; skipping"; fi

test-pi: ## Pi extension bridge and hook integration tests (Node 22+ strip-types, zero npm deps)
	@if command -v node >/dev/null; then \
		major=$$(node -p 'process.versions.node.split(".")[0]'); \
		if [ "$$major" -ge 24 ] || node -e 'process.exit(process.features?.typescript ? 0 : 1)' 2>/dev/null; then \
			node --test tests/pi/*.test.ts; \
		elif [ "$$major" -ge 22 ]; then \
			node --experimental-strip-types --test tests/pi/*.test.ts; \
		else echo "test-pi: node >= 22 required (found v$$major); skipping"; fi; \
	else echo "test-pi: node is not on PATH; skipping (CI runs it)"; fi

test-browser: ## the agent-free commands against tests/fixture in a real browser (playwright-cli + Chrome or Edge; no QA run open), a process per test on half the cores
	QA_SDET_BROWSER=1 $(RUN) python tools/run_tests.py --per-test test_browser.py

coverage: ## line and branch coverage, hooks and bin/qa-mem subprocesses included, a process per test file; writes coverage.xml
	$(RUN) coverage erase
	$(RUN) python tools/run_tests.py --coverage
	$(RUN) coverage combine -q
	$(RUN) coverage report
	$(RUN) coverage xml -q

security: ## secrets in the full history and the working tree; known vulnerabilities in the dev dependencies
	$(BIN)/gitleaks git --redact --no-banner --config .gitleaks.toml .
	$(BIN)/gitleaks dir --redact --no-banner --config .gitleaks.toml .
	$(UV) export --locked --format requirements.txt --all-groups --no-emit-project --quiet -o $(BIN)/../audit-requirements.txt
	$(RUN) pip-audit -r $(BIN)/../audit-requirements.txt --require-hashes --disable-pip --progress-spinner off

validate: ## Claude Code's plugin validator (when claude is on PATH) and the docs-code contracts
	@if command -v claude >/dev/null; then \
		claude plugin validate . && claude plugin validate .claude-plugin/marketplace.json; \
	else echo "validate: claude is not on PATH; skipping claude plugin validate (CI runs it)"; fi
	$(RUN) python -m unittest discover -s tests -p test_docs.py

architecture: ## import boundaries (the guard imports nothing from lib) and lib's copy of the guard's rules
	$(RUN) python -m unittest discover -s tests -p test_guard.py -k ImportBoundaries -k LibMirrorsGuard

bump: ## before a push: the version bump the commits since the last v* tag call for, committed and tagged
	UV=$(UV) $(RUN) python tools/bump_version.py

mutation: ## bounded mutation trial; mutmut only knows ./, src/, source/, so it runs in a temp copy with lib/ as src/
	$(UV) sync --locked --group mutation
	work=$$(mktemp -d) && echo "mutation work dir: $$work" && \
	git ls-files -co --exclude-standard -z | tar --null -T - -cf - | tar -xf - -C "$$work" && \
	mv "$$work/lib" "$$work/src" && \
	sed -i 's|ROOT / "lib"|ROOT / "src"|' "$$work/tests/support.py" "$$work/tests/guard_support.py" "$$work/tests/test_guard.py" && \
	cd "$$work" && HYPOTHESIS_PROFILE=mutation "$(CURDIR)/$(BIN)/mutmut" run $(foreach m,$(MUTANTS),'$(m)') && \
	"$(CURDIR)/$(BIN)/mutmut" results
