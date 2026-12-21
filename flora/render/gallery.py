import math
from ..registry import REGISTRY
from .geometry import INK, FONT, txt


def render():
    cols, cw, ch = 5, 156, 134
    names = list(REGISTRY)
    w, h = cols * cw, math.ceil(len(names) / cols) * ch + 22
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
           f'<title>FloRA symbol library</title><rect width="100%" height="100%" fill="#fff"/><g font-family="{FONT}">']
    for i, name in enumerate(names):
        x, y = (i % cols) * cw + cw / 2, (i // cols) * ch + 64
        out.append(f'<g transform="translate({x:g} {y:g})" fill="none" stroke="{INK}" stroke-width="1.65" '
                   f'stroke-linecap="round" stroke-linejoin="round">{REGISTRY[name].symbol}</g>')
        out.append(txt(x, y + 49, name, 12.5, weight="600"))
    return "\n".join(out + ["</g></svg>"]) + "\n"
