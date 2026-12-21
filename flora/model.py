"""Resolved intermediate representation and elaboration of the AST into it."""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from . import syntax as ast
from .diagnostics import Bag, Span, suggest
from .registry import REGISTRY, PROBES, Spec, with_ports
from .units import Quantity


@dataclass
class Equipment:
    name: str
    kind: str
    spec: Spec
    attrs: dict
    span: Span
    zone: str | None = None
    explicit: set[str] | None = None    # attrs explicitly written by the caller (not unit defaults)


@dataclass
class Stream:
    name: str
    source: str
    source_port: str
    target: str
    target_port: str
    attrs: dict
    span: Span


@dataclass
class Probe:
    name: str
    kind: str
    stream: str
    attrs: dict
    span: Span


@dataclass
class Signal:
    source: str
    target: str
    attrs: dict
    span: Span


@dataclass
class Zone:
    name: str
    temp: Quantity | None
    members: list
    span: Span
    implicit: bool = False

    @property
    def caption(self):
        return str(self.temp) if self.implicit else f"{self.name} · {self.temp}"


@dataclass
class Model:
    title: str
    attrs: dict = field(default_factory=dict)
    equipment: dict = field(default_factory=dict)
    streams: list = field(default_factory=list)
    probes: dict = field(default_factory=dict)
    signals: list = field(default_factory=list)
    zones: list = field(default_factory=list)
    aligns: list = field(default_factory=list)      # [(axis, [equipment], span)]
    stream_flows: dict = field(default_factory=dict)
    computed: dict = field(default_factory=dict)    # equipment -> {flow, residence_time_min}

    # Material connections are fixed after assign_ports, with one stream per port.
    @cached_property
    def incoming(self) -> dict[str, dict[str, Stream]]:
        ports = {name: {} for name in self.equipment}
        for s in self.streams:
            ports[s.target][s.target_port] = s
        return ports

    @cached_property
    def outgoing(self) -> dict[str, dict[str, Stream]]:
        ports = {name: {} for name in self.equipment}
        for s in self.streams:
            ports[s.source][s.source_port] = s
        return ports

    @cached_property
    def probes_by_stream(self) -> dict[str, list[Probe]]:
        grouped = {}
        for probe in self.probes.values():
            grouped.setdefault(probe.stream, []).append(probe)
        return grouped


CONNECTION_ATTRS = {"label": "str", "flow": ("flow", "gasflow"), "recycle": "bool"}
SIGNAL_ATTRS = {"label": "str"}
PROBE_ATTRS = {"label": "str"}
ZONE_ATTRS = {"temp": "temperature"}
PROCESS_ATTRS = {"solvent_bp": "temperature"}
NONNEGATIVE = {"flow", "gasflow", "volume", "pressure", "time", "length", "power",
               "concentration", "mass", "amount"}


class Scope:
    def __init__(self, prefix, env, params=(), explicit_params=()):
        self.prefix, self.env = prefix, env
        self.params = set(params)                  # parameter names of the enclosing unit (empty at root)
        self.explicit_params = set(explicit_params)  # subset of params passed explicitly at the call site
        self.names = {}     # local name -> ("equipment"|"instance"|"stream"|"probe", payload)
        self.devices = []   # full names created in this scope, including nested instances

    def full(self, name):
        return self.prefix + name


