"""Publication renderer: Graphviz places equipment, an orthogonal router draws the pipes.

Visual reference: ITC ChemDraw Templates, Richard Ingham and Benjamin Deadman (2014),
CC BY 4.0, https://github.com/itc/chemdraw-templates. No template artwork is copied."""
from __future__ import annotations
import json
import math
from dataclasses import dataclass, field

from ..checks import components
from ..registry import PROBES, port_offset
from .geometry import (G, DIRS, INK, PIPE, MUTED, ZONE_INK, ZONE_LINE, ZONE_FILL, FONT, display_width,
                       esc, route, simplify, path_data, txt, label_box, title_of, sublines,
                       stream_label, port_slots)

RECYCLE = "#008576"
SIGNAL = "#6954a7"


def q(s):
    return json.dumps(str(s), ensure_ascii=False)


@dataclass
class Node:
    item: object
    x: int
    y: int
    half: int
    lines: list
    slots: dict = field(default_factory=dict)
    junction_ports: dict | None = None   # tee logical port -> grid (dx, 0) on the horizontal junction line
    junction_escape: dict | None = None  # tee logical port -> "left"/"right"/"up"/"down" approach direction
    label_dx: float = 0              # horizontal shift of caption to keep clear of downward branch pipes
    caption_right: int = 0           # shifted caption extent in cells, independent of port clearance
    reversed_flow: bool = False

    def offset(self, port):
        if self.junction_ports and port in self.junction_ports:
            return self.junction_ports[port]
        dx, dy = port_offset(self.item.spec, self.slots.get(port, port))
        return (-dx if self.reversed_flow else dx), dy

    def port(self, name):
        dx, dy = self.offset(name)
        return self.x + dx, self.y + dy

    def escape(self, name):
        if self.junction_escape and name in self.junction_escape:
            side = self.junction_escape[name]
            dx = self.junction_ports[name][0]
            if side == "up":
                return self.x + dx, self.y - 7
            if side == "down":
                return self.x + dx, self.y + self.depth + 2
            if side == "right":
                return self.x + self.half + 1, self.y
            return self.x - self.half - 1, self.y
        dx, dy = self.offset(name)
        return self.x + (self.half + 1) * (1 if dx > 0 else -1), self.y + dy

    @property
    def depth(self):
        return 6 + 2 * len(self.lines)


def halfwidth(item, lines):
    widest = max([display_width(title_of(item)) * 14] + [display_width(s) * 12 for s in lines])
    return max(7, math.ceil(widest / 2 / G) + 1)


def dot_input(model, halves):
    out = ['digraph G {', ' graph [rankdir=LR, nodesep=0.4, ranksep=0.65, outputorder=edgesfirst];',
           ' node [shape=box, fixedsize=true, label="", height=1.9];']
    out += [f" {q(name)} [width={half * 2 * G / 72:.3f}];" for name, half in halves.items()]
    for i, zone in enumerate(model.zones):
        out.append(f" subgraph cluster_zone_{i} {{ graph [margin=12]; label=\"\"; "
                   + " ".join(q(m) + ";" for m in zone.members) + " }")
    for axis, names, _ in model.aligns:
        if axis == "column":
            out.append(" { rank=same; " + " ".join(q(n) + ";" for n in names) + " }")
    for s in model.streams:
        attrs = []
        label = stream_label(s)
        probes = model.probes_by_stream.get(s.name, ())
        probe_width = sum(44 + 11 * display_width(p.attrs.get("label", "")) for p in probes)
        width = max(display_width(label) * 12 + 24 if label else 0, probe_width)
        if width:
            attrs.append(f'label=<<TABLE BORDER="0" WIDTH="{math.ceil(width)}"><TR><TD> </TD></TR></TABLE>>')
        if s.attrs.get("recycle"):
            attrs.append("constraint=false")
        elif len(model.equipment[s.source].spec.outputs) == len(model.equipment[s.target].spec.inputs) == 1:
            attrs.append("weight=5")
        out.append(f" {q(s.source)} -> {q(s.target)}" + (f" [{', '.join(attrs)}]" if attrs else "") + ";")
    return "\n".join(out + ["}"])


