"""Clip isolated outer fill while retaining a separately verified solid inner plane."""

from __future__ import annotations

import math
import subprocess
from dataclasses import replace
from pathlib import Path

from . import bench, critical, plane_access
from .io_easyeda import _dsn_layer
from .model import is_gnd


def islands(file, net, index, router):
    # Use the same Freerouting revision and exact shapes as the physical gate.
    cmd = [
        bench.find_java(),
        "-cp",
        str(router),
        str(Path(__file__).with_name("PlaneIslands.java")),
        str(file),
        net,
        str(index),
    ]
    res = subprocess.run(cmd, timeout=60, check=True, capture_output=True)
    regions = []
    for row in res.stdout.decode("utf8", errors="replace").splitlines():
        if not row.startswith("FILL "):
            continue
        _, i, area, *points = row.split()
        if int(i) != len(regions) or not math.isfinite(float(area)) or float(area) <= 0:
            raise ValueError("Invalid fill area")
        if points and (
            len(points) < 8
            or len(points) % 2
            or points[:2] != points[-2:]
            or not all(math.isfinite(float(p)) for p in points)
        ):
            raise ValueError("Invalid island polygon")
        regions.append((float(area), " ".join(points)))
    if not regions:
        raise ValueError("No copper in outer pour")
    return regions


def inner_access(board, cells=(2.0, 1.25)):
    """Require every ground and supply contact to reach a dedicated internal plane."""
    result = {}
    for n, all_layers in board.planes.items():
        layers = [k for k in all_layers if k in board.layers[1:-1]]
        if not layers or any(s.layer in layers for s in board.segs):
            raise ValueError("Missing dedicated internal plane for " + n)
        core = replace(board, planes={**board.planes, n: layers})
        result[n] = [plane_access.assess(core, n, cell) for cell in cells]
        if not all(g["model_connected"] for g in result[n]):
            raise ValueError("Disconnected inner plane on " + n)
    return result


def _node(text, net, layer):
    root = critical._pcb(critical._tree(text))
    matches = [
        (n, p)
        for st in root.kids("structure")
        for n in st.kids("plane")
        if n.atoms()[1][0].strip('"') == net
        for p in n.kids("polygon")
        if _dsn_layer(p.atoms()[1][0].strip('"')) == layer
    ]
    if len(matches) != 1:
        raise ValueError("Need one outer polygon")
    return matches[0]


def apply_windows(text, records):
    for r in records:
        node, shape = _node(text, r["net"], r["layer"])
        lay = shape.atoms()[1][0]
        cuts = "".join("\n  (window (polygon " + lay + " 0 " + c + "))" for c in r["contours"])
        text = text[: node.e - 1] + cuts + text[node.e - 1 :]
    return text


def trims(board, file, router, access):
    records = []
    for net, layers in board.planes.items():
        for layer in layers:
            if layer not in (board.layers[0], board.layers[-1]):
                continue
            if not is_gnd(net) or not access.get(net) or not all(a["model_connected"] for a in access[net]):
                raise ValueError("Only redundant ground fill is eligible for trimming")
            if any(s.net == net and s.layer == layer for s in board.segs) or any(
                p.net == net and not p.through and p.on(layer) for p in board.pads
            ):
                raise ValueError("Outer fill has grounded trace branches or surface pins")
            regs = islands(file, net, board.layers.index(layer), router)
            areas = [r[0] for r in regs]
            records.append(
                dict(
                    net=net,
                    layer=layer,
                    initial_regions=len(regs),
                    main_mm2=areas[0],
                    total_mm2=sum(areas),
                    contours=[p for a, p in regs[1:] if p],
                )
            )
    return records


def confirm(board, file, router, records):
    for r in records:
        regs = islands(file, r["net"], board.layers.index(r["layer"]), router)
        if len(regs) != 1 or abs(regs[0][0] - r["main_mm2"]) > 0.001:
            raise ValueError("Outer ground main region changed or residual islands remain")
        r.update(final_regions=len(regs), final_mm2=regs[0][0])
