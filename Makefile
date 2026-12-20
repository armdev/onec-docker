# 1C:Enterprise in Docker with an AI agent: 1C:Accounting on the standalone server, an MCP
# server over its OData interface, a local Ollama model and test data.
#
#   make env      create or update .env and check the setup
#   make up       build what is missing, start the stack and wait until it is ready
#   make info     what runs, where to connect and whether every part works
#   make seed     add test data to the infobase
#   make agent    chat with the accountant agent
#
# `make help` lists all the targets. Settings live in .env, see .env.example; a setting can
# also be given for one command, e.g. `make up ONEC_BACKEND=mock`.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help
MAKEFLAGS += --no-print-directory

ENV_FILE := .env
-include $(ENV_FILE)

# 1c: the real platform with the infobase from base/; mock: the mock of 1C:Accounting
ONEC_BACKEND ?= 1c
# docker: Ollama in a container; host: the Ollama installed on this machine
OLLAMA_MODE ?= docker
OLLAMA_MODEL ?= qwen2.5:7b
# none or nvidia
OLLAMA_GPU ?= none
ACCOUNTING_PORT ?= 8314
MCP_PORT ?= 8000
OLLAMA_PORT ?= 11434
WAIT_TIMEOUT ?= 900

ifeq ($(OLLAMA_MODE),host)
OLLAMA_URL ?= http://host.docker.internal:11434
else
OLLAMA_URL ?= http://ollama:11434
endif

ifeq ($(ONEC_BACKEND),mock)
BACKEND_SERVICE := accounting-mock
BACKEND_PROFILE := mock
else
BACKEND_SERVICE := accounting
BACKEND_PROFILE := accounting
endif

comma := ,
PROFILES := $(BACKEND_PROFILE),ai$(if $(filter docker,$(OLLAMA_MODE)),$(comma)ollama,)

COMPOSE_FILES := -f compose.yaml$(if $(filter nvidia,$(OLLAMA_GPU)), -f compose.gpu.yaml,)
COMPOSE := docker compose $(COMPOSE_FILES)

# The compose commands and the scripts see the computed settings
export COMPOSE_PROFILES := $(PROFILES)
export ONEC_BACKEND OLLAMA_MODE OLLAMA_MODEL OLLAMA_URL OLLAMA_GPU ACCOUNTING_PORT MCP_PORT \
	OLLAMA_PORT BACKEND_SERVICE WAIT_TIMEOUT
export COMPOSE_CMD := $(COMPOSE)

# Settings `make env` writes into .env when given on the command line
ENV_SETTINGS := ONEC_VERSION ONEC_ARCHIVE ONEC_BACKEND ACCOUNTING_INFOBASE ACCOUNTING_PORT \
	ONEC_USER ONEC_PASSWORD ONEC_ODATA_URL ONEC_MCP_ALLOW_WRITE MCP_PORT OLLAMA_MODE OLLAMA_URL \
	OLLAMA_MODEL OLLAMA_GPU OLLAMA_PORT OLLAMA_NUM_CTX TZ
ENV_ARGS := $(foreach v,$(ENV_SETTINGS),$(if $(filter command line,$(origin $(v))),'$(v)=$($(v))'))

.PHONY: help
help: ## Show this help
	@echo "Usage: make <target> [SETTING=value ...]"
	@echo
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Current: backend=$(ONEC_BACKEND), ollama=$(OLLAMA_MODE) ($(OLLAMA_MODEL)), profiles=$(PROFILES)"

# --- Setup ---------------------------------------------------------------------------------

.PHONY: env
env: ## Create .env from .env.example or update it (make env ONEC_BACKEND=mock), then check the setup
	@scripts/env.sh $(ENV_ARGS)

.PHONY: check
check: ## Check the setup without changing .env
	@scripts/env.sh --check

.PHONY: build
build: check ## Build the images of the stack
ifeq ($(ONEC_BACKEND),1c)
	$(COMPOSE) build accounting
endif
	$(COMPOSE) build mcp

# --- Running -------------------------------------------------------------------------------

