"""A mock of the standard OData interface of 1C:Бухгалтерия предприятия.

It answers the same URLs, in the same JSON, as a real infobase published by ibsrv:
$metadata, entity sets with $filter/$select/$orderby/$top/$skip, objects by guid'…' keys,
creating and changing objects, posting documents and the virtual tables Balance, Turnovers
and BalanceAndTurnovers of the accounting register Хозрасчетный. Posting makes simplified
entries of the general ledger, so balances and debts follow the documents.

It is a stand-in for trying the MCP server and the agent without a 1C license, not a model
of the accounting rules of the configuration.

Run with:  python -m onec_ai.mock.server   (listens on :8314, like ibsrv)
The page at / shows the data: catalogs, documents, postings and accounting reports.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import uuid
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from .filter import FilterError, compile_filter
from .schema import ENTITIES, INITIAL

BASE_PATH = "/odata/standard.odata"
EMPTY = "00000000-0000-0000-0000-000000000000"
NAMESPACE = "StandardODATA"
REGISTER = "AccountingRegister_Хозрасчетный"

VAT_RATES = {"НДС22": 22.0, "НДС20": 20.0, "НДС10": 10.0, "НДС0": 0.0, "БезНДС": 0.0}

# Accounts whose analytics (subconto) is a counterparty or an item
COUNTERPARTY_ACCOUNTS = ("60.", "62.", "76.")
ITEM_ACCOUNTS = ("41.", "10.")


class MockError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def _default(edm_type: str) -> Any:
    return {
        "Edm.String": "",
        "Edm.Guid": EMPTY,
        "Edm.Boolean": False,
        "Edm.Double": 0,
        "Edm.DateTime": "0001-01-01T00:00:00",
    }.get(edm_type, None)


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _iso(value: Any) -> str:
    text = str(value or "")
    if len(text) == 10:
        return text + "T00:00:00"
    return text[:19]


class Store:
    """Objects by entity set and key, and the entries of the accounting register."""

    def __init__(self, state_file: str | None = None):
        self.lock = threading.RLock()
        self.state_file = state_file
        self.objects: dict[str, dict[str, dict[str, Any]]] = {name: {} for name in ENTITIES}
        self.entries: list[dict[str, Any]] = []
        self.counters: dict[str, int] = defaultdict(int)
        if state_file and os.path.exists(state_file):
            self._load()
        else:
            self._initial()

    # --- State ---

    def _initial(self) -> None:
        for entity, rows in INITIAL.items():
            for row in rows:
                self.create(entity, row, save=False)
        # The opening balance: the capital on the bank account, entered on the last day of
        # the previous year, as 1C enters opening balances, so the year starts with it
        start = date(date.today().year - 1, 12, 31).isoformat() + "T00:00:00"
        self.entries.append(
            self._entry(start, "", "", "51", "80.09", 500000.0, content="Ввод начальных остатков")
        )

    def _load(self) -> None:
        with open(self.state_file, encoding="utf-8") as fh:  # type: ignore[arg-type]
            state = json.load(fh)
        for name in ENTITIES:
            self.objects[name] = state["objects"].get(name, {})
        self.entries = state["entries"]
        self.counters.update(state["counters"])

    def save(self) -> None:
        if not self.state_file:
            return
        tmp = self.state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(
                {"objects": self.objects, "entries": self.entries, "counters": self.counters},
                fh,
                ensure_ascii=False,
            )
        os.replace(tmp, self.state_file)

    # --- Objects ---

    def entity(self, name: str) -> dict[str, Any]:
        if name not in ENTITIES:
            raise MockError(404, f"Не найден ресурс {name}")
        return ENTITIES[name]

    def get(self, entity: str, key: str) -> dict[str, Any]:
        self.entity(entity)
        obj = self.objects[entity].get(key.lower())
        if obj is None:
            raise MockError(404, f"Объект {entity}(guid'{key}') не найден")
        return obj

    def _check_fields(self, entity: str, data: dict[str, Any]) -> None:
        spec = self.entity(entity)
        fields, tables = spec["fields"], spec.get("tables", {})
        for name, value in data.items():
            if name in tables:
                if not isinstance(value, list):
                    raise MockError(400, f"Табличная часть {name} должна быть массивом")
                for row in value:
                    for field in row:
                        if field not in tables[name]:
                            raise MockError(400, f"Неизвестное свойство {name}/{field}")
            elif name not in fields:
                raise MockError(400, f"Неизвестное свойство {name} у {entity}")

    def create(self, entity: str, data: dict[str, Any], save: bool = True) -> dict[str, Any]:
        with self.lock:
            spec = self.entity(entity)
            if entity.startswith("AccountingRegister_"):
                raise MockError(400, "Записи регистра бухгалтерии формируются проведением документов")
            self._check_fields(entity, data)
            obj = {name: _default(t) for name, t in spec["fields"].items()}
            for table in spec.get("tables", {}):
                obj[table] = []
            obj.update({k: v for k, v in data.items() if k not in spec.get("tables", {})})
            key = str(uuid.uuid4())
            obj["Ref_Key"] = key
            obj["DataVersion"] = "AAAAAQAAAAA="
            if entity.startswith(("Catalog_", "ChartOfAccounts_")) and not obj.get("Code"):
                self.counters[entity] += 1
                obj["Code"] = f"{self.counters[entity]:09d}"
            if entity.startswith("Document_"):
                if not obj.get("Number"):
                    self.counters[entity] += 1
                    obj["Number"] = f"ДБ00-{self.counters[entity]:06d}"
                obj["Date"] = _iso(obj.get("Date")) if data.get("Date") else _now()
                obj["Posted"] = False
            for table, row_spec in spec.get("tables", {}).items():
                obj[table] = self._rows(row_spec, data.get(table, []))
            self._recalc(entity, obj)
            self.objects[entity][key] = obj
            if save:
                self.save()
            return obj

    def update(self, entity: str, key: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            obj = self.get(entity, key)
            self._check_fields(entity, data)
            spec = self.entity(entity)
            for name, value in data.items():
                if name in ("Ref_Key", "Posted"):
                    continue
                if name in spec.get("tables", {}):
                    obj[name] = self._rows(spec["tables"][name], value)
                else:
                    obj[name] = _iso(value) if spec["fields"].get(name) == "Edm.DateTime" else value
            self._recalc(entity, obj)
            self.save()
            return obj

    @staticmethod
    def _rows(spec: dict[str, str], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result = []
        for number, row in enumerate(rows, 1):
            line = {name: _default(t) for name, t in spec.items()}
            line.update(row)
            line["LineNumber"] = str(number)
            result.append(line)
        return result

    @staticmethod
    def _recalc(entity: str, obj: dict[str, Any]) -> None:
        """Fills the amounts of goods rows and the total of the document, as the forms do."""
        rows = obj.get("Товары")
        if rows is None:
            return
        included = bool(obj.get("СуммаВключаетНДС"))
        total = 0.0
        for row in rows:
            if not row.get("Сумма"):
                row["Сумма"] = round(float(row.get("Количество") or 0) * float(row.get("Цена") or 0), 2)
            rate = VAT_RATES.get(str(row.get("СтавкаНДС") or ""), 0.0)
            if not row.get("СуммаНДС") and rate:
                amount = float(row["Сумма"])
                row["СуммаНДС"] = round(amount * rate / (100 + rate) if included else amount * rate / 100, 2)
            total += float(row["Сумма"]) + (0 if included else float(row.get("СуммаНДС") or 0))
        obj["СуммаДокумента"] = round(total, 2)

    # --- Posting ---

    def account(self, code: str) -> str:
        for key, obj in self.objects["ChartOfAccounts_Хозрасчетный"].items():
            if obj["Code"] == code:
                return key
        raise MockError(500, f"Нет счета {code} в плане счетов")

    def _code(self, key: str) -> str:
        obj = self.objects["ChartOfAccounts_Хозрасчетный"].get(key)
        return obj["Code"] if obj else ""

    def _entry(
        self,
        period: str,
        recorder: str,
        recorder_type: str,
        dr: str,
        cr: str,
        amount: float,
        dr_ext: str = "",
        cr_ext: str = "",
        quantity: float = 0.0,
        content: str = "",
    ) -> dict[str, Any]:
        dr_key = dr if len(dr) == 36 else self.account(dr)
        cr_key = cr if len(cr) == 36 else self.account(cr)
        return {
            "period": period,
            "recorder": recorder,
            "recorder_type": recorder_type,
            "dr": dr_key,
            "cr": cr_key,
            "dr_ext": dr_ext,
            "cr_ext": cr_ext,
            "amount": round(amount, 2),
            "quantity": quantity,
            "content": content,
        }

    def _require(self, obj: dict[str, Any], field: str, entity: str | None = None) -> None:
        value = obj.get(field)
        if not value or value == EMPTY:
            raise MockError(400, f"Поле \"{field.removesuffix('_Key')}\" не заполнено")
        if entity and value.lower() not in self.objects[entity]:
            raise MockError(400, f"Поле \"{field.removesuffix('_Key')}\" ссылается на несуществующий объект")

    def _average_cost(self, item: str, account: str) -> float:
        amount = quantity = 0.0
        for e in self.entries:
            if e["dr"] == account and e["dr_ext"] == item:
                amount += e["amount"]
                quantity += e["quantity"]
            if e["cr"] == account and e["cr_ext"] == item:
                amount -= e["amount"]
                quantity -= e["quantity"]
        return amount / quantity if quantity > 0 else 0.0

    def post(self, entity: str, key: str) -> None:
        with self.lock:
            obj = self.get(entity, key)
            if obj.get("DeletionMark"):
                raise MockError(400, "Нельзя провести документ, помеченный на удаление")
            self._require(obj, "Организация_Key", "Catalog_Организации")
            self._require(obj, "Контрагент_Key", "Catalog_Контрагенты")
            period = _iso(obj["Date"])
            new: list[dict[str, Any]] = []
            cp = obj["Контрагент_Key"]

            def add(dr: str, cr: str, amount: float, **kw: Any) -> None:
                if amount:
                    new.append(self._entry(period, key, entity, dr, cr, amount, **kw))

            included = bool(obj.get("СуммаВключаетНДС"))
            if entity == "Document_ПоступлениеТоваровУслуг":
                if not obj["Товары"]:
                    raise MockError(400, "Табличная часть \"Товары\" не заполнена")
                for row in obj["Товары"]:
                    self._require(row, "Номенклатура_Key", "Catalog_Номенклатура")
                    vat = float(row.get("СуммаНДС") or 0)
                    net = float(row["Сумма"]) - (vat if included else 0)
                    goods = row.get("СчетУчета_Key") if row.get("СчетУчета_Key", EMPTY) != EMPTY else "41.01"
                    add(goods, "60.01", net, dr_ext=row["Номенклатура_Key"], cr_ext=cp,
                        quantity=float(row.get("Количество") or 0), content="Поступление товаров")
                    add("19.03", "60.01", vat, cr_ext=cp, content="НДС по поступлению")
            elif entity == "Document_РеализацияТоваровУслуг":
                if not obj["Товары"]:
                    raise MockError(400, "Табличная часть \"Товары\" не заполнена")
                for row in obj["Товары"]:
                    self._require(row, "Номенклатура_Key", "Catalog_Номенклатура")
                    vat = float(row.get("СуммаНДС") or 0)
                    total = float(row["Сумма"]) + (0 if included else vat)
                    quantity = float(row.get("Количество") or 0)
                    goods = self.account("41.01")
                    cost = round(self._average_cost(row["Номенклатура_Key"], goods) * quantity, 2)
                    add("62.01", "90.01.1", total, dr_ext=cp, content="Реализация товаров")
                    add("90.03", "68.02", vat, content="НДС с реализации")
                    add("90.02.1", goods, cost, cr_ext=row["Номенклатура_Key"], quantity=quantity,
                        content="Себестоимость продаж")
            elif entity == "Document_ПоступлениеНаРасчетныйСчет":
                add("51", "62.01", float(obj.get("СуммаДокумента") or 0), cr_ext=cp,
                    content="Оплата от покупателя")
            elif entity == "Document_СписаниеСРасчетногоСчета":
                add("60.01", "51", float(obj.get("СуммаДокумента") or 0), dr_ext=cp,
                    content="Оплата поставщику")
            else:
                raise MockError(400, f"Документ {entity} не проводится")
            self.entries = [e for e in self.entries if e["recorder"] != key] + new
            obj["Posted"] = True
            self.save()

    def unpost(self, entity: str, key: str) -> None:
        with self.lock:
            obj = self.get(entity, key)
            self.entries = [e for e in self.entries if e["recorder"] != key]
            obj["Posted"] = False
            self.save()

    # --- Virtual tables ---

    def _ext_type(self, account_key: str) -> str:
        code = self._code(account_key)
        if code.startswith(COUNTERPARTY_ACCOUNTS):
            return f"{NAMESPACE}.Catalog_Контрагенты"
        if code.startswith(ITEM_ACCOUNTS):
            return f"{NAMESPACE}.Catalog_Номенклатура"
        return ""

    def _sides(self, entries: list[dict[str, Any]]):
        for e in entries:
            yield (e["dr"], e["dr_ext"]), e["amount"], 0.0
            yield (e["cr"], e["cr_ext"]), 0.0, e["amount"]

    def _row(self, account: str, ext: str) -> dict[str, Any]:
        ext_type = self._ext_type(account)
        return {
            "Account_Key": account,
            "ExtDimension1": ext if ext_type else EMPTY,
            "ExtDimension1_Type": ext_type,
        }

    def virtual_table(self, function: str, params: dict[str, str]) -> list[dict[str, Any]]:
        with self.lock:
            if function == "Balance":
                moment = params.get("Period") or "9999-12-31T23:59:59"
                net: dict[tuple[str, str], float] = defaultdict(float)
                for key, dr, cr in self._sides([e for e in self.entries if e["period"] < moment]):
                    net[key] += dr - cr
                rows = []
                for (account, ext), value in net.items():
                    if round(value, 2) == 0:
                        continue
                    row = self._row(account, ext)
                    row.update(
                        СуммаBalance=round(value, 2),
                        СуммаBalanceDr=round(max(value, 0), 2),
                        СуммаBalanceCr=round(max(-value, 0), 2),
                    )
                    rows.append(row)
                return rows
            if function in ("Turnovers", "BalanceAndTurnovers"):
                start = params.get("StartPeriod") or "0001-01-01T00:00:00"
                end = params.get("EndPeriod") or "9999-12-31T23:59:59"
                opening: dict[tuple[str, str], float] = defaultdict(float)
                turnover: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
                for e in self.entries:
                    if e["period"] < start:
                        for key, dr, cr in self._sides([e]):
                            opening[key] += dr - cr
                    elif e["period"] <= end:
                        for key, dr, cr in self._sides([e]):
                            turnover[key][0] += dr
                            turnover[key][1] += cr
                rows = []
                keys = set(turnover) | (set(opening) if function == "BalanceAndTurnovers" else set())
                for account, ext in keys:
                    dr, cr = turnover.get((account, ext), [0.0, 0.0])
                    row = self._row(account, ext)
                    row.update(СуммаTurnoverDr=round(dr, 2), СуммаTurnoverCr=round(cr, 2))
                    if function == "BalanceAndTurnovers":
                        before = opening.get((account, ext), 0.0)
                        after = before + dr - cr
                        if not any(round(v, 2) for v in (before, dr, cr, after)):
                            continue
                        row.update(
                            СуммаOpeningBalanceDr=round(max(before, 0), 2),
                            СуммаOpeningBalanceCr=round(max(-before, 0), 2),
                            СуммаClosingBalanceDr=round(max(after, 0), 2),
                            СуммаClosingBalanceCr=round(max(-after, 0), 2),
                        )
                    rows.append(row)
                return rows
            raise MockError(404, f"Виртуальная таблица {function} не поддерживается")

    def register_records(self) -> list[dict[str, Any]]:
        return [
            {
                "Recorder": e["recorder"],
                "Recorder_Type": f"{NAMESPACE}.{e['recorder_type']}" if e["recorder_type"] else "",
                "Period": e["period"],
                "LineNumber": str(n),
                "Active": True,
                "AccountDr_Key": e["dr"],
                "AccountCr_Key": e["cr"],
                "Организация_Key": EMPTY,
                "Сумма": e["amount"],
                "Содержание": e["content"],
            }
            for n, e in enumerate(self.entries, 1)
        ]


# --- $metadata ------------------------------------------------------------------------------


def metadata_xml() -> str:
    types, sets, functions = [], [], []
    for name, spec in ENTITIES.items():
        props = "".join(
            f'<Property Name="{escape(f)}" Type="{t}" Nullable="true"/>' for f, t in spec["fields"].items()
        )
        for table, row in spec.get("tables", {}).items():
            row_type = f"{name}_{table}_RowType"
            row_props = "".join(f'<Property Name="{escape(f)}" Type="{t}" Nullable="true"/>' for f, t in row.items())
            types.append(f'<ComplexType Name="{escape(row_type)}">{row_props}</ComplexType>')
            props += f'<Property Name="{escape(table)}" Type="Collection({NAMESPACE}.{escape(row_type)})" Nullable="false"/>'
        key = "Ref_Key" if "Ref_Key" in spec["fields"] else "LineNumber"
        types.append(
            f'<EntityType Name="{escape(name)}"><Key><PropertyRef Name="{key}"/></Key>{props}</EntityType>'
        )
        sets.append(f'<EntitySet Name="{escape(name)}" EntityType="{NAMESPACE}.{escape(name)}"/>')
        for function, params in spec.get("functions", {}).items():
            args = "".join(f'<Parameter Name="{p}" Type="{t}"/>' for p, t in params.items())
            functions.append(
                f'<FunctionImport Name="{function}" EntitySet="{escape(name)}" IsBindable="true">'
                f'<Parameter Name="bindingParameter" Type="{NAMESPACE}.{escape(name)}"/>{args}</FunctionImport>'
            )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<edmx:Edmx xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx" Version="1.0">'
        '<edmx:DataServices xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" '
        'm:DataServiceVersion="3.0">'
        f'<Schema xmlns="http://schemas.microsoft.com/ado/2009/11/edm" Namespace="{NAMESPACE}">'
        + "".join(types)
        + '<EntityContainer Name="EnterpriseV8" m:IsDefaultEntityContainer="true">'
        + "".join(sets)
        + "".join(functions)
        + "</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>"
    )


# --- HTTP -----------------------------------------------------------------------------------

_KEY = re.compile(r"^(?P<entity>[^/(]+)\(guid'(?P<key>[0-9a-fA-F-]{36})'\)(?:/(?P<action>\w+))?$")
_FUNC = re.compile(r"^(?P<entity>[^/(]+)/(?P<function>\w+)\((?P<args>.*)\)$")
_COUNT = re.compile(r"^(?P<entity>[^/(]+)/\$count$")


def _parse_args(text: str) -> dict[str, str]:
    """Period=datetime'2026-01-01T00:00:00',Condition='…' -> {"Period": "2026-01-01T00:00:00"}"""
    args: dict[str, str] = {}
    for match in re.finditer(r"(\w+)=(?:(?:datetime|guid)?'((?:[^']|'')*)')", text):
        args[match.group(1)] = match.group(2).replace("''", "'")
    return args


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"odata.error": {"code": "-1", "message": {"lang": "ru", "value": message}}}, status_code=status
    )


def _shape(rows: list[dict[str, Any]], query: Any) -> list[dict[str, Any]]:
    if query.get("$filter"):
        try:
            predicate = compile_filter(query["$filter"])
            rows = [r for r in rows if predicate(r)]
        except FilterError as exc:
            raise MockError(400, f"Ошибка в $filter: {exc}") from exc
    if query.get("$orderby"):
        for part in reversed([p.strip() for p in query["$orderby"].split(",") if p.strip()]):
            field, _, direction = part.partition(" ")
            rows = sorted(rows, key=lambda r: (r.get(field) is None, r.get(field)),
                          reverse=direction.strip().lower() == "desc")
    skip = int(query.get("$skip") or 0)
    top = query.get("$top")
    rows = rows[skip:] if top is None else rows[skip : skip + int(top)]
    if query.get("$select"):
        fields = [f.strip() for f in query["$select"].split(",") if f.strip()]
        rows = [{f: r.get(f) for f in fields if f in r} for r in rows]
    return rows


def create_app(store: Store | None = None) -> Starlette:
    store = store or Store(os.environ.get("MOCK_STATE_FILE") or None)
    user = os.environ.get("ONEC_MOCK_USER", "")
    password = os.environ.get("ONEC_MOCK_PASSWORD", "")

    async def handle(request: Request) -> Response:
        if user:
            expected = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
            if request.headers.get("authorization") != expected:
                return PlainTextResponse("Unauthorized", 401, {"WWW-Authenticate": 'Basic realm="1C"'})
        path = request.path_params.get("path", "").strip("/")
        query = request.query_params
        base = str(request.base_url).rstrip("/") + BASE_PATH
        try:
            if path == "$metadata":
                return Response(metadata_xml(), media_type="application/xml")
            if path == "":
                return JSONResponse(
                    {"odata.metadata": f"{base}/$metadata",
                     "value": [{"name": n, "url": n} for n in ENTITIES]}
                )
            if match := _COUNT.match(path):
                entity = match["entity"]
                store.entity(entity)
                rows = list(store.objects[entity].values())
                return PlainTextResponse(str(len(_shape(rows, {"$filter": query.get("$filter")}))))
            if match := _FUNC.match(path):
                entity = match["entity"]
                spec = store.entity(entity)
                if match["function"] not in spec.get("functions", {}):
                    raise MockError(404, f"Нет виртуальной таблицы {match['function']} у {entity}")
                rows = store.virtual_table(match["function"], _parse_args(match["args"]))
                return JSONResponse(
                    {"odata.metadata": f"{base}/$metadata#{entity}", "value": _shape(rows, query)}
                )
            if match := _KEY.match(path):
                entity, key, action = match["entity"], match["key"].lower(), match["action"]
                if action:
                    if request.method != "POST":
                        raise MockError(405, "Действие вызывается методом POST")
                    if not entity.startswith("Document_"):
                        raise MockError(400, f"{entity} не документ")
                    if action == "Post":
                        store.post(entity, key)
                    elif action == "Unpost":
                        store.unpost(entity, key)
                    else:
                        raise MockError(404, f"Неизвестное действие {action}")
                    return Response(status_code=200)
                if request.method == "GET":
                    obj = store.get(entity, key)
                    return JSONResponse({"odata.metadata": f"{base}/$metadata#{entity}/@Element", **obj})
                if request.method in ("PATCH", "MERGE", "PUT"):
                    obj = store.update(entity, key, await request.json())
                    return JSONResponse({"odata.metadata": f"{base}/$metadata#{entity}/@Element", **obj})
                if request.method == "DELETE":
                    store.get(entity, key)
                    del store.objects[entity][key]
                    store.save()
                    return Response(status_code=204)
                raise MockError(405, "Метод не поддерживается")
            entity = path
            store.entity(entity)
            if request.method == "GET":
                if entity == REGISTER:
                    rows = store.register_records()
                else:
                    rows = list(store.objects[entity].values())
                return JSONResponse(
                    {"odata.metadata": f"{base}/$metadata#{entity}", "value": _shape(rows, query)}
                )
            if request.method == "POST":
                obj = store.create(entity, await request.json())
                return JSONResponse(
                    {"odata.metadata": f"{base}/$metadata#{entity}/@Element", **obj}, status_code=201
                )
            raise MockError(405, "Метод не поддерживается")
        except MockError as exc:
            return _error(exc.status, exc.message)
        except (ValueError, json.JSONDecodeError) as exc:
            return _error(400, f"Ошибка разбора запроса: {exc}")

    page = (Path(__file__).with_name("ui.html")).read_text(encoding="utf-8")

    async def root(request: Request) -> Response:
        """A page to browse the data of the mock: catalogs, documents and reports."""
        return HTMLResponse(page)

    methods = ["GET", "POST", "PATCH", "PUT", "MERGE", "DELETE"]
    return Starlette(
        routes=[
            Route("/", root),
            Route(BASE_PATH, handle, methods=methods),
            Route(BASE_PATH + "/{path:path}", handle, methods=methods),
        ]
    )


def main() -> None:
    import uvicorn

    port = int(os.environ.get("MOCK_PORT", "8314"))
    uvicorn.run(create_app(), host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
