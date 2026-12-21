from __future__ import annotations
import re
from dataclasses import dataclass
from .diagnostics import Bag, Span
from .units import UNITS

_UNIT = "|".join(sorted(map(re.escape, UNITS), key=len, reverse=True))
TOKEN_RE = re.compile(
    r'(?P<WS>\s+)|(?P<COMMENT>\#[^\n]*|//[^\n]*)|'
    r'(?P<STRING>"(?:[^"\\\n]|\\.)*")|(?P<ARROW>->|~>)|'
    r'(?P<NUMBER>[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?'
    rf'(?P<UNIT>[ \t]*(?:{_UNIT})(?![\w/]))?)|'
    r'(?P<ID>(?!\d)\w+)|(?P<SYMBOL>[{}().,;:=])'
)
_FULLWIDTH = dict(zip("\uff08\uff09\uff5b\uff5d\uff1b\uff0c\uff1a\uff1d\u201c\u201d\u3002", '(){};,:=""."'))


@dataclass(frozen=True)
class Token:
    value: str
    kind: str
    span: Span


def tokenize(source: str, file: str, bag: Bag) -> list[Token]:
    tokens, pos, line, col = [], 0, 1, 1
    while pos < len(source):
        match = TOKEN_RE.match(source, pos)
        if not match:
            ch = source[pos]
            hint = f"full-width punctuation; use {_FULLWIDTH[ch]!r}" if ch in _FULLWIDTH else ""
            bag.error("E101", f"unrecognized character {ch!r}", Span(file, line, col), hint)
            pos, col = pos + 1, col + 1
            continue
        value, kind = match.group(), match.lastgroup
        if kind not in ("WS", "COMMENT"):
            tokens.append(Token(value, kind, Span(file, line, col, len(value))))
        if "\n" in value:
            line += value.count("\n")
            col = len(value.rsplit("\n", 1)[1]) + 1
        else:
            col += len(value)
        pos = match.end()
    tokens.append(Token("<EOF>", "EOF", Span(file, line, col)))
    return tokens
