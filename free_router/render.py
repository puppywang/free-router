"""PNG overlays for humans and multimodal agents (Pillow only)."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFont

LAYER_RGB = {"Top": (220, 60, 50), "Bottom": (60, 110, 230), "Inner1": (70, 180, 90), "Inner2": (230, 160, 40)}
KIND_RGB = {"unrouted": (255, 0, 255), "dangling_copper": (255, 120, 255), "congestion": (255, 70, 70),
            "crossing": (255, 220, 0), "pin_escape": (0, 220, 255), "decap_loop": (120, 255, 120),
            "crystal": (255, 160, 0), "diffpair": (200, 120, 255), "detour": (255, 255, 255),
            "plane_net_traces": (255, 130, 130), "constraint": (255, 90, 0)}


def _heat_rgb(u: float):
    """0 -> transparent, 0.5 yellow, >=1 red."""
    if u <= 0.3:
        return None
    t = min(1.0, u)
    r = 255
    g = int(255 * max(0.0, 1 - t)) if t > 0.5 else 255
    b = 0
    a = int(60 + 140 * min(1.0, u / 1.2))
    return (r, g, b, a)


def render(board, report_raw: dict, path: str, heat: str = "auto", scale: float = 0.4, top_issues: int = 15,
           show_tracks: bool = True):
    x0, y0, x1, y1 = board.outline
    pad = 30
    W, H = int((x1 - x0) * scale) + 2 * pad, int((y1 - y0) * scale) + 2 * pad + 40

    def P(x, y):
        return (pad + (x - x0) * scale, pad + 40 + (y1 - y) * scale)

    img = Image.new("RGBA", (W, H), (18, 22, 28, 255))
    try:
        font = ImageFont.load_default(size=12)
        big = ImageFont.load_default(size=16)
    except TypeError:  # very old Pillow
        font = big = ImageFont.load_default()

    maps = report_raw.get("_maps", {})
    grid = maps.get("grid")
    if heat == "auto":
        heat = next((k for k in ("routed", "global", "rudy") if maps.get(k) is not None), "rudy")
    util = maps.get(heat)
    over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(over)
    if util is not None and grid is not None:
        for iy in range(grid.ny):
            for ix in range(grid.nx):
                c = _heat_rgb(float(util[iy, ix]))
                if c:
                    r = grid.cell_rect(iy, ix)
                    a, b = P(r[0], r[3]), P(r[2], r[1])
                    od.rectangle([a, b], fill=c)
    img = Image.alpha_composite(img, over)
    d = ImageDraw.Draw(img)
    d.rectangle([P(x0, y1), P(x1, y0)], outline=(200, 200, 200, 255), width=2)

    if show_tracks:
        order = sorted(board.layers, key=lambda l: {"Bottom": 0, "Inner2": 1, "Inner1": 2, "Top": 3}.get(l, 1))
        for lay in order:
            col = LAYER_RGB.get(lay, (180, 180, 180)) + (170,)
            for s in board.segs:
                if s.layer == lay:
                    d.line([P(s.x1, s.y1), P(s.x2, s.y2)], fill=col, width=max(1, int(s.w * scale)))
        for v in board.vias:
            cx, cy = P(v.x, v.y)
            rr = max(1.5, v.d * scale / 2)
            d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(240, 240, 240, 255))

    for c in board.comps.values():
        b = c.bbox
        d.rectangle([P(b[0], b[3]), P(b[2], b[1])], outline=(150, 150, 160, 200) if not c.fixed else (255, 255, 255, 255))
        for p in c.pads:
            r = p.rect()
            d.rectangle([P(r[0], r[3]), P(r[2], r[1])], fill=(120, 120, 130, 160))
        cx, cy = P(c.x, c.y)
        d.text((cx, cy), c.ref, fill=(230, 230, 230, 255), font=font, anchor="mm")

    for i in report_raw.get("issues", [])[:top_issues]:
        col = KIND_RGB.get(i["kind"], (255, 255, 255))
        reg = i.get("region")
        if reg:
            a, b = P(reg[0], reg[3]), P(reg[2], reg[1])
            d.rectangle([a, b], outline=col + (255,), width=2)
            d.text((a[0] + 2, a[1] - 14), i.get("id", i["kind"]), fill=col + (255,), font=font)
        for s in i.get("suggestions", [])[:6]:
            if s.get("action") in ("move", "move_rotate") and s["ref"] in board.comps:
                c = board.comps[s["ref"]]
                a, b = P(c.x, c.y), P(s["x"], s["y"])
                d.line([a, b], fill=(0, 255, 255, 230), width=2)
                rr = 3
                d.ellipse([b[0] - rr, b[1] - rr, b[0] + rr, b[1] + rr], fill=(0, 255, 255, 255))

    legend = f"heat: {heat}  |  boxes = issues (top {top_issues})  |  cyan = suggested moves  |  white box = fixed part"
    d.text((pad, 10), legend, fill=(230, 230, 230, 255), font=big)
    img.convert("RGB").save(path)
    return path
