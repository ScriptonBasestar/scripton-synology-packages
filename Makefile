.DEFAULT_GOAL := help
SHELL := /bin/sh

UV ?= uv
SPKBUILD := $(UV) run --frozen spkbuild
SCRIPTS := $(wildcard packages/*/src/scripts/* packages/*/src/payload/bin/*)
CI_SCRIPTS := $(wildcard .github/scripts/*.sh)

PKG ?=
CHANNEL ?=
ARCH ?=
REFRESH ?=
ALLOW_DOWNGRADE ?=

.PHONY: help sync list candidates validate lint format lock build clean

help: ## Show targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  %-8s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

sync: ## Install the tool environment (uv)
	$(UV) sync --frozen

list: ## List packages, channels and ports
	$(SPKBUILD) list

.PHONY: product-table update-products
update-products: ## Refresh the generated README product table
	$(UV) run --frozen python .github/scripts/check-catalog.py --update-products

product-table: ## Print Markdown links and default ports for all buildable channels
	@$(UV) run --frozen --quiet python .github/scripts/check-catalog.py --table

candidates: ## List planned products (PKG=name, REFRESH=1 for upstream metadata)
	$(SPKBUILD) candidates $(if $(filter 1,$(REFRESH)),--refresh) -- $(if $(PKG),"$$PKG")

validate: ## Validate manifests, templates and lock files (offline)
	$(UV) run --frozen python .github/scripts/check-catalog.py
	$(SPKBUILD) candidates --json >/dev/null
	$(SPKBUILD) validate

lint: ## ruff + shellcheck + CI script exec bits
	$(UV) run --frozen ruff check src
	$(UV) run --frozen ruff check --target-version py312 .github/scripts/*.py
	$(UV) run --frozen ruff format --check src
	$(UV) run --frozen python -c 'import ast, pathlib, sys; [ast.parse(pathlib.Path(p).read_text(), filename=p, feature_version=(3, 8)) for p in sys.argv[1:]]' $(wildcard packages/*/src/payload/app/manager.cgi packages/*/src/payload/lib/*.py)
	shellcheck -s sh -x $(SCRIPTS) $(wildcard packages/*/src/wizard/*.sh)
	shellcheck -s bash $(CI_SCRIPTS)
	@# Workflows run CI scripts directly, so a 100644 mode fails there with exit 126.
	@bad=$$(git ls-files -s -- $(CI_SCRIPTS) | awk '$$1 != "100755" {print $$4}') || exit 1; \
	if [ -n "$$bad" ]; then \
		echo "error: CI scripts must be executable in Git; run git update-index --chmod=+x on:" >&2; \
		echo "$$bad" >&2; \
		exit 1; \
	fi

format: ## Apply ruff formatting
	$(UV) run --frozen ruff check --fix src
	$(UV) run --frozen ruff format src

lock: ## Verify upstream signatures and pin hashes: make lock [PKG=name] [REFRESH=1] [ALLOW_DOWNGRADE=1]
	$(SPKBUILD) lock $(PKG) $(if $(REFRESH),--refresh) $(if $(ALLOW_DOWNGRADE),--allow-downgrade)

build: ## Build SPKs: make build PKG=name [CHANNEL=c] [ARCH=a]
	@if [ -z "$(PKG)" ]; then \
		echo "error: PKG is required" >&2; \
		echo "usage: make build PKG=<package> [CHANNEL=<channel>] [ARCH=<arch>]" >&2; \
		echo "  CHANNEL and ARCH default to all; output goes to dist/" >&2; \
		echo "" >&2; \
		$(UV) run --frozen --quiet spkbuild list >&2 || exit 1; \
		echo "" >&2; \
		echo "example: make build PKG=forgejo CHANNEL=lts ARCH=x86_64" >&2; \
		exit 1; \
	fi
	$(SPKBUILD) build $(PKG) $(if $(CHANNEL),--channel $(CHANNEL)) $(if $(ARCH),--arch $(ARCH))

clean: ## Remove build outputs (keeps the download cache in build/cache)
	rm -rf build/work dist

.PHONY: public-check public-history
public-check: ## Inspect staged files for publication risks
	$(UV) run --frozen python .github/scripts/check-public.py

public-history: ## Inspect all locally reachable refs in a full clone
	$(UV) run --frozen python .github/scripts/check-public.py --history

.PHONY: pg-integration
pg-integration: ## Build and exercise a fresh PostgreSQL SPK on a Linux x86_64 runner
	$(UV) run --frozen ruff check --target-version py312 .github/scripts/pg-runtime-ci.py
	UV="$(UV)" bash .github/scripts/pg-runtime-ci.sh

.PHONY: stack-integration package-check
stack-integration: ## Exercise PostgreSQL, Forgejo and Valkey in isolated Linux containers
	UV="$(UV)" bash .github/scripts/pg-runtime-ci.sh --stack

package-check: ## Inspect application SPKs for both architectures
	$(UV) run --frozen python .github/scripts/package-ci.py dist
