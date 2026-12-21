"""Pipeline: parse -> elaborate -> check -> emit."""
from __future__ import annotations
import json
import shutil
import subprocess
from pathlib import Path

from . import export
from .checks import check
from .diagnostics import Bag, CompileError, Diagnostic
from .model import Elaborator
from .render import cards, publication
from .syntax import Parser

FORMATS = ("svg", "dot", "json", "bom", "report")
STYLES = ("publication", "cards")


def layout(dot: str) -> dict:
    if not shutil.which("dot"):
        raise CompileError([Diagnostic("error", "E403", "Graphviz 'dot' not found; install it or use another --format")])
    try:
        result = subprocess.run(["dot", "-Tjson"], input=dot, text=True, encoding="utf-8", capture_output=True)
        if result.returncode:
            raise ValueError(result.stderr.strip() or f"dot exited with code {result.returncode}")
        return json.loads(result.stdout)
    except (OSError, ValueError) as exc:
        raise CompileError([Diagnostic("error", "E403", f"Graphviz layout failed: {exc}")]) from exc


def load_model(source: str, filename: str = "<string>", base: Path | None = None):
    """Return (model, diagnostics bag). Raises CompileError listing every error found."""
    bag = Bag()
    tree = Parser(source, filename, bag).parse()
    bag.check()                      # do not pile semantic errors on top of syntax errors
    model = Elaborator(bag).run(tree, base)
    bag.check()
    check(model, bag)
    bag.check()
    return model, bag


def compile_text(source, format="svg", filename="<string>", base=None, style="publication",
                 show_title=False, strict=False, allow=()):
    """Return (output text, list of warning Diagnostics)."""
    if format not in FORMATS or style not in STYLES:
        raise ValueError(f"unknown format or style: {format}, {style}")
    model, bag = load_model(source, filename, base)
    return compile_model(model, bag, format, style, show_title, strict, allow)


def compile_model(model, bag, format, style, show_title, strict, allow):
    """Emit output and filter diagnostics. A check-only run skips rendering."""
    if format is None:
        result = None
    elif format == "json":
        result = export.to_json(model)
    elif format == "bom":
        result = export.to_bom(model)
    elif format == "report":
        result = export.to_report(model)
    elif format == "dot":
        result = cards.to_dot(model)
    else:
        renderer = publication if style == "publication" else cards
        result = renderer.render(model, layout, bag, show_title)
    bag.check()
    ignored = set(allow)
    warnings = [d for d in bag.warnings if d.code not in ignored]
    if strict and warnings:
        raise CompileError(warnings, bag.sources)
    return result, warnings


def compile_file(path, **options):
    path = Path(path)
    return compile_text(path.read_text(encoding="utf-8-sig"), filename=str(path), base=path.parent, **options)
