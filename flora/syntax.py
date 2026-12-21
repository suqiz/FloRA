"""AST and recursive-descent parser with statement-level error recovery."""
from __future__ import annotations
import json
import math
import re
from dataclasses import dataclass, field
from .diagnostics import Bag, Span
from .lexer import Token, tokenize
from .units import Quantity

LANGUAGE_VERSION = "0.3"
RESERVED = {"flora", "include", "let", "unit", "use", "process", "zone", "probe",
            "align", "port", "on", "true", "false"}


@dataclass(frozen=True)
class Name:
    """A reference to a `let` constant or a unit parameter."""
    id: str


@dataclass
class Value:
    raw: object              # str | int | float | bool | Quantity | Name
    span: Span


@dataclass
class Ref:
    name: str
    port: str | None
    span: Span

    def __str__(self):
        return self.name + (f".{self.port}" if self.port else "")


@dataclass
class Device:
    kind: str
    name: str
    attrs: dict
    span: Span
    kind_span: Span


@dataclass
class Use:
    unit: str
    name: str
    args: dict
    span: Span


@dataclass
class Connect:
    arrow: str               # "->" material, "~>" signal
    name: str | None
    ends: list
    attrs: dict
    span: Span


@dataclass
class Zone:
    name: str
    attrs: dict
    body: list
    span: Span


@dataclass
class Probe:
    kind: str
    name: str
    target: Ref
    attrs: dict
    span: Span


@dataclass
class Align:
    axis: str
    refs: list
    span: Span


@dataclass
class Export:
    name: str
    target: Ref
    span: Span


@dataclass
class Mention:
    """A bare `name;` inside a zone block."""
    ref: Ref


@dataclass
class UnitDef:
    name: str
    params: list             # [(name, default Value | None)]
    body: list
    span: Span


@dataclass
class File:
    includes: list = field(default_factory=list)    # [Value]
    lets: list = field(default_factory=list)        # [(name, Value, span)]
    units: list = field(default_factory=list)
    title: str = ""
    attrs: dict = field(default_factory=dict)
    body: list | None = None                        # None = library file
    span: Span | None = None


class _Abort(Exception):
    pass


