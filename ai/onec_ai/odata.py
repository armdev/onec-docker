"""A small client of the standard OData interface (OData v3) of 1C:Enterprise.

1C names the entity sets by the kind and the name of the metadata object, such as
Catalog_Контрагенты, Document_РеализацияТоваровУслуг or AccountingRegister_Хозрасчетный.
Objects are keyed by Ref_Key, references to other objects are <Attribute>_Key fields and
the tabular sections of an object are arrays of rows. Virtual tables of registers, such as
Balance or Turnovers, are functions of the register entity set.
"""

from __future__ import annotations

import base64
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

import httpx

GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
EMPTY_GUID = "00000000-0000-0000-0000-000000000000"

# Characters left as they are in the path and the query: the OData literals use them
_SAFE_PATH = "/()'=,_$:-."
_SAFE_QUERY = "'(),:$/_-.*"


class ODataError(Exception):
    """An error reported by the server, with the message 1C gives."""

    def __init__(self, status: int, message: str, url: str = ""):
        self.status = status
        self.message = message
        self.url = url
        super().__init__(f"HTTP {status}: {message}")


# --- Literals ----------------------------------------------------------------------------


def string_literal(value: str) -> str:
    """A string literal: in single quotes, with quotes inside doubled."""
    return "'" + value.replace("'", "''") + "'"


def guid_literal(value: str) -> str:
    return f"guid'{normalize_key(value)}'"


def datetime_literal(value: date | datetime | str) -> str:
    """A datetime literal; a date alone means its start, a string is taken as ISO 8601."""
    if isinstance(value, str):
        value = parse_datetime(value)
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    return f"datetime'{value.strftime('%Y-%m-%dT%H:%M:%S')}'"


def parse_datetime(value: str) -> datetime:
    value = value.strip()
    if len(value) == 10:
        return datetime.fromisoformat(value + "T00:00:00")
    return datetime.fromisoformat(value.replace("Z", ""))


def normalize_key(key: str) -> str:
    """The bare GUID of a key given as a GUID or as guid'...'."""
    key = key.strip()
    match = re.fullmatch(r"guid'(.+)'", key)
    if match:
        key = match.group(1)
    if not GUID_RE.match(key):
        raise ValueError(f"not a 1C reference key (GUID): {key!r}")
    return key.lower()


def is_guid(value: Any) -> bool:
    return isinstance(value, str) and bool(GUID_RE.match(value))


# --- Metadata ----------------------------------------------------------------------------


@dataclass
class Property:
    name: str
    type: str
    nullable: bool = True


@dataclass
class StructuredType:
    name: str
    properties: dict[str, Property] = field(default_factory=dict)
    keys: list[str] = field(default_factory=list)


@dataclass
class FunctionImport:
    name: str
    entity_set: str
    binding: str
    parameters: dict[str, str] = field(default_factory=dict)


