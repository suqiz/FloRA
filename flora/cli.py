from __future__ import annotations
import argparse
import sys
from pathlib import Path

from .compiler import FORMATS, STYLES, compile_model, load_model
from .diagnostics import CompileError
from .render import gallery

SUFFIX = {"svg": ".svg", "dot": ".dot", "json": ".json", "bom": ".csv", "report": ".txt"}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="flora", description="FloRA 0.3 process schematic compiler")
    ap.add_argument("input", type=Path, nargs="?")
    ap.add_argument("-o", "--output", type=Path)
    ap.add_argument("--format", choices=FORMATS, default="svg")
    ap.add_argument("--style", choices=STYLES, default="publication", help="SVG drawing style")
    ap.add_argument("--title", action="store_true", help="draw the process title")
    ap.add_argument("--strict", action="store_true", help="treat warnings as errors")
    ap.add_argument("--allow", action="append", default=[], metavar="CODE", help="silence a warning, e.g. W305")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate only, write nothing")
    mode.add_argument("--gallery", action="store_true", help="write the symbol library SVG")
    args = ap.parse_args(argv)
    try:
        if args.gallery:
            if args.input:
                ap.error("--gallery does not take an input file")
            path = args.output or Path("symbols.svg")
            path.write_text(gallery.render(), encoding="utf-8")
            print(f"Generated {path}")
            return 0
        if not args.input:
            ap.error("an input file is required")
        source = args.input.read_text(encoding="utf-8-sig")
        model, bag = load_model(source, str(args.input), args.input.parent)
        path = args.output or args.input.with_suffix(SUFFIX[args.format])
        if not args.check and path.exists() and any(path.samefile(src) for src in bag.sources):
            print("error: output must not overwrite an input or included source", file=sys.stderr)
            return 1
        fmt = None if args.check else args.format
        result, warnings = compile_model(model, bag, fmt, args.style, args.title, args.strict, args.allow)
        for warning in warnings:
            print(warning.format(bag.sources), file=sys.stderr)
        if args.check:
            print(f"OK: {args.input} ({len(warnings)} warning(s))")
            return 0
        path.write_text(result, encoding="utf-8")
        print(f"Generated {path} ({fmt})")
    except CompileError as exc:
        for d in exc.diagnostics:
            if d.severity == "error" or d.code not in args.allow:
                print(d.format(exc.sources), file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
