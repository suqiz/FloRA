"""Process rules (lint) and the flow / residence-time analysis."""
from __future__ import annotations
import math
import re
from .diagnostics import Bag
from .model import Model
from .units import fmt

DEFAULT_BPR_THRESHOLD = 60.0   # °C, used when the process gives no solvent_bp


def components(members, streams):
    """Weakly connected groups of `members`, using only streams between them."""
    near = {m: [] for m in members}
    for s in streams:
        if s.source in near and s.target in near:
            near[s.source].append(s.target)
            near[s.target].append(s.source)
    seen, groups = set(), []
    for root in near:
        if root in seen:
            continue
        group, todo = [], [root]
        while todo:
            node = todo.pop()
            if node not in seen:
                seen.add(node)
                group.append(node)
                todo.extend(near[node])
        groups.append(group)
    return groups


def topological(model: Model, bag: Bag):
    """Order equipment along non-recycle streams; report unmarked cycles."""
    nexts = {n: [] for n in model.equipment}
    for s in model.streams:
        if s.source == s.target:
            bag.error("E301", f"{s.source} is connected to itself", s.span)
        elif not s.attrs.get("recycle"):
            nexts[s.source].append(s)
    order, state, path = [], {}, []
    for root in model.equipment:
        if root in state:
            continue
        state[root] = 1
        path.append(root)
        stack = [iter(nexts[root])]
        while stack:
            s = next(stack[-1], None)
            if s is None:
                stack.pop()
                node = path.pop()
                state[node] = 2
                order.append(node)
            elif state.get(s.target) == 1:
                loop = path[path.index(s.target):] + [s.target]
                bag.error("E302", f"unmarked cycle: {' -> '.join(loop)}", s.span,
                          "mark the returning connection with (recycle=true)")
            elif s.target not in state:
                state[s.target] = 1
                path.append(s.target)
                stack.append(iter(nexts[s.target]))
    return order[::-1]


def upstream_of_bpr(model: Model) -> set[str]:
    """Find all devices with a path to a BPR, including paths through recycle lines."""
    todo = [name for name, item in model.equipment.items() if item.kind == "bpr"]
    seen = set(todo)
    while todo:
        for stream in model.incoming[todo.pop()].values():
            if stream.source not in seen:
                seen.add(stream.source)
                todo.append(stream.source)
    return seen


def topology_rules(model: Model, bag: Bag):
    eq = model.equipment
    for item in eq.values():
        for port in (*item.spec.inputs, *item.spec.outputs):
            if port not in model.incoming[item.name] and port not in model.outgoing[item.name]:
                bag.warn("W301", f"unconnected port {item.name}.{port}", item.span)
    if eq and not any(i.spec.role == "feed" for i in eq.values()):
        bag.warn("W302", "process has no feed (source, gas_source or syringe_feed)")
    if eq and not any(i.spec.role == "sink" for i in eq.values()):
        bag.warn("W303", "process has no collector or waste")
    groups = components(eq, model.streams)
    for group in groups[1:]:
        bag.warn("W304", f"not connected to the rest of the process: {', '.join(group)}", eq[group[0]].span)
    limit = model.attrs.get("solvent_bp")
    threshold = limit.canonical if limit else DEFAULT_BPR_THRESHOLD
    hot_zones = [z for z in model.zones if z.temp and z.temp.canonical >= threshold]
    if not hot_zones:
        return
    upstream = upstream_of_bpr(model)
    for zone in hot_zones:
        for member in zone.members:
            if member not in upstream:
                reason = f"solvent_bp {limit}" if limit else f"{fmt(threshold)} °C (default; set solvent_bp)"
                bag.warn("W305", f"{member} is heated to {zone.temp}, at or above {reason}, "
                                 "with no bpr downstream", zone.span)
                break


def parse_ratio(text, n):
    if not re.fullmatch(r"\s*\d+(\.\d+)?(\s*:\s*\d+(\.\d+)?)*\s*", text):
        return None
    parts = [float(x) for x in text.split(":")]
    return parts if len(parts) == n and 0 < sum(parts) < math.inf else None