.PHONY: up
up: check ## Start the stack: 1C (or the mock), the MCP server and Ollama, and wait until ready
	@scripts/build-missing.sh
	$(COMPOSE) up -d --remove-orphans
	@scripts/wait.sh
	@if [[ "$(OLLAMA_MODE)" == docker ]]; then $(MAKE) model || echo "Could not pull $(OLLAMA_MODEL), retry with: make model"; fi
	@$(MAKE) info

.PHONY: down
down: ## Stop and remove the containers; the data volumes stay
	COMPOSE_PROFILES='*' $(COMPOSE) down --remove-orphans

.PHONY: restart
restart: down up ## Restart the stack

.PHONY: ps
ps: ## List the containers of the stack
	COMPOSE_PROFILES='*' $(COMPOSE) ps

.PHONY: logs
logs: ## Follow the logs; one service with S=, e.g. make logs S=accounting
	$(COMPOSE) logs -f --tail=200 $(S)

.PHONY: info
info: ## Show the settings, the containers, the URLs and check every part
	@scripts/info.sh

.PHONY: shell
shell: ## Open a shell in the 1C container (or the mock)
	$(COMPOSE) exec $(BACKEND_SERVICE) bash 2>/dev/null || $(COMPOSE) exec $(BACKEND_SERVICE) sh

# --- AI ------------------------------------------------------------------------------------

.PHONY: model
model: ## Pull the Ollama model OLLAMA_MODEL
ifeq ($(OLLAMA_MODE),docker)
	@if $(COMPOSE) exec -T ollama ollama list | awk 'NR > 1 {print $$1}' | grep -qx '$(OLLAMA_MODEL)'; then \
		echo "Model $(OLLAMA_MODEL) is already pulled"; \
	else \
		echo "Pulling $(OLLAMA_MODEL), the first time it takes a while..."; \
		$(COMPOSE) exec -T ollama ollama pull $(OLLAMA_MODEL); \
	fi
else
	@if command -v ollama >/dev/null; then ollama pull $(OLLAMA_MODEL); \
	else echo "Pull the model with the Ollama on $(OLLAMA_URL): ollama pull $(OLLAMA_MODEL)"; fi
endif

SEED ?= ai/seed/accounting.json
.PHONY: seed
seed: ## Add test data: counterparties, goods, purchases, sales, payments (SEED=file, ARGS=--dry-run)
	@test -f '$(SEED)' || { echo "No seed file $(SEED)"; exit 1; }
	$(COMPOSE) run --rm --no-deps -T -v "$(CURDIR)/$(dir $(SEED)):/app/seed:ro" mcp \
		python -m onec_ai.seed /app/seed/$(notdir $(SEED)) $(ARGS)

.PHONY: agent
agent: ## Chat with the accountant agent on the local Ollama model
	$(COMPOSE) run --rm --no-deps agent

Q ?= Какие остатки денежных средств на счетах 50 и 51?
.PHONY: ask
ask: ## Ask the agent one question: make ask Q="Кто нам должен?"
	@$(COMPOSE) run --rm --no-deps -T agent python -m onec_ai.agent "$(Q)"

.PHONY: mcp-config
mcp-config: ## Show how to connect Claude Code, Claude Desktop or Cursor to the MCP server
	@scripts/mcp-config.sh

# --- Tests ---------------------------------------------------------------------------------

.PHONY: test
test: ## Run the unit tests of the AI part in its image
	$(COMPOSE) build mcp
	$(COMPOSE) run --rm --no-deps -T mcp python -m pytest -q

.PHONY: test-e2e
test-e2e: ## Start the stack on the mock, seed it and check the MCP tools end to end
	@scripts/e2e.sh

# --- Cleaning ------------------------------------------------------------------------------

.PHONY: reset
reset: ## Delete the infobase, the mock data and the models: make reset CONFIRM=yes
	@if [[ "$(CONFIRM)" != yes ]]; then \
		echo "This deletes the volumes accounting-data, mock-data and ollama."; \
		echo "Run: make reset CONFIRM=yes"; exit 1; fi
	COMPOSE_PROFILES='*' $(COMPOSE) down --remove-orphans
	-docker volume rm onec_accounting-data onec_mock-data onec_ollama
