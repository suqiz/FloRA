"""Grid routing and small SVG helpers (routing code carried over from FloRA 0.2)."""
from __future__ import annotations
import heapq
import math
import unicodedata
from html import escape

G = 8
INK, PIPE, MUTED = "#172f46", "#315b78", "#50677c"
ZONE_INK, ZONE_LINE, ZONE_FILL = "#994510", "#db9358", "#fff9f0"
FONT = "Inter, Noto Sans CJK SC, Microsoft YaHei, Arial, sans-serif"
DIRS = ((1,0),(0,1),(-1,0),(0,-1))

def display_width(s):
    return sum(1 if unicodedata.east_asian_width(c) in "WF" else .57 for c in s)

def esc(s):
    return escape(str(s), quote=True)

def route(start,goal,blocked,used,bounds,goal_dir=None,start_dir=None,used_penalty=14):
    """A* on an orthogonal grid, favoring few bends and avoiding prior pipes.
    When goal_dir is given, the final step into goal must move in that DIRS direction.
    When start_dir is given, the first step out of start must move in that direction."""
    xmin,ymin,xmax,ymax=bounds
    def heuristic(x,y):
        return abs(x-goal[0])+abs(y-goal[1])
    first=(start[0],start[1],0 if start_dir is None else start_dir)
    pq=[(heuristic(*start),0,first)]
    dist={first:0}
    prev={}
    finish=None
    while pq:
        _,cost,state=heapq.heappop(pq)
        x,y,last=state
        if dist.get(state)!=cost:
            continue
        if (x,y)==goal:
            if goal_dir is None or last==goal_dir:
                finish=state
                break
            continue
        for direction,(dx,dy) in enumerate(DIRS):
            if state==first and start_dir is not None and direction!=start_dir:
                continue
            nx,ny=x+dx,y+dy
            if not (xmin<=nx<=xmax and ymin<=ny<=ymax):
                continue
            if (nx,ny) in blocked:
                continue
            if direction==(last+2)%4:
                continue
            penalty=0 if last==direction else 5
            if (nx,ny) in used:
                penalty+=used_penalty
                # One clean crossing is preferable to two pipes sharing a run.
                if (x,y) in used:
                    penalty+=2*used_penalty
            # Avoid going directly back from the outlet toward its own glyph.
            newcost=cost+1+penalty
            nxt=(nx,ny,direction)
            if newcost<dist.get(nxt,float("inf")):
                dist[nxt]=newcost
                prev[nxt]=state
                heapq.heappush(pq,(newcost+heuristic(nx,ny),newcost,nxt))
    if finish is None:
        return None
    points=[]
    while True:
        points.append(finish[:2])
        if finish==first:
            break
        finish=prev[finish]
    return list(reversed(points))

def simplify(points):
    out=[]
    for p in points:
        if out and p==out[-1]:
            continue
        if len(out)>1 and (out[-2][0]==out[-1][0]==p[0] or out[-2][1]==out[-1][1]==p[1]):
            out[-1]=p
        else:
            out.append(p)
    return out

def path_data(points):
    # Keep adjacent elbows from overlapping on short grid segments.
    pp=[(x*G,y*G) for x,y in simplify(points)]
    d=f"M {pp[0][0]} {pp[0][1]}"
    for i,(x,y) in enumerate(pp[1:-1],1):
        ax,ay=pp[i-1]; bx,by=pp[i+1]
        r=min(6,(abs(x-ax)+abs(y-ay))/2,(abs(bx-x)+abs(by-y))/2)
        if not r:
            continue
        ux,uy=(x-ax)/(abs(x-ax)+abs(y-ay)),(y-ay)/(abs(x-ax)+abs(y-ay))
        vx,vy=(bx-x)/(abs(bx-x)+abs(by-y)),(by-y)/(abs(bx-x)+abs(by-y))
        d+=f" L {x-r*ux:g} {y-r*uy:g} Q {x} {y} {x+r*vx:g} {y+r*vy:g}"
    return d+f" L {pp[-1][0]} {pp[-1][1]}"

def txt(x,y,s,size=12,anchor="middle",weight="400",color=INK):
    return f'<text x="{x:g}" y="{y:g}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}" fill="{color}">{esc(s)}</text>'

def label_box(middle,label,below=False):
    turns=simplify(middle)
    horizontal=[(abs(x2-x1),x1,y1,x2) for (x1,y1),(x2,y2) in zip(turns,turns[1:]) if y1==y2]
    sw=display_width(label)*10.5+18
    sh=19
    if horizontal:
        # Keep the entire label background clear of the horizontal pipe; below sits above captions.
        _,x1,y1,x2=max(horizontal)
        rect_x=(x1+x2)*G/2-sw/2
        rect_y=y1*G+7 if below else y1*G-26
    else:
        # Vertical-pipe labels sit wholly to its right, never across the stroke.
        mx,my=middle[len(middle)//2]
        rect_x=mx*G+8
        rect_y=my*G-sh/2
    return rect_x,rect_y,sw,sh


SHOWN = ("reagent", "gas", "catalyst", "conc", "flow", "volume", "pressure",
         "wavelength", "power", "ratio", "position")


def title_of(item):
    """Visible caption below/inside a device: only its label, or the kind when no label is given."""
    label = item.attrs.get("label")
    return str(label) if label else item.kind


def sublines(model, item):
    """Only explicitly declared parameters (unit defaults and computed tau are omitted), then note."""
    explicit = item.explicit if getattr(item, "explicit", None) is not None else item.attrs.keys()
    params = [f"position {item.attrs[k]}" if k == "position" else str(item.attrs[k])
              for k in SHOWN if k in item.attrs and k in explicit]
    note = item.attrs.get("note", "") if "note" in explicit else ""
    return [line for line in (" \u00b7 ".join(params), note) if line]


def stream_label(stream):
    return " | ".join(str(stream.attrs[k]) for k in ("label", "flow") if stream.attrs.get(k))


def port_slots(model, positions):
    """Reorder interchangeable ports to follow their peers' heights, avoiding crossings.
    Returns {(equipment, logical port): drawing port}."""
    slots = {}
    for output, connections in ((True, model.outgoing), (False, model.incoming)):
        for name, item in model.equipment.items():
            spec = item.spec
            # A selector valve with 3+ outlets has an unlabelled glyph, so its drawing order is free too.
            free = spec.interchangeable or (item.kind == "switch_valve" and len(spec.outputs) > 2)
            if not free or (spec.variadic == "outputs") != output:
                continue
            order = spec.outputs if output else spec.inputs
            attached = connections[name]

            def height(port):
                s = attached[port]
                if output:
                    return positions[s.target][1], 0
                drawn = slots.get((s.source, s.source_port), s.source_port)
                return positions[s.source][1], model.equipment[s.source].spec.outputs.index(drawn)

            used = [p for p in order if p in attached]
            for port, slot in zip(sorted(used, key=height), used):
                if port != slot:
                    slots[name, port] = slot
    return slots