def clash(a, b):
    upper, lower = sorted((a, b), key=lambda n: n.y)
    return abs(a.x - b.x) < a.half + b.half + 1 and lower.y - upper.y < upper.depth + 6


def apply_aligns(model, nodes, bag):
    """Move aligned equipment, then push everything else out of the way."""
    before = {name: n.y for name, n in nodes.items()}
    pinned = []
    for axis, names, _ in model.aligns:
        key = "y" if axis == "row" else "x"
        for name in names[1:]:
            setattr(nodes[name], key, getattr(nodes[names[0]], key))
        pinned += [n for n in names if n not in pinned]
    for i, a in enumerate(pinned):
        for b in pinned[i + 1:]:
            if clash(nodes[a], nodes[b]):
                bag.error("E401", f"align makes {a} and {b} overlap", model.aligns[0][2],
                          "remove or change one of the align statements")
    bag.check()
    placed = list(pinned)
    for name in sorted(set(nodes) - set(pinned), key=lambda n: (before[n], n)):
        node, step = nodes[name], 0
        while True:
            other = next((p for p in placed if clash(node, nodes[p])), None)
            if other is None:
                break
            step = step or (1 if before[name] >= before[other] else -1)
            node.y += step
        placed.append(name)


def refine_layout(model, nodes):
    """Straighten serial stages and fold simple pumped returns around their process train."""
    pinned = {name for _, names, _ in model.aligns for name in names}
    for stream in model.streams:
        pump, mixer = nodes[stream.source], nodes[stream.target]
        if not stream.attrs.get("recycle") or pump.item.kind != "pump" or mixer.item.kind != "mixer":
            continue
        inlet = model.incoming[stream.source].get("in")
        if not inlet or inlet.attrs.get("recycle") or stream.source in pinned or pump.item.zone:
            continue
        splitter = nodes[inlet.source]
        if splitter.item.kind != "splitter" or splitter.x - mixer.x < 2 * (pump.half + 5):
            continue
        # Prefer a lower return. If a side feed blocks a riser, try the upper side.
        train = [n for n in nodes.values() if n is not pump
                 and n.x + n.half >= mixer.x and n.x - n.half <= splitter.x]
        for side in (1, -1):
            if any(abs(n.x - end.x) <= n.half + 1 and (n.y - end.y) * side > 0
                   for end in (mixer, splitter) for n in train):
                continue
            pump.x = (mixer.x + splitter.x) // 2
            pump.y = (max(n.y + n.depth for n in train) + 11 if side > 0
                      else min(n.y for n in train) - pump.depth - 12)
            pump.reversed_flow = True
            break

    # Follow the direction of flow. At joins, continue the upstream reactor
    # line. Keep symmetric feeds and parallel reactor branches on their rows.
    for n in sorted(nodes.values(), key=lambda node: node.x):
        name = n.item.name
        if name in pinned or n.reversed_flow:
            continue
        parents = [nodes[s.source] for s in model.incoming[name].values() if not s.attrs.get("recycle")]
        if len(parents) > 1:
            parents = [p for p in parents if p.item.spec.role == "reactor"]
        if len(parents) != 1:
            continue
        parent = parents[0]
        if len(parent.item.spec.outputs) > 1:
            branches = model.outgoing[parent.item.name].values()
            if not any(nodes[s.target].reversed_flow or s.attrs.get("recycle") for s in branches):
                continue
        if parent.x >= n.x or n.y == parent.y:
            continue
        old_y, n.y = n.y, parent.y
        if any(other is not n and clash(n, other) for other in nodes.values()):
            n.y = old_y


def arrangement(model, layout, bag):
    lines = {n: sublines(model, i) for n, i in model.equipment.items()}
    halves = {n: halfwidth(i, lines[n]) for n, i in model.equipment.items()}
    graph = layout(dot_input(model, halves))
    top = float(graph["bb"].split(",")[3])
    placed = {o["name"]: o for o in graph["objects"]}
    nodes = {}
    for name, item in model.equipment.items():
        px, py = map(float, placed[name]["pos"].split(","))
        nodes[name] = Node(item, round(px / G), round((top - py) / G), halves[name], lines[name])
    if model.aligns:
        apply_aligns(model, nodes, bag)
    refine_layout(model, nodes)
    for (name, port), slot in port_slots(model, {k: (n.x, n.y) for k, n in nodes.items()}).items():
        nodes[name].slots[port] = slot
    assign_junctions(model, nodes)
    return nodes


