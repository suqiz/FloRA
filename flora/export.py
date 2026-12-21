"""Non-graphical outputs: stable JSON IR, equipment list (CSV) and a text report."""
from __future__ import annotations
import csv
import io
import json
from .model import Model
from .units import Quantity, fmt

SCHEMA = "flora-ir/1"


def _plain(attrs):
    return {k: ({"value": v.value, "unit": v.unit, "text": str(v)} if isinstance(v, Quantity) else v)
            for k, v in attrs.items()}


def _flow(flow):
    if not flow:
        return None
    return {"value": flow[0], "unit": "mL/min" if flow[1] == "flow" else "sccm"}


def to_json(model: Model) -> str:
    data = {
        "schema": SCHEMA,
        "title": model.title,
        "attributes": _plain(model.attrs),
        "equipment": [{"name": e.name, "type": e.kind, "zone": e.zone,
                       "inputs": list(e.spec.inputs), "outputs": list(e.spec.outputs),
                       "attributes": _plain(e.attrs),
                       "residence_time_min": model.computed.get(e.name, {}).get("residence_time_min")}
                      for e in model.equipment.values()],
        "streams": [{"name": s.name, "from": {"equipment": s.source, "port": s.source_port},
                     "to": {"equipment": s.target, "port": s.target_port},
                     "attributes": _plain(s.attrs), "flow": _flow(model.stream_flows.get(s.name))}
                    for s in model.streams],
        "zones": [{"name": z.name, "temperature_C": z.temp.canonical if z.temp else None, "members": z.members}
                  for z in model.zones],
        "probes": [{"name": p.name, "kind": p.kind, "stream": p.stream} for p in model.probes.values()],
        "signals": [{"from": s.source, "to": s.target, "attributes": _plain(s.attrs)} for s in model.signals],
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _describe(attrs):
    return "; ".join(f"{k}={v}" for k, v in attrs.items() if k not in ("label", "note"))


def _cell(text):
    """Stop spreadsheet programs from treating a label as a formula."""
    return "'" + text if str(text).startswith(("=", "+", "-", "@")) else text


def to_bom(model: Model) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["name", "type", "label", "zone", "parameters", "note"])
    zones = {z.name: z for z in model.zones}
    rows = [(e.name, e.kind, e.attrs.get("label", ""), zones[e.zone].caption if e.zone else "",
             _describe(e.attrs), e.attrs.get("note", "")) for e in model.equipment.values()]
    rows += [(p.name, f"probe:{p.kind}", p.attrs.get("label", ""), "", f"on={p.stream}", "")
             for p in model.probes.values()]
    writer.writerows([_cell(c) for c in row] for row in rows)
    return out.getvalue()


def to_report(model: Model) -> str:
    out = [model.title, "", "Streams"]
    for s in model.streams:
        flow = _flow(model.stream_flows.get(s.name))
        shown = f"{fmt(flow['value'])} {flow['unit']}" if flow else "flow unknown"
        out.append(f"  {s.name}: {s.source}.{s.source_port} -> {s.target}.{s.target_port}  [{shown}]")
    out += ["", "Residence times"]
    total, rows = 0.0, []
    for name, info in model.computed.items():
        tau = info.get("residence_time_min")
        if tau is not None:
            total += tau
            rows.append(f"  {name}: {fmt(tau)} min")
    out += rows + ([f"  sum over listed reactors: {fmt(total)} min"] if len(rows) > 1 else [])
    if not rows:
        out.append("  none computable (needs reactor volume and a known liquid flow)")
    if model.zones:
        out += ["", "Temperature zones"]
        out += [f"  {z.caption}: {', '.join(z.members)}" for z in model.zones]
    return "\n".join(out) + "\n"