class Elaborator:
    def __init__(self, bag: Bag):
        self.bag = bag
        self.lets, self.units = {}, {}
        self.hops, self.probes, self.zone_refs = [], [], []
        self.seen_files = set()
        self.model = None

    # ---- files and constants ----------------------------------------
    def load(self, file: ast.File, base: Path | None, stack=()):
        for inc in file.includes:
            if base is None:
                self.bag.error("E201", "include needs a source file on disk", inc.span)
                continue
            path = (base / inc.raw).resolve()
            if path.suffix.lower() != ".flora":      # never echo arbitrary files in diagnostics
                self.bag.error("E201", f"only .flora files can be included, got {inc.raw!r}", inc.span)
                continue
            if path in stack:
                self.bag.error("E201", f"circular include of {inc.raw!r}", inc.span)
                continue
            if path in self.seen_files:
                continue
            self.seen_files.add(path)
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError) as exc:
                self.bag.error("E201", f"cannot include {inc.raw!r}: {exc}", inc.span)
                continue
            child = ast.Parser(text, str(path), self.bag).parse()
            if child.body is not None:
                self.bag.error("E201", "an included file may not contain a process", child.span)
            self.load(child, path.parent, (*stack, path))
        for name, value, span in file.lets:
            if name in self.lets:
                self.bag.error("E202", f"constant {name!r} is already defined", span)
            self.lets[name] = self.resolve(value, {})
        for unit in file.units:
            if unit.name in self.units:
                self.bag.error("E202", f"unit {unit.name!r} is already defined", unit.span)
            self.units[unit.name] = unit

    def resolve(self, value: ast.Value, env) -> ast.Value:
        raw = value.raw
        if not isinstance(raw, ast.Name):
            return value
        found = env.get(raw.id) or self.lets.get(raw.id)
        if found is None:
            self.bag.error("E203", f"undefined constant or parameter {raw.id!r}", value.span,
                           suggest(raw.id, {*env, *self.lets}))
            return ast.Value(None, value.span)
        return ast.Value(found.raw, value.span)

    def typed_attrs(self, attrs, schema, env, owner):
        result = {}
        for key, value in attrs.items():
            if key not in schema:
                self.bag.warn("W201", f"{owner} has no attribute {key!r}; it is ignored", value.span,
                              suggest(key, schema) or f"allowed: {', '.join(schema)}")
                continue
            raw = self.resolve(value, env).raw
            if raw is None:
                continue
            want = schema[key]
            wanted = want if isinstance(want, tuple) else (want,)
            if isinstance(raw, Quantity):
                got = raw.dimension
                if got in NONNEGATIVE and raw.value < 0:
                    self.bag.error("E204", f"{key} cannot be negative", value.span)
                    continue
                if got == "temperature" and raw.canonical < -273.15:
                    self.bag.error("E204", f"{key} is below absolute zero", value.span)
                    continue
            else:
                got = {str: "str", bool: "bool", int: "int", float: "number"}[type(raw)]
            if got not in wanted:
                self.bag.error("E204", f"{key} must be {' or '.join(wanted)}, got {got}", value.span,
                               "quantities are written with a unit, e.g. 0.5 mL/min" if got in ("int", "number", "str") else "")
                continue
            result[key] = raw
        return result

    # ---- declarations -----------------------------------------------
    def declare(self, scope, name, kind, payload, span):
        if name in scope.names:
            self.bag.error("E202", f"duplicate identifier {scope.full(name)!r}", span)
            return False
        scope.names[name] = (kind, payload)
        return True

    def device(self, scope, node):
        spec = REGISTRY.get(node.kind)
        if spec is None:
            self.bag.error("E205", f"unknown equipment type {node.kind!r}", node.kind_span,
                           suggest(node.kind, REGISTRY))
            return
        full = scope.full(node.name)
        if not self.declare(scope, node.name, "equipment", full, node.span):
            return
        attrs = self.typed_attrs(node.attrs, spec.attrs, scope.env, f"{node.kind} {full}")
        explicit = set()
        for key in attrs:
            raw_arg = node.attrs[key].raw
            if (isinstance(raw_arg, ast.Name) and raw_arg.id in scope.params
                    and raw_arg.id not in scope.explicit_params):
                continue
            explicit.add(key)
        if spec.variadic:
            n = attrs.get(spec.variadic, 2)
            if not 2 <= n <= 5:
                self.bag.error("E206", f"{spec.variadic} must be between 2 and 5", node.span)
                n = 2
            spec = with_ports(spec, n)
        self.model.equipment[full] = Equipment(full, node.kind, spec, attrs, node.span, explicit=explicit)
        scope.devices.append(full)

    def instance(self, scope, node, stack):
        unit = self.units.get(node.unit)
        if unit is None:
            self.bag.error("E207", f"unknown unit {node.unit!r}", node.span, suggest(node.unit, self.units))
            return
        if node.unit in stack:
            self.bag.error("E207", f"unit {node.unit!r} uses itself", node.span)
            return
        params = dict(unit.params)
        for key, value in node.args.items():
            if key not in params:
                self.bag.error("E208", f"unit {node.unit} has no parameter {key!r}", value.span,
                               suggest(key, params))
        env = {}
        explicit_params = set()
        for key, default in unit.params:
            value = node.args.get(key)
            if value is not None:
                env[key] = self.resolve(value, scope.env)
                # `key=other_param` inside a unit template only counts as explicit if other_param was explicit.
                if not (isinstance(value.raw, ast.Name) and value.raw.id in scope.params
                        and value.raw.id not in scope.explicit_params):
                    explicit_params.add(key)
            elif default is not None:
                env[key] = self.resolve(default, env)
            else:
                self.bag.error("E208", f"missing argument {key!r} for unit {node.unit}", node.span)
                env[key] = ast.Value(None, node.span)
        child = Scope(scope.full(node.name) + ".", env, (key for key, _ in unit.params), explicit_params)
        exports = {}
        if not self.declare(scope, node.name, "instance", (exports, child), node.span):
            return
        self.body(child, unit.body, (*stack, node.unit))
        for stmt in unit.body:
            if isinstance(stmt, ast.Export):
                end = self.endpoint(child, stmt.target)
                if end:
                    if stmt.name in exports:
                        self.bag.error("E202", f"port {stmt.name!r} is exported twice", stmt.span)
                    exports[stmt.name] = end
        scope.devices.extend(child.devices)

    def body(self, scope, statements, stack):
        """Declarations first, so connections may refer to anything in the same scope."""
        later = []

        def declare_all(stmts, zone=None):
            for node in stmts:
                before = len(scope.devices)
                if isinstance(node, ast.Device):
                    self.device(scope, node)
                elif isinstance(node, ast.Use):
                    self.instance(scope, node, stack)
                elif isinstance(node, ast.Zone):
                    z = self.zone(scope, node)
                    declare_all(node.body, z)
                elif isinstance(node, ast.Mention):
                    later.append((node, zone))
                else:
                    later.append((node, zone))
                if zone is not None:
                    self.zone_refs.extend((zone, d, node.span) for d in scope.devices[before:])

        declare_all(statements)
        order = {ast.Connect: 0, ast.Probe: 1}
        for node, zone in sorted(later, key=lambda item: order.get(type(item[0]), 2)):
            if isinstance(node, ast.Mention):
                self.mention(scope, node.ref, zone)
            elif isinstance(node, ast.Connect) and node.arrow == "->":
                self.connect(scope, node)
            elif isinstance(node, ast.Probe):
                self.probe(scope, node)
        for node, _ in later:
            if isinstance(node, ast.Connect) and node.arrow == "~>":
                self.signal(scope, node)
            elif isinstance(node, ast.Align):
                self.align(scope, node)

    def zone(self, scope, node):
        attrs = self.typed_attrs(node.attrs, ZONE_ATTRS, scope.env, f"zone {node.name}")
        full = scope.full(node.name)
        if "temp" not in attrs:
            self.bag.error("E209", f"zone {full!r} needs a temperature", node.span, "zone Heat(temp=80 °C) { ... }")
        self.declare(scope, node.name, "zone", full, node.span)
        zone = Zone(full, attrs.get("temp"), [], node.span)
        self.model.zones.append(zone)
        return zone

    def lookup(self, scope, ref):
        entry = scope.names.get(ref.name)
        if entry is None:
            self.bag.error("E210", f"undefined name {scope.full(ref.name)!r}", ref.span,
                           suggest(ref.name, scope.names))
        return entry

    def member(self, scope, ref):
        """Like lookup, but `instance.device` reaches a device or probe inside a unit instance.
        Returns ((kind, payload), leftover port)."""
        entry = self.lookup(scope, ref)
        if entry and entry[0] == "instance" and ref.port:
            inner = entry[1][1].names.get(ref.port)
            if inner and inner[0] in ("equipment", "probe"):
                return inner, None
        return entry, ref.port

    def mention(self, scope, ref, zone):
        entry, port = self.member(scope, ref)
        if not entry:
            return
        kind, payload = entry
        if port or kind not in ("equipment", "instance"):
            self.bag.error("E211", f"{ref} is not equipment and cannot join a zone", ref.span)
            return
        members = [payload] if kind == "equipment" else payload[1].devices
        self.zone_refs.extend((zone, d, ref.span) for d in members)

    def endpoint(self, scope, ref, direction=None):
        """Return (equipment, port | None, span) for a reference, looking through unit exports."""
        entry = self.lookup(scope, ref)
        if not entry:
            return None
        kind, payload = entry
        if kind == "equipment":
            return payload, ref.port, ref.span
        if kind == "instance":
            exports = payload[0]
            if ref.port:
                if ref.port in exports:
                    return (*exports[ref.port][:2], ref.span)
            else:
                usable = []
                for end in exports.values():
                    spec = self.model.equipment[end[0]].spec
                    ports = spec.outputs if direction == "output" else spec.inputs
                    if ports and (end[1] is None or end[1] in ports):
                        usable.append(end)
                if len(usable) == 1:
                    return (*usable[0][:2], ref.span)
            self.bag.error("E212", f"{ref}: no matching exported port on unit instance", ref.span,
                           f"exported ports: {', '.join(exports) or '(none)'}")
            return None
        self.bag.error("E211", f"{ref.name!r} is a {kind}, not equipment", ref.span)
        return None

    def connect(self, scope, node):
        if node.name and not self.declare(scope, node.name, "stream", scope.full(node.name), node.span):
            return
        attrs = self.typed_attrs(node.attrs, CONNECTION_ATTRS, scope.env, "connection")
        for a, b in zip(node.ends, node.ends[1:]):
            src, dst = self.endpoint(scope, a, "output"), self.endpoint(scope, b, "input")
            if src and dst:
                name = scope.full(node.name) if node.name else None
                self.hops.append((name, src, dst, attrs, node.span))

    def probe(self, scope, node):
        if node.kind not in PROBES:
            self.bag.error("E213", f"unknown probe kind {node.kind!r}", node.span,
                           suggest(node.kind, PROBES) or f"allowed: {', '.join(PROBES)}")
            return
        full = scope.full(node.name)
        if not self.declare(scope, node.name, "probe", full, node.span):
            return
        attrs = self.typed_attrs(node.attrs, PROBE_ATTRS, scope.env, f"probe {full}")
        entry, port = self.member(scope, node.target)
        if not entry:
            return
        target = (entry[1], None) if entry[0] == "stream" else None
        if target is None:
            inner = entry[0] == "equipment" and port is None
            end = (entry[1], None, node.target.span) if inner else self.endpoint(scope, node.target, "output")
            if not end:
                return
            target = (None, end)
        self.probes.append((full, node.kind, target, attrs, node.span))

    def signal(self, scope, node):
        attrs = self.typed_attrs(node.attrs, SIGNAL_ATTRS, scope.env, "signal")
        ends = []
        for ref in node.ends:
            entry, port = self.member(scope, ref)
            if entry and (port or entry[0] not in ("equipment", "probe")):
                self.bag.error("E214", f"signals connect probes or equipment, not {ref}", ref.span)
                entry = None
            ends.append(entry[1] if entry else None)
        for a, b in zip(ends, ends[1:]):
            if a and b:
                if b not in self.model.equipment:
                    self.bag.error("E214", "a signal must end at equipment", node.span)
                elif a == b:
                    self.bag.error("E214", "a signal cannot loop back to itself", node.span)
                else:
                    self.model.signals.append(Signal(a, b, attrs, node.span))

    def align(self, scope, node):
        names = []
        for ref in node.refs:
            entry, port = self.member(scope, ref)
            if entry and entry[0] == "equipment" and not port:
                names.append(entry[1])
            elif entry:
                self.bag.error("E215", f"align takes equipment names, not {ref}", ref.span)
        self.model.aligns.append((node.axis, names, node.span))

    # ---- finishing --------------------------------------------------
    def assign_ports(self):
        """Explicit ports are claimed first; omitted ports are then filled in source order."""
        eq, used = self.model.equipment, {}
        ports = [[None, None] for _ in self.hops]
        for explicit in (True, False):
            for i, (name, src, dst, attrs, span) in enumerate(self.hops):
                for side, (device, port, where) in enumerate((src, dst)):
                    if (port is not None) != explicit:
                        continue
                    spec = eq[device].spec
                    allowed = spec.outputs if side == 0 else spec.inputs
                    direction = "output" if side == 0 else "input"
                    if not allowed:
                        self.bag.error("E216", f"{device} ({spec.kind}) has no {direction} port", where)
                        continue
                    if explicit:
                        if port not in allowed:
                            self.bag.error("E216", f"{device}.{port} is not an {direction} port", where,
                                           f"allowed: {', '.join(allowed)}")
                            continue
                    else:
                        if len(allowed) > 1 and not spec.interchangeable:
                            self.bag.error("E217", f"{device} has distinct {direction} ports; name one", where,
                                           " or ".join(f"{device}.{p}" for p in allowed))
                            continue
                        port = next((p for p in allowed if (device, p) not in used), allowed[0])
                    if (device, port) in used:
                        more = "splitter" if side == 0 else "mixer"
                        self.bag.error("E218", f"{device}.{port} is already connected", where,
                                       f"use a {more}, or raise {spec.variadic}=" if spec.variadic else f"use a {more}")
                        continue
                    used[device, port] = True
                    ports[i][side] = port
        taken = {h[0] for h in self.hops if h[0]} | set(eq)
        counter = 0
        for (name, src, dst, attrs, span), (sp, tp) in zip(self.hops, ports):
            if sp is None or tp is None:
                continue
            while not name:
                counter += 1
                if f"s{counter}" not in taken:
                    name = f"s{counter}"
            self.model.streams.append(Stream(name, src[0], sp, dst[0], tp, attrs, span))

    def attach_probes(self):
        streams = {s.name: s for s in self.model.streams}
        for name, kind, (stream, end), attrs, span in self.probes:
            if stream is None:
                device, port, _ = end
                ports = self.model.outgoing[device]
                found = [s for p, s in ports.items() if port is None or p == port]
                if len(found) != 1:
                    self.bag.error("E219", f"probe {name}: {device} has {len(found)} outgoing streams here", span,
                                   "name the port or the stream to probe")
                    continue
                stream = found[0].name
            if stream in streams:
                self.model.probes[name] = Probe(name, kind, stream, attrs, span)

    def finish_zones(self):
        eq = self.model.equipment
        for zone, device, span in self.zone_refs:
            item = eq[device]
            if item.zone == zone.name:
                continue
            if item.zone:
                self.bag.error("E220", f"{device} is in two zones: {item.zone} and {zone.name}", span)
                continue
            item.zone = zone.name
            zone.members.append(device)
        by_name = {z.name: z for z in self.model.zones}
        for item in eq.values():
            temp = item.attrs.get("temp")
            if temp is None:
                continue
            if item.zone:
                zone = by_name[item.zone]
                if zone.temp and abs(zone.temp.canonical - temp.canonical) > 1e-9:
                    self.bag.error("E221", f"{item.name} temp={temp} conflicts with zone {zone.name} at {zone.temp}",
                                   item.span)
            else:
                item.zone = item.name
                self.model.zones.append(Zone(item.name, temp, [item.name], item.span, implicit=True))
        for zone in self.model.zones:
            if not zone.members:
                self.bag.error("E222", f"zone {zone.name!r} is empty", zone.span)

    def run(self, file: ast.File, base: Path | None) -> Model:
        self.load(file, base)
        if file.body is None:
            self.bag.error("E223", "no process block found")
            self.bag.check()
        attrs = self.typed_attrs(file.attrs, PROCESS_ATTRS, {}, "process")
        self.model = Model(file.title, attrs)
        root = Scope("", {})
        self.body(root, file.body, ())
        self.assign_ports()
        self.attach_probes()
        self.finish_zones()
        if not self.model.equipment:
            self.bag.error("E224", "process has no equipment", file.span)
        return self.model