def suction_flow(model: Model, feed: str):
    """Look ahead on an unbranched feed line before computing reactor times."""
    node = model.equipment[feed]
    while len(node.spec.outputs) == 1 and model.outgoing[node.name]:
        stream = next(iter(model.outgoing[node.name].values()))
        if stream.attrs.get("recycle") or "flow" in stream.attrs:
            break
        node = model.equipment[stream.target]
        if len(node.spec.inputs) != 1:
            break
        if "flow" in node.attrs:
            return node.attrs["flow"] if node.kind == "pump" else None
    return None


def flows(model: Model, order, bag: Bag):
    """Propagate volumetric flow. A flow is (mL/min or sccm, "flow" | "gasflow") or None."""
    result = model.stream_flows

    def differs(a, b):
        return a[1] != b[1] or abs(a[0] - b[0]) > 1e-6 * max(a[0], b[0], 1e-9)

    def show(f):
        return f"{fmt(f[0])} {'mL/min' if f[1] == 'flow' else 'sccm'}"

    for s in model.streams:           # a recycle stream is needed before its source is visited
        if s.attrs.get("recycle"):
            seed = s.attrs.get("flow") or model.equipment[s.source].attrs.get("flow")
            if seed:
                result[s.name] = (seed.canonical, seed.dimension)
            else:
                bag.warn("W308", f"flows downstream of recycle {s.name} are unknown; "
                                 f"set flow= on it or on {s.source}", s.span)

    biphasic = set()                  # streams downstream of a gas-liquid junction
    for name in order:
        item = model.equipment[name]
        incoming = model.incoming[name].values()
        outgoing = model.outgoing[name].values()
        ins = [result.get(s.name) for s in incoming]
        complete = ins and all(ins) and len(ins) == len(item.spec.inputs)
        phases = {f[1] for f in ins if f}
        total = (sum(f[0] for f in ins), ins[0][1]) if complete and len(phases) == 1 else None
        if total and not math.isfinite(total[0]):
            bag.error("E304", f"{name}: combined flow is out of range", item.span)
            total = None
        mixed = len(phases) > 1 or any(s.name in biphasic for s in incoming)
        if mixed and item.kind != "separator":
            biphasic.update(s.name for s in outgoing)
        declared = item.attrs.get("flow")
        if declared is None and item.spec.role == "feed":
            declared = suction_flow(model, name)
        declared = (declared.canonical, declared.dimension) if declared else None
        if declared and total and differs(declared, total):
            bag.warn("W306", f"{name} is set to {show(declared)} but receives {show(total)}", item.span)
        out = declared or total
        info = model.computed.setdefault(name, {})
        if total or out:
            info["flow"] = total or out
        volume = item.attrs.get("volume")
        if item.spec.role == "reactor" and volume:
            if mixed:
                bag.warn("W307", f"{name}: residence time not computed for gas-liquid flow "
                                 "(it depends on pressure and temperature)", item.span)
            elif total and total[1] == "flow" and total[0] > 0:
                tau = volume.canonical / total[0]
                if math.isfinite(tau):
                    info["residence_time_min"] = tau
                else:
                    bag.error("E304", f"{name}: residence time is out of range", item.span)
        ratio = item.attrs.get("ratio")
        parts = parse_ratio(ratio, len(item.spec.outputs)) if ratio is not None else None
        if ratio is not None and parts is None:
            bag.error("E303", f"{name}: ratio must have {len(item.spec.outputs)} parts such as \"3:1\"", item.span)
        for s in outgoing:
            value = out
            if item.kind == "splitter":
                value = None
                if parts and total:
                    share = parts[item.spec.outputs.index(s.source_port)] / sum(parts)
                    value = (total[0] * share, total[1])
            elif item.kind == "separator":
                value = None
            elif item.kind == "switch_valve":
                selected = item.attrs.get("position")
                if selected not in item.spec.outputs:
                    value = None
                elif selected != s.source_port and total:
                    value = (0.0, total[1])
            stated = s.attrs.get("flow")
            if stated:
                stated = (stated.canonical, stated.dimension)
                if value and differs(value, stated):
                    bag.warn("W306", f"stream {s.name} states {show(stated)} but {show(value)} is computed", s.span)
                value = stated
            result[s.name] = value


def check(model: Model, bag: Bag):
    order = topological(model, bag)
    if bag.errors:
        return
    topology_rules(model, bag)
    flows(model, order, bag)
