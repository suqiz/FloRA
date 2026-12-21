"""Card renderer: Graphviz does both placement and edge routing."""
from __future__ import annotations
import json

from .geometry import (INK, PIPE, MUTED, ZONE_INK, ZONE_LINE, ZONE_FILL, FONT, display_width, esc,
                       txt, title_of, sublines, stream_label, port_slots)

COMPASS = {1: ("{}",), 2: ("n{}", "s{}"), 3: ("n{}", "{}", "s{}")}


def q(s):
    return json.dumps(str(s), ensure_ascii=False)


def compass(item, port, slots):
    output = port in item.spec.outputs
    ports = item.spec.outputs if output else item.spec.inputs
    side = "e" if output else "w"
    patterns = COMPASS.get(len(ports))
    return patterns[ports.index(slots.get((item.name, port), port))].format(side) if patterns else side


def stream_text(model, s):
    marks = " ".join(f"[{p.kind} {p.name}]" for p in model.probes_by_stream.get(s.name, ()))
    return " ".join(x for x in (stream_label(s), marks) if x)


def to_dot(model, slots=None):
    slots = slots or {}
    out = ["digraph FloRA {",
           '  graph [rankdir=LR, splines=spline, nodesep=0.6, ranksep=0.9, fontname="sans-serif"];',
           '  node [shape=box, style="rounded", fixedsize=true, fontname="sans-serif", fontsize=11];',
           '  edge [color="#3E586E", arrowsize=0.75, fontname="sans-serif", fontsize=10];']
    for name, item in model.equipment.items():
        lines = sublines(model, item)
        width = max([114, 20 + display_width(title_of(item)) * 12.5] + [20 + display_width(s) * 10.5 for s in lines])
        label = q("\n".join([title_of(item), *lines]))
        out.append(f"  {q(name)} [width={width / 72:.3f}, height={1.1 + 0.17 * max(0, len(lines) - 1):.2f}, "
                   f"label={label}];")
    for i, zone in enumerate(model.zones):
        out.append(f'  subgraph cluster_zone_{i} {{ graph [margin=12, style="rounded,dashed", color="#b45422", '
                   f'fontsize=13, labelloc=t, label={q(zone.caption)}]; '
                   + " ".join(q(m) + ";" for m in zone.members) + " }")
    for axis, names, _ in model.aligns:
        if axis == "column":
            out.append("  { rank=same; " + " ".join(q(n) + ";" for n in names) + " }")
    for s in model.streams:
        a = q(s.source) + ":" + compass(model.equipment[s.source], s.source_port, slots)
        b = q(s.target) + ":" + compass(model.equipment[s.target], s.target_port, slots)
        extra = ", constraint=false" if s.attrs.get("recycle") else ""
        out.append(f"  {a} -> {b} [id={q(s.name)}, label={q(stream_text(model, s))}{extra}];")
    by_name = {s.name: s for s in model.streams}
    for i, signal in enumerate(model.signals):
        probe = model.probes.get(signal.source)
        source = by_name[probe.stream].source if probe else signal.source
        label = " ".join(x for x in (probe.name if probe else "", signal.attrs.get("label", "")) if x)
        out.append(f'  {q(source)} -> {q(signal.target)} [id="signal{i}", style=dashed, constraint=false, '
                   f'color="#687983", label={q(label)}];')
    return "\n".join(out + ["}"]) + "\n"


