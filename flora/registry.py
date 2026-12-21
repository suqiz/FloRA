"""The single place where equipment types are defined: ports, attributes and drawing data.

To add a device, add one entry to REGISTRY (and a glyph to symbols.py)."""
from __future__ import annotations
from dataclasses import dataclass, field, replace
from .symbols import SYMBOLS, ICONS

COMMON = {"label": "str", "note": "str"}
FLOW = ("flow", "gasflow")
TUBE = {"volume": "volume", "length": "length", "id": "length", "material": "str", "temp": "temperature"}

# Vertical port offsets (grid units) for 2..5 ports on one side.
OFFSETS = {1: (0,), 2: (-2, 2), 3: (-3, 0, 3), 4: (-3, -1, 1, 3), 5: (-4, -2, 0, 2, 4)}

ORANGE = ("#A75618", "#FFF6EB")
BLUE = ("#485E93", "#F2F5FF")
TEAL = ("#32736D", "#EAF6F3")
SLATE = ("#24566A", "#EDF5F8")


@dataclass(frozen=True)
class Spec:
    kind: str
    inputs: tuple
    outputs: tuple
    attrs: dict
    top: int                      # glyph height above centre, grid units
    colors: tuple = SLATE
    role: str = "unit"            # feed | sink | reactor | unit
    variadic: str = ""            # "inputs" | "outputs": port count is configurable
    interchangeable: bool = False  # ports on the multi side may be auto-assigned
    symbol: str = ""
    icon: str = ""


def _spec(kind, inputs=("in",), outputs=("out",), attrs=None, top=3, icon=None, **kw):
    return Spec(kind, inputs, outputs, {**COMMON, **(attrs or {})}, top,
                symbol=SYMBOLS[kind], icon=ICONS[icon or kind], **kw)


REGISTRY = {s.kind: s for s in [
    _spec("source", (), attrs={"reagent": "str", "conc": "concentration"}, top=6, colors=TEAL, role="feed"),
    _spec("gas_source", (), attrs={"gas": "str", "flow": FLOW, "pressure": "pressure"}, top=6,
          colors=TEAL, role="feed"),
    _spec("syringe_feed", (), attrs={"reagent": "str", "conc": "concentration", "flow": "flow",
                                     "volume": "volume"}, colors=TEAL, role="feed"),
    _spec("pump", attrs={"flow": FLOW}),
    _spec("mfc", attrs={"flow": FLOW}, colors=BLUE, top=5),
    _spec("mixer", ("in1", "in2"), attrs={"inputs": "int", "volume": "volume"}, variadic="inputs",
          interchangeable=True),
    _spec("splitter", outputs=("out1", "out2"), attrs={"outputs": "int", "ratio": "str"},
          variadic="outputs", interchangeable=True),
    _spec("switch_valve", outputs=("out1", "out2"), attrs={"outputs": "int", "position": "str"},
          variadic="outputs", icon="splitter"),
    _spec("separator", outputs=("top", "bottom"), attrs={"temp": "temperature"}, top=4),
    _spec("reactor", attrs=TUBE, colors=ORANGE, role="reactor", top=2),
    _spec("coil", attrs=TUBE, colors=ORANGE, role="reactor", top=4),
    _spec("packed_bed", attrs={**TUBE, "catalyst": "str"}, role="reactor", top=2, icon="reactor"),
    _spec("photoreactor", attrs={**TUBE, "wavelength": "length", "power": "power"}, role="reactor",
          top=6, icon="coil"),
    _spec("heater", attrs={"temp": "temperature"}, colors=ORANGE),
    _spec("cooler", attrs={"temp": "temperature"}, colors=ORANGE, top=4),
    _spec("filter", attrs={"pore": "length"}, top=2),
    _spec("sensor", colors=BLUE),
    _spec("pressure_sensor", colors=BLUE, top=6, icon="sensor"),
    _spec("flowir", colors=BLUE, icon="sensor"),
    _spec("bpr", attrs={"pressure": "pressure"}, colors=BLUE, top=5),
    _spec("valve", attrs={"position": "str"}, colors=BLUE),
    _spec("collector", outputs=(), attrs={"volume": "volume"}, top=5, colors=TEAL, role="sink"),
    _spec("waste", outputs=(), top=5, colors=TEAL, role="sink"),
]}

PROBES = {"pressure": "P", "temperature": "T", "flow": "F", "ir": "IR", "uv": "UV", "ph": "pH"}


def _multi_symbol(kind, n):
    """Glyphs for port counts other than the default two."""
    ys = [y * 8 for y in OFFSETS[n]]
    if kind == "mixer":
        stubs = "".join(f"M-48 {y}H-21 " for y in ys)
        top, bottom = min(ys), max(ys)
        return (f'<path d="{stubs}M-11 0H48"/>'
                f'<rect x="-21" y="{top - 6}" width="10" height="{bottom - top + 12}" rx="3" fill="#fff"/>'
                f'<path d="M-16 {top}V{bottom}" stroke="#9aa4a8" stroke-width="1.1"/>')
    paths = "".join(f"M6 0L24 {y}H48 " for y in ys)
    hub = f'<path d="M-48 0H6 {paths}" stroke-width="1.85"/><circle cx="6" r="3.4" fill="#33383d" stroke="none"/>'
    if kind == "switch_valve":
        hub = '<circle r="22" fill="#f4f5f6"/>' + hub
    return hub


def with_ports(spec: Spec, n: int) -> Spec:
    if n == 2:
        return spec
    names = tuple(f"{'in' if spec.variadic == 'inputs' else 'out'}{i}" for i in range(1, n + 1))
    return replace(spec, **{spec.variadic: names}, symbol=_multi_symbol(spec.kind, n),
                   top=max(spec.top, max(OFFSETS[n])))


def port_offset(spec: Spec, port: str) -> tuple:
    """(dx, dy) of a port from the glyph centre, grid units."""
    if port in spec.inputs:
        return -6, OFFSETS[len(spec.inputs)][spec.inputs.index(port)]
    return 6, OFFSETS[len(spec.outputs)][spec.outputs.index(port)]
