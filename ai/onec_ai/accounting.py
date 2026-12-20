"""Helpers for 1C:Бухгалтерия предприятия (1C:Accounting) on top of the OData client.

The general ledger of the configuration is the accounting register Хозрасчетный with the
chart of accounts Хозрасчетный and the resource Сумма. Its virtual tables give the balances
(Balance) and the trial balance (BalanceAndTurnovers, «оборотно-сальдовая ведомость»).
The names can be changed with environment variables for other configurations.
"""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from .odata import OData, datetime_literal, is_guid, parse_datetime

REGISTER = os.environ.get("ONEC_ACCOUNTING_REGISTER", "AccountingRegister_Хозрасчетный")
CHART = os.environ.get("ONEC_CHART_OF_ACCOUNTS", "ChartOfAccounts_Хозрасчетный")
RESOURCE = os.environ.get("ONEC_ACCOUNTING_RESOURCE", "Сумма")
COUNTERPARTIES = os.environ.get("ONEC_COUNTERPARTIES", "Catalog_Контрагенты")


def _day(value: str | None, default: date) -> date:
    return parse_datetime(value).date() if value else default


class Accounting:
    def __init__(self, odata: OData):
        self.odata = odata
        self._accounts: dict[str, dict[str, str]] | None = None
        self._names: dict[str, str] = {}

    # --- Chart of accounts ---

    def accounts(self) -> dict[str, dict[str, str]]:
        """Ref_Key -> {"code", "name"} of every account."""
        if self._accounts is None:
            rows = self.odata.list(CHART, select="Ref_Key,Code,Description")
            self._accounts = {
                r["Ref_Key"]: {"code": r.get("Code", ""), "name": r.get("Description", "")}
                for r in rows
            }
        return self._accounts

    def account_key(self, code: str) -> str | None:
        for key, account in self.accounts().items():
            if account["code"] == code:
                return key
        return None

    def chart_of_accounts(self, prefix: str | None = None) -> list[dict[str, str]]:
        rows = [
            {"code": a["code"], "name": a["name"]}
            for a in self.accounts().values()
            if not prefix or a["code"].startswith(prefix)
        ]
        return sorted(rows, key=lambda r: _code_order(r["code"]))

    def _account(self, key: str) -> dict[str, str]:
        return self.accounts().get(key, {"code": "?", "name": key})

    def _matches(self, key: str, prefixes: list[str] | None) -> bool:
        if not prefixes:
            return True
        code = self._account(key)["code"]
        return any(code.startswith(p) for p in prefixes)

    # --- Balances ---

    def balances(
        self, on_date: str | None = None, account_prefixes: list[str] | None = None
    ) -> dict[str, Any]:
        """Balances of the accounts at the end of the day, by account."""
        day = _day(on_date, date.today())
        # A balance is taken at a moment and leaves out what happened at it, so the end of
        # the day is the start of the next one
        moment = datetime.combine(day + timedelta(days=1), datetime.min.time())
        rows = self.odata.virtual_table(REGISTER, "Balance", {"Period": datetime_literal(moment)})
        totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for row in rows:
            key = row.get("Account_Key", "")
            if not self._matches(key, account_prefixes):
                continue
            debit = _num(row, f"{RESOURCE}BalanceDr")
            credit = _num(row, f"{RESOURCE}BalanceCr")
            if debit is None and credit is None:
                balance = _num(row, f"{RESOURCE}Balance") or 0.0
                debit, credit = max(balance, 0.0), max(-balance, 0.0)
            totals[key]["debit"] += debit or 0.0
            totals[key]["credit"] += credit or 0.0
        result = []
        for key, t in totals.items():
            account = self._account(key)
            net = round(t["debit"] - t["credit"], 2)
            if net == 0 and not t["debit"]:
                continue
            result.append(
                {
                    "account": account["code"],
                    "name": account["name"],
                    "debit": round(max(net, 0.0), 2),
                    "credit": round(max(-net, 0.0), 2),
                }
            )
        result.sort(key=lambda r: _code_order(r["account"]))
        return {"date": day.isoformat(), "accounts": result}

    def trial_balance(
        self,
        start: str | None = None,
        end: str | None = None,
        account_prefixes: list[str] | None = None,
    ) -> dict[str, Any]:
        """The trial balance («оборотно-сальдовая ведомость») for a period, by account."""
        today = date.today()
        start_day = _day(start, today.replace(day=1, month=1))
        end_day = _day(end, today)
        rows = self.odata.virtual_table(
            REGISTER,
            "BalanceAndTurnovers",
            {
                "StartPeriod": datetime_literal(start_day),
                "EndPeriod": datetime_literal(datetime.combine(end_day, datetime.max.time())),
            },
        )
        names = [
            "OpeningBalanceDr",
            "OpeningBalanceCr",
            "TurnoverDr",
            "TurnoverCr",
            "ClosingBalanceDr",
            "ClosingBalanceCr",
        ]
        totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for row in rows:
            key = row.get("Account_Key", "")
            if not self._matches(key, account_prefixes):
                continue
            for name in names:
                totals[key][name] += _num(row, f"{RESOURCE}{name}") or 0.0
        result = []
        sums = dict.fromkeys(names, 0.0)
        for key, t in totals.items():
            account = self._account(key)
            line: dict[str, Any] = {"account": account["code"], "name": account["name"]}
            for name in names:
                line[_snake(name)] = round(t[name], 2)
                sums[name] += t[name]
            result.append(line)
        result.sort(key=lambda r: _code_order(r["account"]))
        return {
            "start": start_day.isoformat(),
            "end": end_day.isoformat(),
            "accounts": result,
            "totals": {_snake(n): round(v, 2) for n, v in sums.items()},
        }

    def settlements(
        self, on_date: str | None = None, account_prefixes: list[str] | None = None
    ) -> dict[str, Any]:
        """Debts with counterparties at the end of the day: balances of the settlement
        accounts (60 suppliers, 62 customers, 76 others) by counterparty."""
        prefixes = account_prefixes or ["60", "62", "76"]
        day = _day(on_date, date.today())
        moment = datetime.combine(day + timedelta(days=1), datetime.min.time())
        rows = self.odata.virtual_table(REGISTER, "Balance", {"Period": datetime_literal(moment)})
        totals: dict[tuple[str, str], float] = defaultdict(float)
        for row in rows:
            key = row.get("Account_Key", "")
            if not self._matches(key, prefixes):
                continue
            counterparty = ""
            for n in (1, 2, 3):
                value = row.get(f"ExtDimension{n}")
                kind = str(row.get(f"ExtDimension{n}_Type", ""))
                if is_guid(value) and COUNTERPARTIES.split("_", 1)[-1] in kind:
                    counterparty = value
                    break
            debit = _num(row, f"{RESOURCE}BalanceDr") or 0.0
            credit = _num(row, f"{RESOURCE}BalanceCr") or 0.0
            if not debit and not credit:
                debit = _num(row, f"{RESOURCE}Balance") or 0.0
            totals[(key, counterparty)] += debit - credit
        result = []
        for (key, counterparty), net in totals.items():
            net = round(net, 2)
            if not net:
                continue
            account = self._account(key)
            result.append(
                {
                    "account": account["code"],
                    "account_name": account["name"],
                    "counterparty": self.name_of(COUNTERPARTIES, counterparty) if counterparty else "",
                    # Positive: the counterparty owes us, negative: we owe the counterparty
                    "balance": net,
                }
            )
        result.sort(key=lambda r: (_code_order(r["account"]), r["counterparty"]))
        return {"date": day.isoformat(), "settlements": result}

    def name_of(self, entity: str, key: str) -> str:
        """The Description of a referenced object, cached."""
        if key not in self._names:
            try:
                self._names[key] = self.odata.get(entity, key, select="Description").get(
                    "Description", key
                )
            except Exception:  # noqa: BLE001 - a name is only a convenience
                self._names[key] = key
        return self._names[key]


def _num(row: dict[str, Any], name: str) -> float | None:
    value = row.get(name)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _snake(name: str) -> str:
    out = ""
    for ch in name:
        out += "_" + ch.lower() if ch.isupper() and out else ch.lower()
    return out


def _code_order(code: str) -> list[Any]:
    """Orders account codes the way the chart does: 01, 08.04, 10.01, 60.01, 90.01.1."""
    parts: list[Any] = []
    for part in code.replace(" ", "").split("."):
        parts.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    return parts
