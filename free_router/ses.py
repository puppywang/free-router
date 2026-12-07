"""Specctra session (.ses) reader: the routed wires and vias a DSN-based autorouter (Freerouting, fastroute, ...)
writes back. Lets the analyser judge a routing result without importing it into the EDA tool first.

Coordinates are converted to mil in the DSN frame (origin = DSN origin, usually the board's lower-left corner);
`load_board` shifts them into the board-centred frame.
"""
from __future__ import annotations

from .dsn import _kid, _kids, _unit_scale, parse_sexpr


def read_ses(text: str) -> dict:
    """-> {"wires": [(net, layer, width, [(x, y), ...])], "vias": [(net, padstack, x, y)], "via_d": {padstack: d}}."""
    root = parse_sexpr(text)
    routes = _kid(root, "routes") or []
    k = _unit_scale(routes)
    res = _kid(routes, "resolution")
    if res and len(res) > 2:
        k /= float(res[2])  # session coordinates are integers in 1/resolution units
    out = {"wires": [], "vias": [], "via_d": {}}
    for ps in _kids(_kid(routes, "library_out") or [], "padstack"):
        for sh in _kids(ps, "shape"):
            if len(sh) > 1 and isinstance(sh[1], list) and sh[1][0] == "circle":
                out["via_d"][ps[1]] = max(out["via_d"].get(ps[1], 0.0), float(sh[1][2]) * k)
    for net in _kids(_kid(routes, "network_out") or [], "net"):
        name = net[1]
        for w in _kids(net, "wire"):
            p = _kid(w, "path") or _kid(w, "polyline_path")
            if not p or len(p) < 3:
                continue
            nums = [float(v) * k for v in p[3:] if not isinstance(v, list)]
            pts = list(zip(nums[0::2], nums[1::2]))
            if len(pts) >= 2:
                out["wires"].append((name, p[1], float(p[2]) * k, pts))
        for v in _kids(net, "via"):
            if len(v) >= 4:
                out["vias"].append((name, v[1], float(v[2]) * k, float(v[3]) * k))
    return out