def flow_arrow(points):
    """Arrowhead in the middle of the longest segment, so the direction of a recycle line is visible."""
    px = []
    for x, y in points:                            # routes are grid cells: merge straight runs
        p = (x * G, y * G)
        if len(px) > 1 and (px[-1][0] - px[-2][0]) * (p[1] - px[-1][1]) == (px[-1][1] - px[-2][1]) * (p[0] - px[-1][0]):
            px[-1] = p
        else:
            px.append(p)
    (x1, y1), (x2, y2) = max(zip(px, px[1:]), key=lambda s: math.dist(*s))
    length = math.dist((x1, y1), (x2, y2))
    if not length:
        return ""
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    corners = [(mx + 4 * ux, my + 4 * uy), (mx - 4 * ux - 3.5 * uy, my - 4 * uy + 3.5 * ux),
               (mx - 4 * ux + 3.5 * uy, my - 4 * uy - 3.5 * ux)]
    return f'<polygon points="{" ".join(f"{x:g},{y:g}" for x, y in corners)}" fill="{RECYCLE}"/>'


def direct_return(s, nodes):
    return (s.attrs.get("recycle") and nodes[s.source].item.kind == "splitter"
            and nodes[s.target].item.kind == "mixer" and nodes[s.source].x > nodes[s.target].x)


