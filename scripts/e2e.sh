#!/usr/bin/env bash
# make test-e2e: starts the stack on the mock of 1C:Accounting in a separate compose project,
# seeds it twice, checks the MCP tools over HTTP and removes it. With E2E_AGENT=yes it also
# asks the agent a question, which needs a running Ollama with OLLAMA_MODEL.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/common.sh
source scripts/common.sh

export COMPOSE_PROJECT_NAME=onec-e2e
export COMPOSE_PROFILES=mock,ai
export ACCOUNTING_PORT=${E2E_ACCOUNTING_PORT:-18314} MCP_PORT=${E2E_MCP_PORT:-18000}
export ONEC_BACKEND=mock OLLAMA_MODE=host BACKEND_SERVICE=accounting-mock WAIT_TIMEOUT=180
# The settings of compose.yaml interpolation that .env would give
export ONEC_VERSION=${ONEC_VERSION:-$(env_value ONEC_VERSION 0.0.0.0)}
COMPOSE_CMD="docker compose -f compose.yaml"

cleanup() {
    compose down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

step() { printf '\n%s== %s%s\n' "$C_BOLD" "$*" "$C_OFF"; }

step "Build"
compose build mcp

step "Start the mock and the MCP server"
compose up -d accounting-mock mcp
scripts/wait.sh

step "Unit tests in the image"
compose exec -T mcp python -m pytest -q

step "Seed"
compose run --rm --no-deps -T mcp python -m onec_ai.seed

step "Seed again: everything exists"
output=$(compose run --rm --no-deps -T mcp python -m onec_ai.seed)
echo "$output" | tail -n 1
grep -q "^Done: [0-9]* existing$" <<<"$output"

step "MCP tools over HTTP"
compose exec -T mcp python - <<'EOF'
import asyncio, json
from mcp import Client

async def main():
    async with Client("http://localhost:8000/mcp") as client:
        tools = [t.name for t in (await client.list_tools()).tools]
        print(f"{len(tools)} tools:", ", ".join(tools))
        async def call(name, args):
            result = await client.call_tool(name, args)
            assert not result.is_error, result.content
            return json.loads(result.content[0].text)
        status = await call("onec_status", {})
        print("status:", status["entity_sets"], "entity sets")
        money = await call("accounting_balances", {"accounts": "51"})
        print("account 51:", money["accounts"])
        assert money["accounts"][0]["debit"] == 300000.0
        debts = await call("accounting_settlements", {})
        for row in debts["settlements"]:
            print(f"  {row['account']:<6} {row['counterparty']:<28} {row['balance']:>12,.2f}")
        sales = await call("onec_query", {"entity": "Document_РеализацияТоваровУслуг",
                                          "select": "Number,Date,СуммаДокумента", "orderby": "Date"})
        assert sales["count"] == 3, sales
        print("sales:", [(r["Number"], r["СуммаДокумента"]) for r in sales["rows"]])

asyncio.run(main())
EOF

if [[ ${E2E_AGENT:-no} == yes ]]; then
    step "Agent"
    compose run --rm --no-deps -T -e MCP_URL=http://mcp:8000/mcp agent \
        python -m onec_ai.agent "Сколько денег на расчетном счете (счет 51)?"
fi

printf '\n%sEnd-to-end test passed.%s\n' "$C_OK" "$C_OFF"
