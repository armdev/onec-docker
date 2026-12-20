"""Fills a 1C infobase with test data over OData, from a JSON description.

Run with:  python -m onec_ai.seed [seed/accounting.json] [--dry-run] [--no-post]

Each entry of "objects" is one object:
  id        a name other entries refer to as "@id"
  entity    the entity set, e.g. Catalog_Контрагенты
  find      an OData $filter: the first object it finds is taken; the object is created
            from "data" only if nothing is found and "data" is given
  match     fields of "data" whose values identify an existing object, so the seed can run
            again without making duplicates
  required  false: a missing object is not an error, references to it are left out
  post      post the document after creating it
  data      field values. A string value can refer to:
              "@id"             the Ref_Key of another entry
              "@account:41.01"  an account of the chart of accounts by its code
              "@date:-30"       a date 30 days ago (ISO, at 10:00)
              "@today"          today
            Fields and tabular sections the infobase does not publish are left out, so one
            file suits different versions of the configuration.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .accounting import CHART
from .config import settings
from .odata import EMPTY_GUID, OData, ODataError, string_literal

# The image keeps the seed files in /app/seed; a checkout has them next to the package
DEFAULT_FILE = os.environ.get("SEED_FILE") or next(
    (
        str(p)
        for p in (
            Path.cwd() / "seed" / "accounting.json",
            Path(__file__).resolve().parent.parent / "seed" / "accounting.json",
        )
        if p.exists()
    ),
    "seed/accounting.json",
)


class Unresolved(Exception):
    """A reference to an object that is missing or failed."""


@dataclass
class Result:
    id: str
    entity: str
    status: str  # created, existing, missing, skipped, failed
    key: str = ""
    detail: str = ""
    dropped: list[str] = field(default_factory=list)


class Seeder:
    def __init__(self, odata: OData, dry_run: bool = False, post: bool = True, out=sys.stdout):
        self.odata = odata
        self.dry_run = dry_run
        self.post = post
        self.out = out
        self.refs: dict[str, str | None] = {}
        self.accounts: dict[str, str] | None = None
        self.results: list[Result] = []

    # --- References ---

    def account(self, code: str) -> str | None:
        if self.accounts is None:
            try:
                rows = self.odata.list(CHART, select="Ref_Key,Code")
                self.accounts = {r["Code"]: r["Ref_Key"] for r in rows}
            except ODataError:
                self.accounts = {}
        return self.accounts.get(code)

    def resolve(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: self.resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        if not isinstance(value, str) or not value.startswith("@"):
            return value
        if value.startswith("@@"):
            return value[1:]
        if value == "@today":
            return date.today().isoformat() + "T10:00:00"
        if value.startswith("@date:"):
            days = int(value.split(":", 1)[1])
            moment = datetime.combine(date.today() + timedelta(days=days), datetime.min.time())
            return moment.replace(hour=10).isoformat()
        if value.startswith("@account:"):
            key = self.account(value.split(":", 1)[1])
            if key is None:
                raise Unresolved(f"no account {value.split(':', 1)[1]} in {CHART}")
            return key
        name = value[1:]
        if name not in self.refs:
            raise Unresolved(f"unknown reference {value}")
        key = self.refs[name]
        if key is None:
            raise Unresolved(f"{value} is missing")
        return key

    def resolve_fields(self, data: dict[str, Any]) -> dict[str, Any]:
        """Resolves the references; a field with an optional missing reference is left out."""
        result: dict[str, Any] = {}
        for name, value in data.items():
            if isinstance(value, list):
                result[name] = [self.resolve_fields(row) for row in value]
                continue
            try:
                result[name] = self.resolve(value)
            except Unresolved:
                ref = value[1:] if isinstance(value, str) else ""
                if ref in self.refs and self.refs[ref] is None and ref in self.optional:
                    continue
                raise
        return result

    # --- Metadata ---

    def published(self, entity: str, data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Leaves out what the entity set does not have."""
        meta = self.odata.metadata()
        fields = meta.field_names(entity)
        if fields is None:
            return data, []
        kept: dict[str, Any] = {}
        dropped: list[str] = []
        for name, value in data.items():
            if name not in fields:
                dropped.append(name)
                continue
            if isinstance(value, list):
                row_fields = meta.row_fields(entity, name) or set()
                rows = []
                for row in value:
                    rows.append({k: v for k, v in row.items() if k in row_fields})
                    dropped.extend(f"{name}.{k}" for k in row if k not in row_fields)
                kept[name] = rows
            else:
                kept[name] = value
        return kept, sorted(set(dropped))

    # --- Run ---

    def run(self, spec: dict[str, Any]) -> list[Result]:
        entries = spec.get("objects", [])
        self.optional = {e["id"] for e in entries if e.get("required", True) is False}
        sets = set(self.odata.entity_sets())
        for entry in entries:
            result = self.seed_one(entry, sets)
            self.results.append(result)
            self.refs[entry["id"]] = result.key or None
            self.report(result)
        return self.results

    def seed_one(self, entry: dict[str, Any], sets: set[str]) -> Result:
        oid, entity = entry["id"], entry["entity"]
        if entity not in sets:
            status = "missing" if entry.get("required", True) is False else "failed"
            return Result(oid, entity, status, detail="the entity set is not published over OData")
        try:
            data = self.resolve_fields(entry.get("data", {}))
        except Unresolved as exc:
            return Result(oid, entity, "skipped", detail=str(exc))
        data, dropped = self.published(entity, data)
        try:
            existing = self.find(entity, entry, data)
            if existing:
                return Result(oid, entity, "existing", existing["Ref_Key"], _label(existing))
            if not entry.get("data"):
                status = "missing" if entry.get("required", True) is False else "failed"
                return Result(oid, entity, status, detail=f"nothing matches {entry.get('find')}")
            if self.dry_run:
                return Result(oid, entity, "created", EMPTY_GUID, "dry run", dropped)
            created = self.odata.create(entity, data)
            result = Result(oid, entity, "created", created["Ref_Key"], _label(created), dropped)
        except ODataError as exc:
            return Result(oid, entity, "failed", detail=exc.message, dropped=dropped)
        if entry.get("post") and self.post and entity.startswith("Document_"):
            try:
                self.odata.post_document(entity, result.key)
                result.detail += ", posted"
            except ODataError as exc:
                result.detail += f", NOT posted: {exc.message}"
        return result

    def find(self, entity: str, entry: dict[str, Any], data: dict[str, Any]) -> dict[str, Any] | None:
        if entry.get("find"):
            return self.odata.find_one(entity, entry["find"])
        conditions = []
        for name in entry.get("match", []):
            if name not in data:
                continue
            value = data[name]
            if isinstance(value, str) and len(value) == 36 and value.count("-") == 4:
                conditions.append(f"{name} eq guid'{value}'")
            elif isinstance(value, str):
                conditions.append(f"{name} eq {string_literal(value)}")
            else:
                conditions.append(f"{name} eq {json.dumps(value)}")
        if not conditions:
            return None
        conditions.append("DeletionMark eq false")
        return self.odata.find_one(entity, " and ".join(conditions))

    def report(self, result: Result) -> None:
        mark = {"created": "+", "existing": "=", "missing": "?", "skipped": "-", "failed": "!"}[result.status]
        line = f" {mark} {result.status:<8} {result.entity:<40} {result.id:<16} {result.detail}"
        print(line.rstrip(), file=self.out)
        if result.dropped:
            print(f"   (not in the infobase, left out: {', '.join(result.dropped)})", file=self.out)


