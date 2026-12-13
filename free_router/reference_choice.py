"""Compare complete routes of the same layout after a reference-envelope retry."""

from __future__ import annotations

import hashlib
import json

from .bundle_job import tracks
from .pair_path import transition_profile


def _score(board, log, z):
    rows = [p["after"] for p in log["pairs"]]
    paths = [p["path"] for p in rows if p.get("path")]
    if (
        not paths
        or log["issues"]
        or any(v["missing"] for v in log["return_paths"])
        or any(not p["symmetric"] for p in paths)
        or any(not c["accepted"] for c in log["channels"])
    ):
        raise ValueError("Unavailable or degraded pair, channel or reference")
    return dict(
        vias=len(board.vias),
        copper_mm=sum(s.length for s in board.segs) * 0.0254,
        differential_mm=sum(path[k]["mm"] for path in paths for k in ("p", "n")),
        transitions=sum(len(p[k]["transitions"]) for p in paths for k in ("p", "n")),
        return_mil=max((p["nearest_mil"] or 0 for p in log["return_paths"]), default=0),
        point_mm=max(p["skew_mm"] for p in paths),
        branch_mm=max(p.get("worst_mm", 0) for p in rows),
        series_mm=max((p["skew_mm"] for p in log["channels"]), default=0),
        accumulated_mm=max(transition_profile(board, p, z)["peak_mm"] for p in paths),
        layer_mm=max(p["layer_mismatch_mm"] for p in rows),
        uncoupled_mm=sum(p["uncoupled_mid_mm"] for p in rows),
        unpaired=sum(p["unpaired_vias"] for p in rows),
    )


def compare(strict, previous, trial, result, z):
    """Require a material gain with no regression in any measured limit."""
    if (
        strict.comps != trial.comps
        or any(set(previous[k]) != set(result[k]) for k in ("targets", "signal_targets", "ground_targets"))
        or previous.get("inferred_channels") != result.get("inferred_channels")
        or not previous.get("accepted")
        or not result.get("accepted")
    ):
        return
    try:
        old, new = _score(strict, previous, z), _score(trial, result, z)
    except ValueError:
        return
    if any(new[k] > v + 1e-6 for k, v in old.items()):
        return
    if new["vias"] == old["vias"] and new["copper_mm"] > old["copper_mm"] - 0.1:
        return
    raw = tracks(strict)
    encoded = json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    return dict(strict=old, selected=new, strict_sha256=hashlib.sha256(encoded).hexdigest()), raw
