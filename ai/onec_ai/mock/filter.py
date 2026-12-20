"""A parser of OData v3 $filter expressions, enough for the queries the tools make.

Supports eq ne gt ge lt le, and or not, parentheses, the literals 'text', guid'…',
datetime'…', numbers, true, false, null and the functions substringof, startswith,
endswith, tolower, toupper, length and trim.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

Row = dict[str, Any]
Expr = Callable[[Row], Any]

_TOKEN = re.compile(
    r"""
    \s*(?:
      (?P<typed>(?:guid|datetime|datetimeoffset|time|X|binary)'(?:[^']|'')*')
    | (?P<string>'(?:[^']|'')*')
    | (?P<number>-?\d+(?:\.\d+)?(?:[mMdDfFlL])?)
    | (?P<paren>[(),])
    | (?P<name>[\w/]+)
    )""",
    re.VERBOSE | re.UNICODE,
)

_COMPARE = {
    "eq": lambda a, b: _norm(a) == _norm(b),
    "ne": lambda a, b: _norm(a) != _norm(b),
    "gt": lambda a, b: _cmp(a, b, lambda x, y: x > y),
    "ge": lambda a, b: _cmp(a, b, lambda x, y: x >= y),
    "lt": lambda a, b: _cmp(a, b, lambda x, y: x < y),
    "le": lambda a, b: _cmp(a, b, lambda x, y: x <= y),
}

_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "substringof": lambda needle, hay: str(needle).lower() in str(hay or "").lower(),
    "startswith": lambda hay, prefix: str(hay or "").lower().startswith(str(prefix).lower()),
    "endswith": lambda hay, suffix: str(hay or "").lower().endswith(str(suffix).lower()),
    "tolower": lambda s: str(s or "").lower(),
    "toupper": lambda s: str(s or "").upper(),
    "length": lambda s: len(str(s or "")),
    "trim": lambda s: str(s or "").strip(),
}


class FilterError(ValueError):
    pass


def _norm(value: Any) -> Any:
    if isinstance(value, str):
        return value.lower()
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return float(value)
    return value


def _cmp(a: Any, b: Any, op: Callable[[Any, Any], bool]) -> bool:
    if a is None or b is None:
        return False
    a, b = _norm(a), _norm(b)
    try:
        return op(a, b)
    except TypeError:
        return op(str(a), str(b))


def _tokenize(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match or match.end() == pos:
            raise FilterError(f"cannot parse $filter at: {text[pos:pos + 30]!r}")
        kind = match.lastgroup or ""
        tokens.append((kind, match.group(kind)))
        pos = match.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return tokens


def _literal(kind: str, value: str) -> Any:
    if kind == "string":
        return value[1:-1].replace("''", "'")
    if kind == "number":
        number = value.rstrip("mMdDfFlL")
        return float(number) if "." in number else int(number)
    prefix, _, rest = value.partition("'")
    rest = rest[:-1].replace("''", "'")
    if prefix in ("datetime", "datetimeoffset"):
        # Compared as ISO strings: 2026-01-01T00:00:00
        return rest if "T" in rest else rest + "T00:00:00"
    return rest


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise FilterError("unexpected end of $filter")
        self.pos += 1
        return token

    def keyword(self, *words: str) -> str | None:
        token = self.peek()
        if token and token[0] == "name" and token[1] in words:
            self.pos += 1
            return token[1]
        return None

    def expect(self, value: str) -> None:
        kind, text = self.take()
        if text != value:
            raise FilterError(f"expected {value!r} in $filter, got {text!r}")

    def parse(self) -> Expr:
        expr = self.or_expr()
        if self.peek() is not None:
            raise FilterError(f"unexpected {self.peek()[1]!r} in $filter")  # type: ignore[index]
        return expr

    def or_expr(self) -> Expr:
        left = self.and_expr()
        while self.keyword("or"):
            right = self.and_expr()
            left = (lambda l, r: lambda row: bool(l(row)) or bool(r(row)))(left, right)
        return left

    def and_expr(self) -> Expr:
        left = self.unary()
        while self.keyword("and"):
            right = self.unary()
            left = (lambda l, r: lambda row: bool(l(row)) and bool(r(row)))(left, right)
        return left

    def unary(self) -> Expr:
        if self.keyword("not"):
            inner = self.unary()
            return lambda row: not inner(row)
        return self.comparison()

    def comparison(self) -> Expr:
        left = self.primary()
        op = self.keyword(*_COMPARE)
        if op is None:
            return left
        right = self.primary()
        func = _COMPARE[op]
        return lambda row: func(left(row), right(row))

    def primary(self) -> Expr:
        kind, text = self.take()
        if kind == "paren" and text == "(":
            inner = self.or_expr()
            self.expect(")")
            return inner
        if kind in ("string", "number", "typed"):
            value = _literal(kind, text)
            return lambda row: value
        if kind == "name":
            if text == "true":
                return lambda row: True
            if text == "false":
                return lambda row: False
            if text == "null":
                return lambda row: None
            nxt = self.peek()
            if nxt and nxt == ("paren", "("):
                func = _FUNCTIONS.get(text)
                if func is None:
                    raise FilterError(f"unsupported function {text} in $filter")
                self.take()
                args: list[Expr] = []
                if self.peek() != ("paren", ")"):
                    args.append(self.or_expr())
                    while self.peek() == ("paren", ","):
                        self.take()
                        args.append(self.or_expr())
                self.expect(")")
                return lambda row: func(*(a(row) for a in args))
            path = text.split("/")
            return lambda row: _field(row, path)
        raise FilterError(f"unexpected {text!r} in $filter")


def _field(row: Row, path: list[str]) -> Any:
    value: Any = row
    for part in path:
        if not isinstance(value, dict) or part not in value:
            raise FilterError(f"unknown field {'/'.join(path)} in $filter")
        value = value[part]
    return value


def compile_filter(text: str) -> Expr:
    return _Parser(_tokenize(text)).parse()