@dataclass
class Metadata:
    """The parts of $metadata the tools need: entity sets, their fields and virtual tables."""

    types: dict[str, StructuredType] = field(default_factory=dict)
    entity_sets: dict[str, str] = field(default_factory=dict)  # set name -> type name
    functions: list[FunctionImport] = field(default_factory=list)

    @classmethod
    def parse(cls, xml: bytes | str) -> Metadata:
        root = ET.fromstring(xml)
        meta = cls()
        for element in root.iter():
            tag = _local(element.tag)
            if tag in ("EntityType", "ComplexType"):
                structured = StructuredType(element.get("Name", ""))
                for child in element:
                    child_tag = _local(child.tag)
                    if child_tag == "Property":
                        structured.properties[child.get("Name", "")] = Property(
                            child.get("Name", ""),
                            child.get("Type", ""),
                            child.get("Nullable", "true") != "false",
                        )
                    elif child_tag == "Key":
                        structured.keys = [
                            ref.get("Name", "") for ref in child if _local(ref.tag) == "PropertyRef"
                        ]
                meta.types[structured.name] = structured
            elif tag == "EntitySet":
                meta.entity_sets[element.get("Name", "")] = _short(element.get("EntityType", ""))
            elif tag == "FunctionImport":
                params = {
                    p.get("Name", ""): p.get("Type", "")
                    for p in element
                    if _local(p.tag) == "Parameter"
                }
                binding = params.pop("bindingParameter", "")
                meta.functions.append(
                    FunctionImport(
                        element.get("Name", ""),
                        element.get("EntitySet", ""),
                        _short(binding.replace("Collection(", "").rstrip(")")),
                        params,
                    )
                )
        return meta

    def entity_type(self, entity_set: str) -> StructuredType | None:
        type_name = self.entity_sets.get(entity_set)
        return self.types.get(type_name) if type_name else None

    def describe(self, entity_set: str) -> dict[str, Any]:
        """Fields, tabular sections and virtual tables of an entity set, for a model to read."""
        entity = self.entity_type(entity_set)
        if entity is None:
            raise KeyError(entity_set)
        fields: dict[str, str] = {}
        tables: dict[str, dict[str, str]] = {}
        for prop in entity.properties.values():
            collection = re.fullmatch(r"Collection\((.+)\)", prop.type)
            row_type = self.types.get(_short(collection.group(1))) if collection else None
            if row_type is not None:
                tables[prop.name] = {p.name: _short(p.type) for p in row_type.properties.values()}
            else:
                fields[prop.name] = _short(prop.type)
        result: dict[str, Any] = {"entity": entity_set, "fields": fields}
        if tables:
            result["tabular_sections"] = tables
        functions = sorted(
            {f.name for f in self.functions if f.binding in (entity.name, entity_set)}
        )
        if functions:
            result["virtual_tables"] = functions
        return result

    def field_names(self, entity_set: str) -> set[str] | None:
        entity = self.entity_type(entity_set)
        return set(entity.properties) if entity else None

    def row_fields(self, entity_set: str, table: str) -> set[str] | None:
        entity = self.entity_type(entity_set)
        if entity is None or table not in entity.properties:
            return None
        collection = re.fullmatch(r"Collection\((.+)\)", entity.properties[table].type)
        row_type = self.types.get(_short(collection.group(1))) if collection else None
        return set(row_type.properties) if row_type else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _short(type_name: str) -> str:
    """StandardODATA.Catalog_X -> Catalog_X, Edm.String stays as it is."""
    if type_name.startswith("Edm."):
        return type_name
    return type_name.rsplit(".", 1)[-1]


# --- Client ------------------------------------------------------------------------------


