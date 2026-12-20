"""MCP server that gives an AI agent access to a 1C:Enterprise infobase over OData.

Run with:  python -m onec_ai.mcp_server [--transport streamable-http|stdio]
The streamable HTTP endpoint is http://<host>:8000/mcp.
"""

from __future__ import annotations

import argparse
import functools
import logging
from collections.abc import Callable
from typing import Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .accounting import Accounting
from .config import settings
from .odata import OData, ODataError, string_literal
from .prompts import ACCOUNTANT_PROMPT, INSTRUCTIONS

log = logging.getLogger("onec_ai.mcp")

app = MCPServer(name="onec", instructions=INSTRUCTIONS, version="0.1.0")

_odata: OData | None = None
_accounting: Accounting | None = None


def odata() -> OData:
    global _odata
    if _odata is None:
        s = settings()
        _odata = OData(s.odata_url, s.user, s.password, s.timeout)
    return _odata


def accounting() -> Accounting:
    global _accounting
    if _accounting is None:
        _accounting = Accounting(odata())
    return _accounting


F = TypeVar("F", bound=Callable[..., Any])


def onec_errors(func: F) -> F:
    """Turns 1C errors into tool errors the model can read and act on."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except ODataError as exc:
            hint = ""
            if exc.status == 404:
                hint = (
                    " The entity set or object does not exist, or the object is not included in"
                    " the standard OData interface of the infobase. Check the name with"
                    " onec_list_entities."
                )
            elif exc.status == 401:
                hint = " Set ONEC_USER and ONEC_PASSWORD of an infobase user."
            elif exc.status == 0:
                hint = " Is the 1C server running? Check 'make info'."
            raise ToolError(f"1C error: {exc.message}.{hint}") from exc
        except (KeyError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper  # type: ignore[return-value]


def _limit(top: int | None) -> int:
    max_rows = settings().max_rows
    if not top or top <= 0:
        return min(20, max_rows)
    return min(top, max_rows)


def _require_write() -> None:
    if not settings().allow_write:
        raise ToolError("Writing is turned off: ONEC_MCP_ALLOW_WRITE=false.")


def _prefixes(accounts: str) -> list[str] | None:
    items = [a.strip() for a in accounts.replace(";", ",").split(",") if a.strip()]
    return items or None


# --- Generic tools -------------------------------------------------------------------------


@app.tool()
@onec_errors
def onec_list_entities(search: str = "", kind: str = "") -> dict[str, Any]:
    """List the entity sets published over OData.

    Args:
        search: part of the name to look for, case-insensitive, e.g. "контраг".
        kind: only this kind, e.g. Catalog, Document, AccountingRegister, InformationRegister.
    """
    names = odata().entity_sets()
    if kind:
        names = [n for n in names if n.lower().startswith(kind.lower() + "_")]
    if search:
        names = [n for n in names if search.lower() in n.lower()]
    # Row types of tabular sections are noise for a model
    names = [n for n in names if not n.endswith("_RowType")]
    return {"count": len(names), "entities": names[:300]}


@app.tool()
@onec_errors
def onec_describe_entity(entity: str) -> dict[str, Any]:
    """Fields with their types, tabular sections and virtual tables of an entity set.

    Args:
        entity: the entity set, e.g. Catalog_Контрагенты.
    """
    try:
        return odata().metadata().describe(entity)
    except KeyError:
        similar = [n for n in odata().entity_sets() if entity.lower() in n.lower()][:10]
        raise ToolError(f"No entity set {entity}. Similar: {', '.join(similar) or 'none'}") from None


@app.tool()
@onec_errors
def onec_query(
    entity: str,
    filter: str = "",
    select: str = "",
    orderby: str = "",
    top: int = 20,
    skip: int = 0,
    expand: str = "",
) -> dict[str, Any]:
    """Read objects or records of an entity set with OData query options.

    Args:
        entity: the entity set, e.g. Document_РеализацияТоваровУслуг.
        filter: OData $filter, e.g. "Posted eq true and Date ge datetime'2026-01-01T00:00:00'".
        select: comma-separated fields to return, e.g. "Ref_Key,Number,Date,СуммаДокумента".
        orderby: e.g. "Date desc".
        top: the most rows to return.
        skip: rows to skip, for paging.
        expand: navigation properties to include, e.g. "Контрагент".
    """
    limit = _limit(top)
    rows = odata().list(
        entity,
        filter=filter or None,
        select=select or None,
        orderby=orderby or None,
        top=limit,
        skip=skip or None,
        expand=expand or None,
    )
    return {"count": len(rows), "maybe_more": len(rows) == limit, "rows": rows}


@app.tool()
@onec_errors
def onec_get(entity: str, key: str, expand: str = "") -> dict[str, Any]:
    """Read one object by its Ref_Key.

    Args:
        entity: the entity set, e.g. Catalog_Номенклатура.
        key: the Ref_Key GUID.
        expand: navigation properties to include.
    """
    return odata().get(entity, key, expand=expand or None)


@app.tool()
@onec_errors
def onec_search(entity: str, text: str, field: str = "Description", top: int = 10) -> dict[str, Any]:
    """Find catalog items or other objects whose field contains the text.

    Args:
        entity: the entity set, e.g. Catalog_Контрагенты.
        text: the text to look for, e.g. "Ромашка".
        field: the field to search in; Description by default.
        top: the most rows to return.
    """
    rows = odata().list(
        entity,
        filter=f"substringof({string_literal(text)}, {field}) and DeletionMark eq false",
        top=_limit(top),
    )
    return {"count": len(rows), "rows": rows}


@app.tool()
@onec_errors
def onec_count(entity: str, filter: str = "") -> dict[str, Any]:
    """Count the objects of an entity set, optionally with an OData $filter."""
    return {"entity": entity, "count": odata().count(entity, filter or None)}


@app.tool()
@onec_errors
def onec_virtual_table(
    entity: str,
    function: str,
    params: dict[str, str] | None = None,
    filter: str = "",
    top: int = 50,
) -> dict[str, Any]:
    """Read a virtual table of a register: Balance, Turnovers, BalanceAndTurnovers,
    SliceLast or SliceFirst.

    Args:
        entity: the register, e.g. AccumulationRegister_ТоварыНаСкладах.
        function: the virtual table, e.g. Balance.
        params: OData literals by name, e.g. {"Period": "datetime'2026-12-31T23:59:59'"}
            or {"StartPeriod": "...", "EndPeriod": "...", "Condition": "'Склад_Key eq guid''…'''"}.
        filter: OData $filter applied to the result.
        top: the most rows to return.
    """
    rows = odata().virtual_table(entity, function, params or {}, filter or None, top=_limit(top))
    return {"count": len(rows), "rows": rows}


@app.tool()
@onec_errors
def onec_create(entity: str, data: dict[str, Any], post: bool = False) -> dict[str, Any]:
    """Create a catalog item, a document or another object.

    Args:
        entity: the entity set, e.g. Catalog_Контрагенты.
        data: field values; references as <Name>_Key with the GUID, tabular sections as
            arrays of rows, e.g. {"Description": "ООО Ромашка", "ИНН": "7701234567"}.
        post: post the created document.
    """
    _require_write()
    created = odata().create(entity, data)
    if post and entity.startswith("Document_"):
        odata().post_document(entity, created["Ref_Key"])
        created["Posted"] = True
    return created


@app.tool()
@onec_errors
def onec_update(entity: str, key: str, data: dict[str, Any]) -> dict[str, Any]:
    """Change fields of an object.

    Args:
        entity: the entity set.
        key: the Ref_Key GUID of the object.
        data: the fields to change.
    """
    _require_write()
    return odata().update(entity, key, data)


@app.tool()
@onec_errors
def onec_post_document(entity: str, key: str, unpost: bool = False) -> dict[str, Any]:
    """Post a document, so it makes its entries in the registers, or unpost it.

    Args:
        entity: the document entity set, e.g. Document_РеализацияТоваровУслуг.
        key: the Ref_Key GUID of the document.
        unpost: unpost instead of posting.
    """
    _require_write()
    if unpost:
        odata().unpost_document(entity, key)
    else:
        odata().post_document(entity, key)
    return {"entity": entity, "key": key, "posted": not unpost}


# --- Accounting tools ----------------------------------------------------------------------


@app.tool()
@onec_errors
def accounting_chart_of_accounts(prefix: str = "") -> dict[str, Any]:
    """The chart of accounts: codes and names.

    Args:
        prefix: only the accounts whose code starts with it, e.g. "60".
    """
    rows = accounting().chart_of_accounts(prefix or None)
    return {"count": len(rows), "accounts": rows}


@app.tool()
@onec_errors
def accounting_balances(date: str = "", accounts: str = "") -> dict[str, Any]:
    """Balances of the accounts at the end of a day: debit or credit by account code.

    Args:
        date: ISO date, e.g. 2026-12-31; today by default.
        accounts: comma-separated account code prefixes, e.g. "51,50" for money,
            "41" for goods; all accounts by default.
    """
    return accounting().balances(date or None, _prefixes(accounts))


@app.tool()
@onec_errors
def accounting_trial_balance(start: str = "", end: str = "", accounts: str = "") -> dict[str, Any]:
    """The trial balance («оборотно-сальдовая ведомость»): opening balance, debit and credit
    turnovers and closing balance by account for a period.

    Args:
        start: ISO date of the start; the start of the year by default.
        end: ISO date of the end; today by default.
        accounts: comma-separated account code prefixes, e.g. "90,91"; all by default.
    """
    return accounting().trial_balance(start or None, end or None, _prefixes(accounts))


@app.tool()
@onec_errors
def accounting_settlements(date: str = "", accounts: str = "") -> dict[str, Any]:
    """Debts with counterparties at the end of a day («взаиморасчеты»): positive balance -
    the counterparty owes us, negative - we owe the counterparty.

    Args:
        date: ISO date; today by default.
        accounts: comma-separated account prefixes; "60,62,76" by default.
    """
    return accounting().settlements(date or None, _prefixes(accounts))


@app.tool()
@onec_errors
def onec_status() -> dict[str, Any]:
    """Check the connection to the 1C infobase and what it publishes over OData."""
    s = settings()
    names = odata().entity_sets()
    kinds: dict[str, int] = {}
    for name in names:
        kind = name.split("_", 1)[0]
        kinds[kind] = kinds.get(kind, 0) + 1
    return {
        "odata_url": s.odata_url,
        "user": s.user or "(none)",
        "write_allowed": s.allow_write,
        "entity_sets": len(names),
        "by_kind": kinds,
    }


@app.prompt()
def accountant() -> str:
    """System prompt of an accountant assistant for 1C:Accounting."""
    return ACCOUNTANT_PROMPT


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--transport", choices=["streamable-http", "stdio"], default="streamable-http"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    # A line per OData request would drown the log
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.transport == "stdio":
        app.run("stdio")
    else:
        s = settings()
        log.info("1C OData: %s", s.odata_url)
        app.run("streamable-http", host=s.mcp_host, port=s.mcp_port)


if __name__ == "__main__":
    main()
