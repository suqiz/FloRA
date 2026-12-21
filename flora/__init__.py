"""FloRA 0.3 — declarative flow-chemistry process schematic compiler."""
from .compiler import compile_file, compile_text, load_model
from .diagnostics import CompileError, Diagnostic

__version__ = "0.3"
__all__ = ["compile_file", "compile_text", "load_model", "CompileError", "Diagnostic"]
