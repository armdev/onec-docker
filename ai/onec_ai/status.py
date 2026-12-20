"""Checks the AI stack from inside the compose network: 1C OData, the MCP server, Ollama.

Run with:  python -m onec_ai.status
Exits with 1 if a part is not working.
"""

from __future__ import annotations

import asyncio
import sys

import httpx
from mcp import Client

from .config import settings
from .odata import OData, ODataError

OK, FAIL, WARN = "\033[32mok\033[0m", "\033[31mFAIL\033[0m", "\033[33mwarn\033[0m"


def line(state: str, name: str, detail: str) -> None:
    print(f"  [{state}] {name:<8} {detail}")


def check_odata() -> bool:
    s = settings()
    try:
        with OData(s.odata_url, s.user, s.password, timeout=15) as od:
            names = od.entity_sets()
            kinds: dict[str, int] = {}
            for n in names:
                kinds[n.split("_", 1)[0]] = kinds.get(n.split("_", 1)[0], 0) + 1
            if not names:
                line(WARN, "1C", f"{s.odata_url}: OData answers, but publishes no objects. "
                     "Include them in the standard OData interface (see README).")
                return False
            summary = ", ".join(f"{v} {k}" for k, v in sorted(kinds.items()))
            line(OK, "1C", f"{s.odata_url}: {len(names)} entity sets ({summary})")
            needed = ["ChartOfAccounts_Хозрасчетный", "AccountingRegister_Хозрасчетный",
                      "Catalog_Контрагенты", "Catalog_Номенклатура"]
            missing = [n for n in needed if n not in names]
            if missing:
                line(WARN, "", "not published, the accounting tools need them: " + ", ".join(missing))
            return True
    except ODataError as exc:
        hint = ""
        if exc.status == 401:
            hint = " Set ONEC_USER and ONEC_PASSWORD in .env."
        elif exc.status == 404:
            hint = " The OData interface is not published at this address."
        line(FAIL, "1C", f"{s.odata_url}: {exc.message}.{hint}")
        return False


async def check_mcp() -> bool:
    s = settings()
    try:
        async with Client(s.mcp_url) as client:
            tools = await client.list_tools()
        line(OK, "MCP", f"{s.mcp_url}: {len(tools.tools)} tools")
        return True
    except Exception as exc:  # noqa: BLE001
        line(FAIL, "MCP", f"{s.mcp_url}: {exc.__class__.__name__}: {exc}")
        return False


def check_ollama() -> bool:
    s = settings()
    try:
        response = httpx.get(f"{s.ollama_url}/api/tags", timeout=10)
        response.raise_for_status()
        models = [m["name"] for m in response.json().get("models", [])]
    except Exception as exc:  # noqa: BLE001
        line(FAIL, "Ollama", f"{s.ollama_url}: {exc.__class__.__name__}: {exc}")
        if "host.docker.internal" in s.ollama_url:
            line(WARN, "", "an Ollama on the host must listen on all addresses: "
                 "OLLAMA_HOST=0.0.0.0 (see README)")
        return False
    wanted = s.ollama_model if ":" in s.ollama_model else s.ollama_model + ":latest"
    if wanted in models:
        line(OK, "Ollama", f"{s.ollama_url}: model {s.ollama_model} is ready")
        return True
    line(WARN, "Ollama", f"{s.ollama_url}: no model {s.ollama_model}, run 'make model' "
         f"(has: {', '.join(models) or 'none'})")
    return False


def main() -> int:
    print("AI stack:")
    results = [check_odata(), asyncio.run(check_mcp()), check_ollama()]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