def _label(obj: dict[str, Any]) -> str:
    if obj.get("Number"):
        return f"№ {obj['Number']} от {str(obj.get('Date', ''))[:10]}"
    return str(obj.get("Description") or obj.get("Code") or "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fill a 1C infobase with test data over OData")
    parser.add_argument("file", nargs="?", default=DEFAULT_FILE, help="the seed description")
    parser.add_argument("--dry-run", action="store_true", help="find and check, create nothing")
    parser.add_argument("--no-post", action="store_true", help="create documents without posting")
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.file).read_text(encoding="utf-8"))
    s = settings()
    print(f"Seeding {s.odata_url} from {args.file}")
    with OData(s.odata_url, s.user, s.password, s.timeout) as odata:
        try:
            odata.metadata()
        except ODataError as exc:
            print(f"Cannot read the OData metadata: {exc}", file=sys.stderr)
            print(
                "Is the infobase running and is its standard OData interface published? "
                "See 'make info' and the README.",
                file=sys.stderr,
            )
            return 2
        results = Seeder(odata, dry_run=args.dry_run, post=not args.no_post).run(spec)
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    print("Done: " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    not_posted = [r for r in results if "NOT posted" in r.detail]
    if counts.get("failed") or not_posted:
        print(
            "Some objects failed or were not posted. Fields the configuration requires may be"
            " missing in the seed file, or objects are not in the OData composition.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
