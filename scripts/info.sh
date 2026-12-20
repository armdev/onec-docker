#!/usr/bin/env bash
# make info: the settings, the containers, where to connect, and a check of every part from
# inside the compose network.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/common.sh
source scripts/common.sh

backend=${ONEC_BACKEND:-$(env_value ONEC_BACKEND 1c)}
ollama_mode=${OLLAMA_MODE:-$(env_value OLLAMA_MODE docker)}
model=${OLLAMA_MODEL:-$(env_value OLLAMA_MODEL qwen2.5:7b)}
accounting_port=$(env_value ACCOUNTING_PORT 8314)
mcp_port=$(env_value MCP_PORT 8000)
ollama_port=$(env_value OLLAMA_PORT 11434)

title "Settings (.env)"
if [[ ! -f $ENV_FILE ]]; then
    warn "no $ENV_FILE: run 'make env'"
fi
if [[ $backend == mock ]]; then
    printf '  %-14s %s\n' "1C backend" "mock of 1C:Accounting (no platform)"
else
    infobase=$(env_value ACCOUNTING_INFOBASE)
    printf '  %-14s %s\n' "1C backend" "1C:Enterprise $(env_value ONEC_VERSION '?') on ibsrv"
    printf '  %-14s %s\n' "Infobase" "${infobase:+base/$infobase -> }volume accounting-data"
fi
printf '  %-14s %s\n' "OData user" "$(env_value ONEC_USER '(none)')"
printf '  %-14s %s\n' "Ollama" "$ollama_mode, model $model, GPU $(env_value OLLAMA_GPU none)"
printf '  %-14s %s\n' "Writes by AI" "$(env_value ONEC_MCP_ALLOW_WRITE true)"

title "Containers"
COMPOSE_PROFILES='*' compose ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}\t{{.Ports}}' \
    2>/dev/null | sed 's/^/  /' || true

title "Endpoints on this machine"
if [[ $backend == mock ]]; then
    printf '  %-16s %s\n' "1C (mock) page" "http://localhost:$accounting_port   (catalogs, documents, reports)"
    printf '  %-16s %s\n' "1C (mock) OData" "http://localhost:$accounting_port/odata/standard.odata"
else
    printf '  %-16s %s\n' "1C web client" "http://localhost:$accounting_port"
    printf '  %-16s %s\n' "1C OData" "http://localhost:$accounting_port/odata/standard.odata"
fi
printf '  %-16s %s\n' "MCP server" "http://localhost:$mcp_port/mcp   (make mcp-config)"
if [[ $ollama_mode == docker ]]; then
    printf '  %-16s %s\n' "Ollama" "http://localhost:$ollama_port"
else
    printf '  %-16s %s\n' "Ollama" "$(env_value OLLAMA_URL http://host.docker.internal:11434) (host)"
fi

title "Health"
if [[ -n $(service_container mcp) ]]; then
    compose exec -T mcp python -m onec_ai.status || true
else
    warn "the stack is not running: make up"
fi

title "Next steps"
echo "  make seed      add test counterparties, goods and documents"
echo "  make agent     chat with the accountant agent"
echo "  make ask Q=\"Какая выручка за этот год?\""