class OData:
    def __init__(
        self,
        base_url: str,
        user: str = "",
        password: str = "",
        timeout: float = 60,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        headers = {"Accept": "application/json"}
        if user:
            # 1C takes the user name in UTF-8, so Cyrillic names work
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        self._http = httpx.Client(headers=headers, timeout=timeout, transport=transport)
        self._metadata: Metadata | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> OData:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- Transport ---

    def url(self, path: str, params: dict[str, Any] | None = None) -> str:
        url = f"{self.base_url}/{quote(path.lstrip('/'), safe=_SAFE_PATH)}"
        query = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        if query:
            url += "?" + "&".join(
                f"{k}={quote(str(v), safe=_SAFE_QUERY)}" for k, v in query.items()
            )
        return url

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
        fmt: bool = True,
    ) -> Any:
        params = dict(params or {})
        if fmt:
            params.setdefault("$format", "json")
        url = self.url(path, params)
        try:
            response = self._http.request(method, url, json=json)
        except httpx.HTTPError as exc:
            raise ODataError(0, f"cannot reach the 1C server at {self.base_url}: {exc}", url) from exc
        if response.status_code >= 400:
            raise ODataError(response.status_code, _error_message(response), url)
        if not response.content:
            return None
        if "json" in response.headers.get("content-type", ""):
            return response.json()
        return response.content

    # --- Metadata ---

    def metadata(self, refresh: bool = False) -> Metadata:
        if self._metadata is None or refresh:
            xml = self.request("GET", "$metadata", fmt=False)
            if not isinstance(xml, bytes | str):
                raise ODataError(500, "the server returned no $metadata")
            self._metadata = Metadata.parse(xml)
        return self._metadata

    def entity_sets(self) -> list[str]:
        return sorted(self.metadata().entity_sets)

    # --- Reading ---

    def list(
        self,
        entity: str,
        filter: str | None = None,
        select: str | None = None,
        top: int | None = None,
        skip: int | None = None,
        orderby: str | None = None,
        expand: str | None = None,
    ) -> list[dict[str, Any]]:
        data = self.request(
            "GET",
            entity,
            {
                "$filter": filter,
                "$select": select,
                "$top": top,
                "$skip": skip,
                "$orderby": orderby,
                "$expand": expand,
            },
        )
        return _rows(data)

    def count(self, entity: str, filter: str | None = None) -> int:
        data = self.request("GET", f"{entity}/$count", {"$filter": filter}, fmt=False)
        return int(data.decode() if isinstance(data, bytes) else data)

    def get(
        self, entity: str, key: str, select: str | None = None, expand: str | None = None
    ) -> dict[str, Any]:
        data = self.request(
            "GET", f"{entity}({guid_literal(key)})", {"$select": select, "$expand": expand}
        )
        return _strip(data)

    def find_one(self, entity: str, filter: str) -> dict[str, Any] | None:
        rows = self.list(entity, filter=filter, top=1)
        return rows[0] if rows else None

    def virtual_table(
        self,
        entity: str,
        function: str,
        params: dict[str, str] | None = None,
        filter: str | None = None,
        select: str | None = None,
        top: int | None = None,
    ) -> list[dict[str, Any]]:
        """Calls a virtual table such as Balance(Period=datetime'...'). The parameter values
        are OData literals: datetime'...', guid'...' or a quoted string."""
        args = ",".join(f"{k}={v}" for k, v in (params or {}).items() if v not in (None, ""))
        data = self.request(
            "GET", f"{entity}/{function}({args})", {"$filter": filter, "$select": select, "$top": top}
        )
        return _rows(data)

    # --- Writing ---

    def create(self, entity: str, data: dict[str, Any]) -> dict[str, Any]:
        return _strip(self.request("POST", entity, json=data))

    def update(self, entity: str, key: str, data: dict[str, Any]) -> dict[str, Any]:
        result = self.request("PATCH", f"{entity}({guid_literal(key)})", json=data)
        return _strip(result) if result else self.get(entity, key)

    def post_document(self, entity: str, key: str, operational: bool = False) -> None:
        self.request(
            "POST",
            f"{entity}({guid_literal(key)})/Post",
            {"PostingModeOperational": str(operational).lower()},
        )

    def unpost_document(self, entity: str, key: str) -> None:
        self.request("POST", f"{entity}({guid_literal(key)})/Unpost")


def _rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        rows = data.get("value", [])
        return [_strip(row) for row in rows]
    return []


def _strip(data: Any) -> Any:
    """Drops the odata.* annotations, which say nothing to a model."""
    if isinstance(data, dict):
        return {
            k: _strip(v)
            for k, v in data.items()
            if not k.startswith("odata.") and "@odata." not in k and "@navigationLinkUrl" not in k
        }
    if isinstance(data, list):
        return [_strip(v) for v in data]
    return data


def _error_message(response: httpx.Response) -> str:
    """1C reports errors as {"odata.error": {"code": ..., "message": {"value": ...}}}."""
    try:
        body = response.json()
        error = body.get("odata.error") or body.get("error") or {}
        message = error.get("message")
        if isinstance(message, dict):
            message = message.get("value")
        if message:
            return str(message)
    except ValueError:
        pass
    text = response.text.strip()
    if not text:
        return response.reason_phrase
    # An XML error document
    match = re.search(r"<message[^>]*>(.*?)</message>", text, re.S)
    if match:
        return match.group(1).strip()
    return text[:500]