def assign_junctions(model, nodes):
    """Mixers and splitters have no fitting glyph: their material streams meet orthogonally at a
    junction on one horizontal line, marked by dots and the label below.
    A port whose peer is on the same row runs straight through horizontally; every other feed
    enters vertically from its own side (above -> straight down, below -> straight up), so a
    stacked feed never drops early and then jogs sideways just before the junction."""
    for name, item in model.equipment.items():
        if item.kind not in ("mixer", "splitter"):
            continue
        n = nodes[name]
        mixing = item.kind == "mixer"
        branch_ports = item.spec.inputs if mixing else item.spec.outputs
        n.junction_ports, n.junction_escape = {}, {}
        branches = model.incoming[name] if mixing else model.outgoing[name]
        trunk = model.outgoing[name] if mixing else model.incoming[name]
        peer_y = {p: nodes[branches[p].source if mixing else branches[p].target].y
                  for p in branch_ports if p in branches}
        # A direct return leaves and re-enters below the main line, even when
        # Graphviz placed both junctions on the same row.
        for p, s in branches.items():
            if direct_return(s, nodes):
                peer_y[p] = n.y + 1
        trunk_dir = "right" if mixing else "left"
        for p in trunk:
            n.junction_ports[p] = (0, 0)
            n.junction_escape[p] = trunk_dir
        same_row = next((p for p, y in peer_y.items() if y == n.y), None)
        if same_row:
            n.junction_ports[same_row] = (0, 0)
            n.junction_escape[same_row] = "left" if mixing else "right"
        down_xs = []
        for side in ("up", "down"):
            ports = [p for p in peer_y if p != same_row and (peer_y[p] > n.y) == (side == "down")]
            # Nest short branches inside long ones, independent of declaration order.
            def branch_order(port):
                s = branches[port]
                peer = nodes[s.source if mixing else s.target]
                opposite = peer.x > n.x if mixing else peer.x < n.x
                distance = abs(peer.y - n.y)
                return opposite, -distance if opposite else distance

            ports.sort(key=branch_order)
            for i, p in enumerate(ports):
                dx = (2 * i - 2 * (len(ports) // 2)) * (1 if mixing else -1)
                n.junction_ports[p] = (dx, 0)
                n.junction_escape[p] = side
                if side == "down":
                    down_xs.append(dx)
        n.label_dx = max(down_xs) * G + 12 if down_xs else 0
        if down_xs:
            widest = max([display_width(title_of(item)) * 14] + [display_width(s) * 12 for s in n.lines])
            n.caption_right = math.ceil((n.label_dx + widest) / G) + 1


def zone_frames(model, nodes, bag):
    """One frame per zone; split into connected parts if a single box would swallow outsiders."""
    frames = []

    def box(members):
        group = [nodes[m] for m in members]
        return (min(n.x - n.half for n in group) * G - 6,
                min(n.y for n in group) * G - 72,
                max(n.x + n.half for n in group) * G + 6,
                max(n.y * G + 63 + 16 * len(n.lines) for n in group))

    def outsiders(members, frame):
        l, t, r, b = frame
        return [n for n, node in nodes.items()
                if n not in members and l < node.x * G < r and t < node.y * G < b]

    for zone in model.zones:
        members = set(zone.members)
        parts = [zone.members]
        if outsiders(members, box(zone.members)):
            parts = components(zone.members, model.streams)
        for part in parts:
            l, t, r, b = box(part)
            extra = max(0, (display_width(zone.caption) * 14 + 30 - (r - l)) / 2)
            frame = (l - extra, t, r + extra, b)
            inside = outsiders(members, frame)
            if inside:
                bag.warn("W401", f"zone frame {zone.name!r} also encloses {', '.join(inside)}", zone.span)
            frames.append((members, zone.caption, *frame))
    return frames


def direct_orthogonal(start, goal, blocked, used, horizontal_first=True):
    """One-corner orthogonal path between two points when unobstructed.
    A mixer branch feed prefers horizontal-first (along its own row, then straight into the
    junction); a splitter branch outlet prefers vertical-first (straight off the junction)."""
    order = [(goal[0], start[1]), (start[0], goal[1])]
    if not horizontal_first:
        order.reverse()
    corners = [None] if start[0] == goal[0] or start[1] == goal[1] else order
    for corner in corners:
        pts = [start] + ([corner] if corner is not None else []) + [goal]
        cells, ok = [start], True
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            dx = (x2 > x1) - (x2 < x1)
            dy = (y2 > y1) - (y2 < y1)
            x, y = x1, y1
            while (x, y) != (x2, y2):
                x, y = x + dx, y + dy
                if (x, y) != goal and ((x, y) in blocked or (x, y) in used):
                    ok = False
                    break
                cells.append((x, y))
            if not ok:
                break
        if ok:
            return cells
    return None


def route_streams(model, nodes, blocked, zones, bag):
    # Route the forward process first, so a return does not occupy its path.
    order = sorted(model.streams, key=lambda s: bool(s.attrs.get("recycle") or nodes[s.target].reversed_flow))
    for attempt in range(6):
        margin = 5 + 6 * attempt
        bounds = (min(n.x - n.half for n in nodes.values()) - margin,
                  min(n.y - 6 for n in nodes.values()) - margin,
                  max(n.x + n.half for n in nodes.values()) + margin,
                  max(n.y + n.depth for n in nodes.values()) + margin)
        used, routes = set(), {}
        for s in order:
            a, b = nodes[s.source], nodes[s.target]
            start, goal = a.escape(s.source_port), b.escape(s.target_port)
            # Vertical tee branches route directly from/to the junction dot along a straight
            # corridor: mixer branches must enter vertically (goal_dir), splitter branches
            # must leave vertically (start_dir). No early drop and sideways jog near the tee.
            open_cells, goal_dir, start_dir = set(), None, None
            side = (b.junction_escape or {}).get(s.target_port)
            if side in ("up", "down"):
                goal = b.port(s.target_port)
                gx = goal[0]
                if side == "up":
                    open_cells |= {(gx, y) for y in range(b.y - 8, b.y + 1)}
                    goal_dir = 1  # DIRS index of (0, 1): moving down into the junction
                else:
                    open_cells |= {(gx, y) for y in range(b.y, b.y + b.depth + 3)}
                    goal_dir = 3  # DIRS index of (0, -1): moving up into the junction
            side = (a.junction_escape or {}).get(s.source_port)
            if side in ("up", "down"):
                start = a.port(s.source_port)
                gx = start[0]
                if side == "up":
                    open_cells |= {(gx, y) for y in range(a.y - 8, a.y + 1)}
                    start_dir = 3  # DIRS index of (0, -1): leaving the junction upward
                else:
                    open_cells |= {(gx, y) for y in range(a.y, a.y + a.depth + 3)}
                    start_dir = 1  # DIRS index of (0, 1): leaving the junction downward
            # Pipes that neither start nor end in a zone stay out of its frame, if possible.
            foreign = set()
            for members, cells in zones:
                if s.source not in members and s.target not in members:
                    foreign |= cells
            # Most streams need no exceptions. Share the grid instead of copying
            # every equipment footprint for each short pipe.
            blocked_route = blocked
            if foreign or open_cells or start in blocked or goal in blocked:
                blocked_route = blocked.union(foreign)
                blocked_route.difference_update(open_cells, (start, goal))
            middle = None
            if direct_return(s, nodes):
                floor = max(n.y + n.depth for n in nodes.values()
                            if n.x + n.half >= b.x and n.x - n.half <= a.x)
                for y in range(floor + 5, bounds[3] + 1, 3):
                    corner = (goal[0], y)
                    first = direct_orthogonal(start, corner, blocked_route, used, horizontal_first=False)
                    last = direct_orthogonal(corner, goal, blocked_route, used)
                    if first and last and corner not in blocked_route and corner not in used:
                        middle = first + last[1:]
                        break
            elif a.junction_ports or b.junction_ports or (start[1] == goal[1] and start[0] < goal[0]):
                middle = direct_orthogonal(start, goal, blocked_route, used, horizontal_first=start_dir is None)
                if middle and len(middle) > 1:
                    for i, j, direction in ((0, 1, start_dir), (-2, -1, goal_dir)):
                        if direction is not None and tuple(v - u for u, v in zip(middle[i], middle[j])) != DIRS[direction]:
                            middle = None
                            break
            if middle is None:
                middle = route(start, goal, blocked_route, used, bounds, goal_dir=goal_dir, start_dir=start_dir)
            if middle is None and (goal_dir is not None or start_dir is not None):
                middle = route(start, goal, blocked_route, used, bounds)
            if middle is None and foreign:
                middle = route(start, goal, (blocked - open_cells) - {start, goal}, used, bounds,
                               goal_dir=goal_dir, start_dir=start_dir)
            if middle is None and foreign:
                middle = route(start, goal, (blocked - open_cells) - {start, goal}, used, bounds)
            if middle is None:
                order.remove(s)
                order.insert(0, s)          # give the failed stream first pick next time
                break
            points = [a.port(s.source_port), *middle, b.port(s.target_port)]
            used.update(points)
            routes[s.name] = (points, middle)
        else:
            return {s.name: routes[s.name] for s in model.streams}, used, bounds
    bag.error("E402", f"could not route stream {order[0].name}", order[0].span,
              "try removing align statements or use --style cards")
    bag.check()


def place_probes(model, routes):
    """Return {probe: (pipe_x, pipe_y, centre_x, centre_y, side)} in points."""
    placed = {}
    for s in model.streams:
        probes = model.probes_by_stream.get(s.name)
        if not probes:
            continue
        turns = simplify(routes[s.name][1])
        flat = [(abs(b[0] - a[0]), a, b) for a, b in zip(turns, turns[1:]) if a[1] == b[1]]
        side = -1        # probes and signal lines stay above the pipe; stream labels go below
        for i, probe in enumerate(probes, 1):
            if flat:
                _, a, b = max(flat)
                x = round(a[0] + (b[0] - a[0]) * i / (len(probes) + 1)) * G
                y = a[1] * G
                placed[probe.name] = (x, y, x, y + side * 24, side)
            else:
                mx, my = turns[len(turns) // 2]
                y = (my + 4 * (i - 1)) * G
                placed[probe.name] = (mx * G, y, mx * G + 24, y, 0)
    return placed


def route_signals(model, nodes, probes, blocked, used, bounds, bag):
    paths = []
    used = set(used)

    def corridor(n):
        return {(n.x, y) for y in range(n.y - 8, n.y - n.item.spec.top + 1)}

    for signal in model.signals:
        target = nodes[signal.target]
        open_cells = corridor(target)
        if signal.source in probes:
            _, _, cx, cy, side = probes[signal.source]
            if side:
                first = (cx, cy + side * 12)
                start = (cx // G, cy // G + side * 2)
                start_dir = 1 if side > 0 else 3      # leave along the probe's vertical outward normal
            else:
                first, start, start_dir = (cx + 12, cy), (cx // G + 2, cy // G), 0
        else:
            src = nodes[signal.source]
            open_cells |= corridor(src)
            first = (src.x * G, (src.y - src.item.spec.top) * G)
            start = (src.x, src.y - src.item.spec.top - 1)
            start_dir = 3                          # equipment sources leave upward
        dx, dy = DIRS[start_dir]
        open_cells |= {start, (start[0] + dx, start[1] + dy)}
        goal = (target.x, target.y - target.item.spec.top - 1)
        obstacles = blocked - open_cells - {start, goal}
        # Enter from directly above and descend into the glyph top: goal_dir=1 (down).
        # Lower used_penalty than pipes: crossing another signal is cheaper than detouring around it,
        # while overlapping several cells of an existing track is still discouraged.
        middle = route(start, goal, obstacles, used, bounds, goal_dir=1, start_dir=start_dir, used_penalty=5)
        if middle is None:
            middle = route(start, goal, obstacles, used, bounds, goal_dir=1, used_penalty=5)
        if middle is None:
            middle = route(start, goal, obstacles, used, bounds, used_penalty=5)
        if middle is None:
            bag.warn("W402", f"signal {signal.source} ~> {signal.target} could not be routed", signal.span)
            continue
        used.update(middle)
        last = (target.x * G, (target.y - target.item.spec.top) * G)
        points = simplify([first] + [(x * G, y * G) for x, y in middle] + [last])
        paths.append((signal, points))
    return paths


def heading(model, left, top, right, keys):
    """Title and a compact key for only the line types used in the drawing."""
    y = top + 32
    out = [f'<rect x="{left + 24:g}" y="{y - 12:g}" width="4" height="24" rx="2" fill="{RECYCLE}"/>',
           txt(left + 39, y + 7, model.title, 21, "start", "700"),
           f'<path d="M{left + 24:g} {y + 25:g}H{right - 24:g}" stroke="#dce5ed"/>']
    x = right - 24
    for label, color in reversed(keys):
        x -= display_width(label) * 12 + 40
        dash = ' stroke-dasharray="5 4"' if color == SIGNAL else ""
        out.append(f'<path d="M{x:g} {y:g}h30" stroke="{color}" stroke-width="2"{dash}/>')
        out.append(txt(x + 38, y + 4, label, 12, "start", "500", MUTED))
        x -= 22
    return out


def render(model, layout, bag, show_title=False):
    nodes = arrangement(model, layout, bag)
    blocked = set()
    for n in nodes.values():
        blocked.update((x, y) for x in range(n.x - n.half, n.x + n.half + 1)
                       for y in range(n.y - 6, n.y + n.depth + 1))
        blocked.update((x, y) for x in range(n.x + n.half + 1, n.x + n.caption_right + 1)
                       for y in range(n.y + 4, n.y + n.depth + 1))
    frames = zone_frames(model, nodes, bag)
    captions, zone_cells = set(), []
    for members, caption, l, t, r, b in frames:
        cx, radius = (l + r) / 2 / G, (display_width(caption) * 7 + 6) / G
        captions.update((x, y) for x in range(math.floor(cx - radius), math.ceil(cx + radius) + 1)
                        for y in range(math.floor(t / G), math.floor(t / G) + 4))
        zone_cells.append((members, {(x, y) for x in range(math.ceil(l / G) - 1, math.floor(r / G) + 2)
                                     for y in range(math.ceil(t / G) - 1, math.floor(b / G) + 2)}))
    routes, used, bounds = route_streams(model, nodes, blocked | captions, zone_cells, bag)
    probes = place_probes(model, routes)
    signals = route_signals(model, nodes, probes, blocked | captions, used, bounds, bag)
    probed_streams = model.probes_by_stream
    labels = [(stream_label(s), *label_box(routes[s.name][1], stream_label(s), below=s.name in probed_streams))
              for s in model.streams if stream_label(s)]

    boxes = [((n.x - n.half) * G, (n.y - 6) * G, (n.x + max(n.half, n.caption_right)) * G, (n.y + 2 + n.depth) * G)
             for n in nodes.values()]
    boxes += [(x * G, y * G, x * G, y * G) for points, _ in routes.values() for x, y in points]
    boxes += [(x, y, x, y) for _, points in signals for x, y in points]
    signal_labels = []
    for signal, points in signals:
        label = signal.attrs.get("label")
        if not label:
            continue
        a, b = max(zip(points, points[1:]), key=lambda pair: abs(pair[0][0] - pair[1][0]))
        half = display_width(label) * 6.5
        x, y = (a[0] + b[0]) / 2, a[1] - 7
        if a[0] == b[0]:
            x, y = a[0] + half + 6, (a[1] + b[1]) / 2
        boxes.append((x - half, y - 12, x + half, y + 4))
        signal_labels.append(txt(x, y, label, 12, color=SIGNAL))
    for pname, (_, _, cx, cy, _) in probes.items():
        plabel = model.probes[pname].attrs.get("label", "")
        right_edge = cx + 18 + display_width(plabel) * 10 if plabel else cx + 14
        boxes.append((cx - 14, cy - 14, right_edge, cy + 14))
    boxes += [(x, y, x + w, y + h) for _, x, y, w, h in labels]
    boxes += [frame[2:] for frame in frames]
    left, top = min(b[0] for b in boxes) - 24, min(b[1] for b in boxes) - 24
    right, bottom = max(b[2] for b in boxes) + 24, max(b[3] for b in boxes) + 24
    if show_title:
        top -= 60
        chinese = any("\u4e00" <= c <= "\u9fff" for c in model.title)
        keys = [("物料" if chinese else "Process", PIPE)] if model.streams else []
        if any(s.attrs.get("recycle") for s in model.streams):
            keys.append(("回流" if chinese else "Recycle", RECYCLE))
        if signals:
            keys.append(("信号" if chinese else "Signal", SIGNAL))
        key_width = sum(display_width(label) * 12 + 62 for label, _ in keys)
        right = max(right, left + display_width(model.title) * 23 + key_width + 86)
    w, h = right - left, bottom - top

    def marker(ident, color):
        return (f'<marker id="{ident}" markerWidth="7" markerHeight="6" refX="6.5" refY="3" orient="auto" '
                f'markerUnits="userSpaceOnUse"><path d="M0 0 L7 3 L0 6Z" fill="{color}"/></marker>')

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:g}" height="{h:g}" viewBox="{left:g} {top:g} {w:g} {h:g}" '
        f'role="img" aria-label="{esc(model.title)}" data-generator="FloRA 0.3">',
        f'<title>{esc(model.title)}</title>',
        '<desc>FloRA 0.3 process schematic. Visual reference: ITC ChemDraw Templates, Richard Ingham and '
        'Benjamin Deadman (2014), CC BY 4.0. No template files or artwork copied.</desc>',
        f'<rect x="{left:g}" y="{top:g}" width="{w:g}" height="{h:g}" fill="#fff"/>',
        f'<defs>{marker("arrow", PIPE)}{marker("signal-arrow", SIGNAL)}</defs>',
        f'<g font-family="{FONT}">',
    ]
    if show_title:
        out.extend(heading(model, left, top, right, keys))
    for _, _, l, t, r, b in frames:
        out.append(f'<rect class="zone" x="{l:g}" y="{t:g}" width="{r - l:g}" height="{b - t:g}" rx="9" '
                   f'fill="{ZONE_FILL}" stroke="{ZONE_LINE}" stroke-width="1.25" stroke-dasharray="6 4"/>')
    for s in model.streams:
        d = path_data(routes[s.name][0])
        tip = f"{s.name}: {s.source}.{s.source_port} → {s.target}.{s.target_port}"
        # Streams meeting at a junction end cleanly at the dot (no stacked arrowheads).
        returning = s.attrs.get("recycle") or nodes[s.target].reversed_flow
        color = RECYCLE if returning else PIPE
        marker = "" if (nodes[s.target].junction_ports or returning) else ' marker-end="url(#arrow)"'
        out.append(f'<g id="stream-{esc(s.name)}"><title>{esc(tip)}</title>'
                   f'<path d="{d}" fill="none" stroke="#fff" stroke-width="5.4" stroke-linejoin="round"/>'
                   f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" '
                   f'stroke-linejoin="round"{marker}/>'
                   + (flow_arrow(routes[s.name][0]) if s.attrs.get("recycle") else "") + '</g>')
    for signal, points in signals:
        d = "M " + " L ".join(f"{x:g} {y:g}" for x, y in points)
        out.append(f'<g class="signal"><title>{esc(signal.source + " ~> " + signal.target)}</title>'
                   f'<path d="{d}" fill="none" stroke="{SIGNAL}" stroke-width="1.5" stroke-dasharray="5 4" '
                   f'marker-end="url(#signal-arrow)"/>')
        out.append("</g>")
    out.extend(signal_labels)
    for _, caption, l, t, r, b in frames:
        cw, cx = display_width(caption) * 12 + 24, (l + r) / 2
        out.append(f'<rect x="{cx - cw / 2:g}" y="{t + 5:g}" width="{cw:g}" height="24" rx="12" fill="#fff1e5"/>'
                   + txt(cx, t + 21, caption, 12, weight="600", color=ZONE_INK))
    for name, (px, py, cx, cy, side) in probes.items():
        probe = model.probes[name]
        code = PROBES[probe.kind]
        shown = probe.attrs.get("label", "")
        label_svg = txt(cx + 16, cy + 3.5, shown, 10.5, "start") if shown else ""
        out.append(f'<g id="probe-{esc(name)}"><title>{esc(name + ": " + probe.kind)}</title>'
                   f'<path d="M{px} {py}L{cx} {cy}" stroke="{SIGNAL}" stroke-width="1.4"/>'
                   f'<circle cx="{px}" cy="{py}" r="3" fill="{SIGNAL}"/>'
                   f'<circle cx="{cx}" cy="{cy}" r="12" fill="#f6f4ff" stroke="{SIGNAL}" stroke-width="1.5"/>'
                   + txt(cx, cy + 4, code, 11, weight="600", color=SIGNAL) + label_svg + "</g>")
    for label, x, y, sw, sh in labels:
        out.append(f'<rect x="{x:g}" y="{y:g}" width="{sw:g}" height="{sh:g}" rx="9.5" fill="#fff" '
                   f'stroke="#dce5e9" stroke-width=".7"/>'
                   + txt(x + sw / 2, y + 13, label, 10.5, weight="500", color=MUTED))
    for name, n in nodes.items():
        x, y = n.x * G, n.y * G
        out.append(f'<g id="equipment-{esc(name)}" data-kind="{n.item.kind}"><title>{esc(f"{name}: {title_of(n.item)}")}</title>')
        if n.junction_ports:
            # Junction dots on the horizontal main run instead of a physical tee fitting.
            # Side-by-side branch dots must be joined to each other, or a feed is left floating.
            xs = [dx for dx, _ in n.junction_ports.values()]
            if min(xs) != max(xs):
                out.append(f'<line x1="{x + min(xs) * G:g}" y1="{y:g}" x2="{x + max(xs) * G:g}" y2="{y:g}" '
                           f'stroke="{PIPE}" stroke-width="1.7"/>')
            for dx in sorted({dx for dx, _ in n.junction_ports.values()}):
                out.append(f'<circle cx="{x + dx * G:g}" cy="{y:g}" r="3.4" fill="{PIPE}"/>')
        else:
            flip = " scale(-1 1)" if n.reversed_flow else ""
            stroke = RECYCLE if n.reversed_flow else INK
            out.append(f'<g transform="translate({x} {y}){flip}" fill="none" stroke="{stroke}" stroke-width="1.8" '
                       f'stroke-linecap="round" stroke-linejoin="round">{n.item.spec.symbol}</g>')
        anchor = "start" if n.label_dx else "middle"
        label_x = x + n.label_dx
        out.append(txt(label_x, y + 50, title_of(n.item), 14, anchor=anchor, weight="600"))
        out += [txt(label_x, y + 66 + 16 * i, line, 12, anchor=anchor, color=MUTED) for i, line in enumerate(n.lines)]
        out.append("</g>")
    return "\n".join(out + ["</g>", "</svg>"]) + "\n"
