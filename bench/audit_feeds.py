"""Compare measured capacitor returns and account for every changed drill and copper segment."""

from collections import Counter
from dataclasses import astuple, replace

from free_router import clock_access, si
from free_router.link_job import require
from free_router.model import Seg


def _measure(board):
    graph = clock_access._graph(board)
    paths = {}
    for r in si.run_si(board)["return_paths"]:
        if r["need"] != "cap":
            continue
        require(r.get("cap") and not r["missing"], "Missing capacitor on a reference transition")
        for f in clock_access._feeds(board, graph, r):
            key = r["net"], tuple(r["at"]), f["pad"]
            require(
                key not in paths and max(f["lead_mil"], f["radius_mil"]) <= r["limit_mil"],
                "Ambiguous or remote return contact",
            )
            paths[key] = f
    return paths


def _rail(change, inventories):
    lengths = []
    endpoints = []
    for state, inventory in zip(("before", "after"), inventories):
        sections = change[state]
        require(
            len(sections) == 3 and all(s[1] == t[0] for s, t in zip(sections, sections[1:])),
            "Disconnected shove",
        )
        endpoints.append((sections[0][0], sections[-1][1]))
        length = 0
        for a, b in sections:
            s = Seg(change["net"], change["layer"], *a, *b, change["width_mil"])
            length += s.length
            key = astuple(s)
            if not inventory[key]:
                key = astuple(replace(s, x1=b[0], y1=b[1], x2=a[0], y2=a[1]))
            require(inventory[key] > 0, "Unaccounted rail copper")
            inventory[key] -= 1
        lengths.append(length)
    require(
        endpoints[0] == endpoints[1] and abs(lengths[0] - lengths[1]) < 1e-7, "Changed rail length or endpoints"
    )
    for pt, new in zip(change["before"][1], change["after"][1]):
        require(
            all(abs(y - x - d) < 1e-7 for x, y, d in zip(pt, new, change["delta_mil"])),
            "Incorrect rail displacement",
        )
    return lengths[0]


def verify(a, b, moves):
    require(
        a.comps == b.comps and a.planes == b.planes and a.outline == b.outline and a.rules == b.rules,
        "Different layout or rules",
    )
    require(len(a.vias) == len(b.vias) and not a.arcs and not b.arcs, "Unsupported copper or drill count")
    old, new = _measure(a), _measure(b)
    require(old.keys() == new.keys() and old, "Different return coverage")
    actual = {k[2] for k in old if old[k] != new[k]}
    require(actual == {x["pad"] for x in moves} and len(actual) == len(moves), "Wrong changed contacts")
    improved = 0
    for key, f in old.items():
        g = new[key]
        require(
            g["entry"] == f["entry"]
            and g["plane"] == f["plane"]
            and g["radius_mil"] <= f["radius_mil"]
            and g["lead_mil"] <= f["lead_mil"],
            "Return path regression",
        )
        improved += g["radius_mil"] < f["radius_mil"]
    inventories = [Counter(map(astuple, v.segs)) for v in (a, b)]
    holes = set()
    rows = {}
    for change in moves:
        pad = change["pad"]
        extra = {}
        for k, board, measured, inv in zip(("before", "after"), (a, b), (old, new), inventories):
            expected = {key for key in measured if key[2] == pad}
            seen = set()
            for r in change[k]:
                key = r["net"], tuple(r["at"]), pad
                require(key in expected and key not in seen, "Unverified arrival")
                seen.add(key)
                f = measured[key]
                require(
                    f["entry"] == r["entry"]
                    and tuple(r["point_mil"]) == f["point_mil"]
                    and f["plane"] == r["plane"]
                    and all(abs(r[t] - f[t]) < 1e-7 for t in ("lead_mil", "radius_mil")),
                    "Different measured contact",
                )
            require(seen == expected and seen, "Shared arrival omitted")
            parts = clock_access._private(board, measured[min(seen)])
            require(parts is not None, "Shared copper modified")
            i, ids, layer, width = parts
            for j in ids:
                key = astuple(board.segs[j])
                require(inv[key] > 0, "Repeated feed copper")
                inv[key] -= 1
            if k == "before":
                require(i not in holes, "Repeated via")
                holes.add(i)
                profile = i, layer, width
            else:
                require(
                    profile == (i, layer, width)
                    and replace(a.vias[i], x=b.vias[i].x, y=b.vias[i].y) == b.vias[i],
                    "Changed drill or trace profile",
                )
                require(change[k][0]["lead_mil"] < change["before"][0]["lead_mil"], "Feed was not shortened")
        if "shove" in change:
            extra["rail_mil"] = _rail(change["shove"], inventories)
        rows[pad] = dict(change, **extra)
    require(holes == {i for i, (x, y) in enumerate(zip(a.vias, b.vias)) if x != y}, "Unaccounted drill")
    require(inventories[0] == inventories[1], "Unaccounted copper outside feed change")
    return dict(
        contacts=rows,
        arrivals=len(old),
        improved=improved,
        worst_mil=[max(f["radius_mil"] for f in data.values()) for data in (old, new)],
        vias=len(a.vias),
        retained_lines=sum(inventories[0].values()),
        total_wire_mm=[sum(s.length for s in board.segs) * 0.0254 for board in (a, b)],
    )
