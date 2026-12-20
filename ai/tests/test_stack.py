"""Tests of the OData client, the seeder, the MCP tools and the agent loop against the mock."""

from __future__ import annotations

import io
import json
import socket
import threading
import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from onec_ai.mock.filter import FilterError, compile_filter
from onec_ai.mock.server import Store, create_app
from onec_ai.odata import OData, ODataError, string_literal
from onec_ai.seed import Seeder

SEED = Path(__file__).resolve().parent.parent / "seed" / "accounting.json"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def odata_url() -> Iterator[str]:
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(Store()), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/odata/standard.odata"
    server.should_exit = True
    thread.join(5)


@pytest.fixture(scope="module")
def seeded(odata_url: str) -> str:
    spec = json.loads(SEED.read_text(encoding="utf-8"))
    with OData(odata_url) as od:
        results = Seeder(od, out=io.StringIO()).run(spec)
    failed = [r for r in results if r.status == "failed" or "NOT posted" in r.detail]
    assert not failed, failed
    return odata_url


# --- $filter -----------------------------------------------------------------------------


def test_filter_parser() -> None:
    row = {"Description": "ООО Ромашка", "Sum": 10, "Date": "2026-05-01T00:00:00", "Posted": True,
           "Ref_Key": "0a0a0a0a-0000-0000-0000-000000000001"}
    assert compile_filter("Description eq 'ООО Ромашка'")(row)
    assert compile_filter("substringof('ромаш', Description) and Sum gt 5")(row)
    assert compile_filter("Date ge datetime'2026-01-01T00:00:00' and Posted eq true")(row)
    assert compile_filter("Ref_Key eq guid'0A0A0A0A-0000-0000-0000-000000000001'")(row)
    assert not compile_filter("not (Sum ge 10) or Description eq 'x'")(row)
    assert compile_filter("Description eq 'It''s'")({"Description": "It's"})
    with pytest.raises(FilterError):
        compile_filter("Description eq")


def test_string_literal() -> None:
    assert string_literal("O'Neil") == "'O''Neil'"


# --- OData client ---------------------------------------------------------------------------


def test_metadata_and_errors(odata_url: str) -> None:
    with OData(odata_url) as od:
        assert "Catalog_Контрагенты" in od.entity_sets()
        described = od.metadata().describe("Document_РеализацияТоваровУслуг")
        assert "Контрагент_Key" in described["fields"]
        assert "Номенклатура_Key" in described["tabular_sections"]["Товары"]
        assert "Balance" in od.metadata().describe("AccountingRegister_Хозрасчетный")["virtual_tables"]
        with pytest.raises(ODataError) as exc:
            od.list("Catalog_НетТакого")
        assert exc.value.status == 404
        with pytest.raises(ODataError) as exc:
            od.create("Catalog_Контрагенты", {"НетПоля": 1})
        assert "НетПоля" in exc.value.message


# --- Seeding -------------------------------------------------------------------------------


def test_mock_page(odata_url: str) -> None:
    page = httpx.get(odata_url.removesuffix("/odata/standard.odata") + "/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "Оборотно-сальдовая ведомость" in page.text


def test_seed_is_idempotent(seeded: str) -> None:
    spec = json.loads(SEED.read_text(encoding="utf-8"))
    with OData(seeded) as od:
        before = od.count("Catalog_Контрагенты")
        results = Seeder(od, out=io.StringIO()).run(spec)
        assert {r.status for r in results} == {"existing"}
        assert od.count("Catalog_Контрагенты") == before == 5
        docs = od.list("Document_РеализацияТоваровУслуг", filter="Posted eq true")
        assert len(docs) == 3


def test_seed_drops_unpublished_fields(seeded: str) -> None:
    with OData(seeded) as od:
        seeder = Seeder(od, out=io.StringIO())
        kept, dropped = seeder.published(
            "Catalog_Контрагенты", {"Description": "x", "НеопубликованноеПоле": 1}
        )
        assert kept == {"Description": "x"}
        assert dropped == ["НеопубликованноеПоле"]


# --- MCP tools -----------------------------------------------------------------------------


@pytest.fixture()
def mcp_app(seeded: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ONEC_ODATA_URL", seeded)
    from onec_ai import mcp_server

    mcp_server._odata = None
    mcp_server._accounting = None
    return mcp_server.app


def _json(result) -> dict:
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


@pytest.mark.anyio
async def test_mcp_tools(mcp_app) -> None:
    from mcp import Client

    async with Client(mcp_app) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"onec_query", "accounting_balances", "accounting_settlements", "onec_create"} <= names

        found = _json(await client.call_tool("onec_search", {"entity": "Catalog_Контрагенты", "text": "ромаш"}))
        assert found["rows"][0]["ИНН"] == "7703000033"

        balances = _json(await client.call_tool("accounting_balances", {"accounts": "51"}))
        # 500 000 opening capital + 300 000 from Ромашка - 500 000 to ТехноСнаб
        assert balances["accounts"] == [
            {"account": "51", "name": "Расчетные счета", "debit": 300000.0, "credit": 0.0}
        ]

        debts = _json(await client.call_tool("accounting_settlements", {}))
        by_name = {(d["account"], d["counterparty"]): d["balance"] for d in debts["settlements"]}
        assert by_name[("62.01", "Ромашка ООО")] == 136800.0  # 436 800 shipped - 300 000 paid
        assert by_name[("60.01", "ТехноСнаб ООО")] == -280000.0  # 780 000 received - 500 000 paid

        trial = _json(await client.call_tool(
            "accounting_trial_balance", {"start": f"{date.today().year}-01-01", "accounts": "90"}))
        revenue = next(a for a in trial["accounts"] if a["account"] == "90.01.1")
        assert revenue["turnover_cr"] == 600900.0

        missing = await client.call_tool("onec_query", {"entity": "Catalog_НетТакого"})
        assert missing.is_error and "onec_list_entities" in missing.content[0].text


# --- Agent loop ----------------------------------------------------------------------------


def fake_ollama() -> Starlette:
    """Asks for one tool call, then answers with the figure the tool returned."""

    async def chat(request: Request) -> JSONResponse:
        body = await request.json()
        assert body["tools"] and body["tools"][0]["type"] == "function"
        tool_messages = [m for m in body["messages"] if m["role"] == "tool"]
        if not tool_messages:
            return JSONResponse({"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "accounting_balances", "arguments": {"accounts": "51"}}}]}})
        data = json.loads(tool_messages[-1]["content"])
        return JSONResponse({"message": {"role": "assistant",
                                         "content": f"Остаток на 51: {data['accounts'][0]['debit']:.2f}"}})

    return Starlette(routes=[Route("/api/chat", chat, methods=["POST"])])


@pytest.mark.anyio
async def test_agent_loop(mcp_app) -> None:
    from mcp import Client

    from onec_ai.agent import Agent

    transport = httpx.ASGITransport(app=fake_ollama())
    async with Client(mcp_app) as client, httpx.AsyncClient(transport=transport) as http:
        agent = Agent(client, http, "fake", "http://ollama", 4096, 5, verbose=False)
        await agent.start()
        assert all("title" not in t["function"]["parameters"] for t in agent.tools)
        answer = await agent.ask("Сколько денег на расчетном счете?")
    assert answer == "Остаток на 51: 300000.00"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
