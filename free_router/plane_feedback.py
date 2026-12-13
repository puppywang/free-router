"""Use measured clearances from a previous repour, never its stale via positions."""

from __future__ import annotations

import json
import math
from collections import Counter

from . import plane_evidence
from .model import is_gnd
from .native_patch import _document, source_tracks


def _pad_nets(source):
    pins = Counter()
    for line in source.splitlines():
        header, sep, body = line.partition("||")
        if not sep:
            continue
        meta = json.loads(header)
        if meta.get("type") == "PAD_NET":
            tag, component, number, _ = json.loads(meta["id"])
            if tag != "PAD_NET":
                raise ValueError("Invalid plane source pad identity")
            net = json.loads(body.removesuffix("|"))["padNet"]
            if net:
                pins[component, number, net] += 1
    return pins


def calibrate(board, raw, source, size, *, full_width=False):
    doc, parts = _document(source)
    if (
        not parts
        or set(parts) != {c["id"] for c in raw["comps"]}
        or len(parts) != len(raw["comps"])
    ):
        raise ValueError("Plane source component IDs do not match routing input")
    pins = Counter(
        (c["id"], p["n"], p["net"]) for c in raw["comps"] for p in c["pins"] if p["net"]
    )
    if not pins or _pad_nets(source) != pins:
        raise ValueError("Plane source pad nets do not match routing input")
    if len(board.planes) != 1 or not is_gnd(next(iter(board.planes))):
        raise ValueError("Plane feedback requires one shared ground net")
    net, layers = next(iter(board.planes.items()))
    if not layers or not size or not 0 < size[1] < size[0] < math.inf:
        raise ValueError(
            "Plane feedback requires ground layers and an explicit through-via size"
        )
    vias = [v for _, v, _ in source_tracks(source)["VIA"]]
    nets = board.nets()
    if any(v[0] not in nets for v in vias):
        raise ValueError("Plane source has foreign via nets")
    if not any(v[0] != net and tuple(v[3:]) == tuple(size) for v in vias):
        raise ValueError("No reference antipads for the requested through-via size")
    contacts = plane_evidence.plane_contacts(source, net, layers)
    measured = plane_evidence.antipad_clearance(source, net, layers, size[0])
    cfg = board.source["spec"].get("analysis", {})
    gap = max(
        *measured.values(), board.rules.clearance, cfg.get("si_plane_clear_mil") or 0
    )
    if not 0 < gap < math.inf:
        raise ValueError("Invalid measured plane clearance")
    return {
        "document": doc,
        "net": net,
        "via_size_mil": list(size),
        "measured_mil": measured,
        "contacts": contacts,
        "clearance_mil": gap,
        # Leave room for arc tessellation and the editor's coordinate rounding.
        "guard_mil": gap + 0.1,
        **({"full_width": True} if full_width else {}),
    }


def profile(feedback):
    """Keep only transferable parameters in the workdir. Never export old contours or sites."""
    result = {
        k: feedback[k]
        for k in (
            "document",
            "via_size_mil",
            "net",
            "measured_mil",
            "clearance_mil",
            "guard_mil",
            "source_sha256",
        )
    }
    if feedback.get("full_width"):
        result["full_width"] = True
    return result


def validate(profile, planes):
    net = profile["net"]
    gap = profile["clearance_mil"]
    measured = profile["measured_mil"]
    diameter, drill = profile["via_size_mil"]
    if not (
        is_gnd(net)
        and set(planes) == {net}
        and set(planes[net]) == set(measured)
        and measured
        and all(0 < g <= gap < math.inf for g in measured.values())
        and 0 < drill < diameter < math.inf
        and profile["guard_mil"] == gap + 0.1
        and isinstance(profile.get("full_width", False), bool)
        and isinstance(profile["source_sha256"], str)
        and len(profile["source_sha256"]) == 64
        and all(c in "0123456789abcdef" for c in profile["source_sha256"])
        and bool(profile["document"])
    ):
        raise ValueError("Invalid saved plane calibration")
    return profile


def review(board, feedback):
    from .fill_fit import crossings

    net = feedback["net"]
    ground = [v for v in board.vias if v.net == net]
    foreign = [v for v in board.vias if v.net != net]
    if (
        not ground
        or not foreign
        or any([v.d, v.drill] != feedback["via_size_mil"] for v in board.vias)
    ):
        raise ValueError(
            "Expected a uniform calibrated via size with ground and signal holes"
        )
    guard = feedback["guard_mil"]
    clashes = crossings(board, net, guard)
    edges = (
        crossings(board, net, guard, full_width=True)
        if feedback.get("full_width")
        else []
    )
    margins = [
        min(math.hypot(v.x - g.x, v.y - g.y) - (v.d + g.d) / 2 for v in foreign)
        for g in ground
    ]
    return {
        "passed": not clashes and not edges and min(margins) >= guard - 1e-7,
        "ground_vias": len(ground),
        "foreign_vias": len(foreign),
        "ground_conflicts": sum(d < guard - 1e-7 for d in margins),
        "minimum_ground_gap_mil": min(margins),
        "centerline_conflicts": clashes,
        **({"edge_conflicts": edges} if feedback.get("full_width") else {}),
    }
