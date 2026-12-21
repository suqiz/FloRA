"""One diagnostic format for lexical, syntactic, semantic and lint messages."""
from __future__ import annotations
import difflib
from dataclasses import dataclass


@dataclass(frozen=True)
class Span:
    file: str
    line: int
    col: int
    length: int = 1


@dataclass
class Diagnostic:
    severity: str            # "error" | "warning"
    code: str                # E1xx lex/parse, E2xx semantic, E3xx/W3xx process rules
    message: str
    span: Span | None = None
    hint: str = ""

    def format(self, sources: dict | None = None) -> str:
        s = self.span
        where = f"{s.file}:{s.line}:{s.col}: " if s else ""
        out = [f"{where}{self.severity}[{self.code}]: {self.message}"]
        text = (sources or {}).get(s.file) if s else None
        if text is not None:
            lines = text.split("\n")
            if 0 < s.line <= len(lines):
                line = lines[s.line - 1].replace("\t", " ").rstrip("\r")
                gutter = f"{s.line:>4} | "
                width = max(1, min(s.length, len(line) - s.col + 1))
                out += [gutter + line, " " * (len(gutter) - 2) + "| " + " " * (s.col - 1) + "^" * width]
        if self.hint:
            out.append(f"       hint: {self.hint}")
        return "\n".join(out)


class CompileError(Exception):
    def __init__(self, diagnostics: list[Diagnostic], sources: dict | None = None):
        self.diagnostics = diagnostics
        self.sources = sources or {}
        super().__init__("\n".join(d.format(self.sources) for d in diagnostics))


class Bag:
    """Collects diagnostics so one run can report every problem."""
    def __init__(self):
        self.items: list[Diagnostic] = []
        self.sources: dict[str, str] = {}

    def error(self, code, message, span=None, hint=""):
        self.items.append(Diagnostic("error", code, message, span, hint))

    def warn(self, code, message, span=None, hint=""):
        self.items.append(Diagnostic("warning", code, message, span, hint))

    @property
    def errors(self):
        return [d for d in self.items if d.severity == "error"]

    @property
    def warnings(self):
        return [d for d in self.items if d.severity == "warning"]

    def check(self):
        if self.errors:
            raise CompileError(self.items, self.sources)


def suggest(word: str, choices) -> str:
    match = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return f"did you mean {match[0]!r}?" if match else ""