def render(model, layout, bag, show_title=False):
    for axis, _, span in model.aligns:
        if axis == "row":
            bag.warn("W403", "'align row' is only applied by the publication style", span)
    graph = layout(to_dot(model))
    positions = {o["name"]: (float(o["pos"].split(",")[0]), -float(o["pos"].split(",")[1]))
                 for o in graph["objects"] if "pos" in o}
    slots = port_slots(model, positions)
    if slots:
        graph = layout(to_dot(model, slots))

    x0, y0, x1, y1 = map(float, graph["bb"].split(","))
    pad, heading = 30, 60 if show_title else 0
    width = max(x1 - x0 + 2 * pad, display_width(model.title) * 23 + 2 * pad if show_title else 0, 280)
    height = y1 - y0 + 2 * pad + heading

    def xy(point):
        return float(point[0]) - x0 + pad, y1 - float(point[1]) + pad + heading

    def pointstr(point):
        x, y = xy(point)
        return f"{x:.2f},{y:.2f}"

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.2f} {height:.2f}" width="{width:.2f}" '
           f'height="{height:.2f}" role="img" aria-label="{esc(model.title)}">',
           f'<title>{esc(model.title)}</title>', '<rect width="100%" height="100%" fill="#fff"/>',
           f'<g font-family="{FONT}">']
    if show_title:
        out.append(txt(pad, 38, model.title, 22, "start", "700"))
    for obj in graph["objects"]:
        if obj["name"].startswith("cluster_zone_") and "bb" in obj:
            zone = model.zones[int(obj["name"].rsplit("_", 1)[1])]
            l, b, r, t = obj["bb"].split(",")
            (left, top), (right, bottom) = xy((l, t)), xy((r, b))
            out.append(f'<rect x="{left:.2f}" y="{top:.2f}" width="{right - left:.2f}" height="{bottom - top:.2f}" '
                       f'rx="9" fill="{ZONE_FILL}" stroke="{ZONE_LINE}" stroke-dasharray="5 4"/>')
            out.append(txt((left + right) / 2, top + 16, zone.caption, 12, weight="600", color=ZONE_INK))
    for edge in graph.get("edges", []):
        signal = edge["id"].startswith("signal") and edge.get("style") == "dashed"
        color = MUTED if signal else PIPE
        dash = ' stroke-dasharray="3 3"' if signal else ""
        ident = "" if signal else f' id="stream-{esc(edge["id"])}"'
        out.append(f"<g{ident}>")
        for op in edge.get("_draw_", []):
            if op.get("op") == "b":
                pts = op["points"]
                d = "M " + pointstr(pts[0]) + " " + " ".join(
                    "C " + " ".join(pointstr(p) for p in pts[i:i + 3]) for i in range(1, len(pts), 3))
                out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.6"{dash}/>')
        for op in edge.get("_hdraw_", []):
            if op.get("op") in ("P", "p"):
                out.append(f'<polygon points="{" ".join(pointstr(p) for p in op["points"])}" fill="{color}"/>')
        if edge.get("label") and "lp" in edge:
            x, y = xy(edge["lp"].split(","))
            out.append(txt(x, y + 3.2, edge["label"], 10, color=MUTED))
        out.append("</g>")
    for obj in graph["objects"]:
        item = model.equipment.get(obj.get("name"))
        if item is None:
            continue
        lines = sublines(model, item)
        x, y = xy(obj["pos"].split(","))
        w, h = float(obj["width"]) * 72, float(obj["height"]) * 72
        ink, bg = item.spec.colors
        top = y - h / 2
        out.append(f'<g id="equipment-{esc(item.name)}" data-kind="{item.kind}">'
                   f'<rect x="{x - w / 2:.2f}" y="{top:.2f}" width="{w:.2f}" height="{h:.2f}" rx="5" fill="{bg}" '
                   f'stroke="{ink}" stroke-width="1.2"/>'
                   f'<g transform="translate({x:.2f} {top + 29:.2f})" fill="none" stroke="{ink}" color="{ink}" '
                   f'stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8">{item.spec.icon}</g>')
        out.append(txt(x, top + 61, title_of(item), 12, weight="600", color=ink))
        out += [txt(x, top + 73 + 12 * i, line, 10, color=MUTED) for i, line in enumerate(lines)]
        out.append("</g>")
    return "\n".join(out + ["</g>", "</svg>"]) + "\n"