class Parser:
    def __init__(self, source: str, file: str, bag: Bag):
        bag.sources[file] = source
        self.bag = bag
        self.tokens = tokenize(source, file, bag)
        self.i = 0

    # ---- primitives -------------------------------------------------
    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def peek(self) -> Token:
        return self.tokens[min(self.i + 1, len(self.tokens) - 1)]

    def fail(self, message, hint="", code="E102", span=None):
        self.bag.error(code, message, span or self.tok.span, hint)
        raise _Abort()

    def advance(self) -> Token:
        t = self.tok
        if t.kind != "EOF":
            self.i += 1
        return t

    def accept(self, value) -> bool:
        if self.tok.value == value:
            self.advance()
            return True
        return False

    def expect(self, value, hint="") -> Token:
        if self.tok.value != value:
            self.fail(f"expected {value!r}, got {self.tok.value!r}", hint)
        return self.advance()

    def ident(self, what="identifier") -> Token:
        if self.tok.kind != "ID":
            self.fail(f"expected {what}, got {self.tok.value!r}")
        if self.tok.value in RESERVED:
            self.fail(f"{self.tok.value!r} is a reserved word and cannot be used as {what}", code="E103")
        return self.advance()

    def string(self) -> Value:
        t = self.tok
        if t.kind != "STRING":
            self.fail(f"expected string, got {t.value!r}")
        self.advance()
        try:
            text = json.loads(t.value)
        except json.JSONDecodeError:
            self.fail("invalid string escape", span=t.span)
        if any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF or ord(c) in (0xFFFE, 0xFFFF) for c in text):
            self.fail("strings must be printable, single-line Unicode", span=t.span)
        return Value(text, t.span)

    def value(self) -> Value:
        t = self.tok
        if t.kind == "STRING":
            return self.string()
        if t.kind == "NUMBER":
            self.advance()
            number, unit = re.fullmatch(r"([+-]?[\d.]+(?:[eE][+-]?\d+)?)[ \t]*(.*)", t.value).groups()
            try:
                num = float(number) if any(c in number for c in ".eE") else int(number)
                value = Quantity(num, unit) if unit else num
                finite = math.isfinite(value.canonical if unit else num)
            except (ValueError, OverflowError):
                finite = False
            if not finite:
                self.fail("number out of range", span=t.span)
            if not unit and self.tok.kind == "ID":
                self.fail(f"unknown unit {self.tok.value!r}", "units are case-sensitive, e.g. mL/min, bar, °C")
            return Value(value, t.span)
        if t.value in ("true", "false"):
            self.advance()
            return Value(t.value == "true", t.span)
        if t.kind == "ID" and t.value not in RESERVED:
            self.advance()
            return Value(Name(t.value), t.span)
        self.fail(f"expected a value, got {t.value!r}")

    def attrs(self) -> dict:
        result = {}
        if not self.accept("("):
            return result
        while not self.accept(")"):
            key = self.ident("attribute name")
            if key.value in result:
                self.fail(f"duplicate attribute {key.value!r}", span=key.span)
            self.expect("=")
            result[key.value] = self.value()
            if not self.accept(","):
                self.expect(")")
                break
        return result

    def ref(self) -> Ref:
        t = self.ident("name")
        name, port = t.value, None
        if self.accept("."):
            port = self.ident("port name").value
        return Ref(name, port, t.span)

    # ---- recovery ---------------------------------------------------
    def sync(self):
        depth = 0
        while self.tok.kind != "EOF":
            v = self.tok.value
            if v == "}" and depth == 0:
                return
            self.advance()
            if v == "{":
                depth += 1
            elif v == "}":
                depth -= 1
                if depth == 0:
                    return
            elif v == ";" and depth == 0:
                return

    def block(self, context) -> list:
        self.expect("{")
        body = []
        while not self.accept("}"):
            if self.tok.kind == "EOF":
                self.fail("missing '}' before end of file")
            start = self.i
            try:
                body.append(self.statement(context))
            except _Abort:
                self.sync()
                if self.i == start:
                    self.advance()
        return body

    # ---- grammar ----------------------------------------------------
    def statement(self, context):
        t = self.tok
        if t.value == "zone":
            if context == "zone":
                self.fail("zones cannot be nested")
            self.advance()
            name = self.ident("zone name").value
            attrs = self.attrs()
            return Zone(name, attrs, self.block("zone"), t.span)
        if t.value == "probe":
            self.advance()
            kind = self.ident("probe kind").value
            name = self.ident("probe name").value
            self.expect("on", "syntax: probe pressure PT1 on M.out;")
            node = Probe(kind, name, self.ref(), self.attrs(), t.span)
        elif t.value == "align":
            self.advance()
            axis = self.ident("'row' or 'column'")
            if axis.value not in ("row", "column"):
                self.fail("expected 'row' or 'column'", span=axis.span)
            refs = [self.ref()]
            while self.accept(","):
                refs.append(self.ref())
            node = Align(axis.value, refs, t.span)
        elif t.value == "port":
            if context != "unit":
                self.fail("'port' is only allowed inside a unit")
            self.advance()
            name = self.ident("port name").value
            self.expect("=")
            node = Export(name, self.ref(), t.span)
        elif t.value == "use":
            self.advance()
            unit = self.ident("unit name").value
            name = self.ident("instance name").value
            node = Use(unit, name, self.attrs(), t.span)
        elif t.kind == "ID" and self.peek().value == ":":
            name = self.ident("connection name").value
            self.expect(":")
            node = self.connection(name, self.ref(), t.span)
        elif t.kind == "ID" and self.peek().kind == "ID":
            kind = self.ident("equipment type")
            name = self.ident("equipment name")
            node = Device(kind.value, name.value, self.attrs(), name.span, kind.span)
        else:
            first = self.ref()
            if context == "zone" and self.tok.value == ";":
                node = Mention(first)
            else:
                node = self.connection(None, first, t.span)
        if context == "zone" and not isinstance(node, (Device, Use, Mention)):
            self.bag.error("E102", "only declarations and names are allowed inside a zone block", node.span)
        self.expect(";", "every statement ends with ';'")
        return node

    def connection(self, name, first, span):
        ends = [first]
        if self.tok.kind != "ARROW":
            self.fail(f"expected '->' or '~>', got {self.tok.value!r}")
        arrow = self.tok.value
        while self.tok.kind == "ARROW":
            if self.tok.value != arrow:
                self.fail("cannot mix '->' and '~>' in one chain")
            self.advance()
            ends.append(self.ref())
        attrs = self.attrs()
        if len(ends) > 2 and (name or attrs):
            self.fail("a chain cannot be named or carry attributes", "split off the hop that needs them", span=span)
        return Connect(arrow, name, ends, attrs, span)

    def parse(self) -> File:
        f = File()
        if self.accept("flora"):
            try:
                version = self.advance()
                if version.value != LANGUAGE_VERSION:
                    self.fail(f"unsupported language version {version.value}; this compiler reads {LANGUAGE_VERSION}",
                              code="E104", span=version.span)
                self.expect(";")
            except _Abort:
                return f
        while self.tok.kind != "EOF":
            start = self.i
            try:
                t = self.tok
                if self.accept("include"):
                    f.includes.append(self.string())
                    self.expect(";")
                elif self.accept("let"):
                    name = self.ident("constant name")
                    self.expect("=")
                    f.lets.append((name.value, self.value(), name.span))
                    self.expect(";")
                elif self.accept("unit"):
                    name = self.ident("unit name")
                    params = []
                    if self.accept("("):
                        while not self.accept(")"):
                            p = self.ident("parameter name").value
                            params.append((p, self.value() if self.accept("=") else None))
                            if not self.accept(","):
                                self.expect(")")
                                break
                    f.units.append(UnitDef(name.value, params, self.block("unit"), name.span))
                elif self.accept("process"):
                    if f.body is not None:
                        self.fail("only one process per file", span=t.span)
                    f.title, f.span = self.string().raw, t.span
                    f.attrs = self.attrs()
                    f.body = self.block("process")
                else:
                    self.fail(f"expected include, let, unit or process, got {t.value!r}")
            except _Abort:
                self.sync()
                if self.i == start or self.tok.value == "}":
                    self.advance()
        return f
