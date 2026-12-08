"""Tabu memory: moves that were tried, and whether they helped.

File (JSON):
    {"version": 1, "entries": [{"moves": [{"ref", "x", "y", "rot"}], "verdict": "better" | "worse" | "tie",
                                "delta": {...free form, e.g. "score_route": 3.2}, "source": "verify" | "diff" | "manual",
                                "time": "2026-12-08T10:00:00"}]}

Positions are the absolute target poses (mil, board frame), as in `bundle.moves` / `analyze --moves`. A move
without "rot" matches any rotation. The analyser drops suggestions that match a "worse" or "tie" entry (it demotes
rule-driven ones such as decap placement instead), see `analyze --history`.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time

VERSION = 1
VERDICTS = ("better", "worse", "tie")
SOURCES = ("verify", "diff", "manual")


def empty() -> dict:
    return {"version": VERSION, "entries": []}


def _move(m: dict) -> dict:
    out = {"ref": str(m["ref"])}
    for k in ("x", "y", "rot"):
        if m.get(k) is not None:
            out[k] = round(float(m[k]), 3)
    return out


def load(path: str | None) -> dict:
    """History from path; an empty history if path is None or the file does not exist."""
    if not path or not os.path.isfile(path):
        return empty()
    with open(path, encoding="utf-8") as f:
        h = json.load(f)
    if isinstance(h, list):  # bare list of entries
        h = {"version": VERSION, "entries": h}
    if not isinstance(h, dict) or not isinstance(h.get("entries"), list):
        raise ValueError(f"{path}: not a free-router history file")
    if h.get("version", VERSION) > VERSION:
        raise ValueError(f"{path}: history version {h['version']} is newer than this free-router ({VERSION})")
    return h


def _atomic_write(path: str, obj) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".history-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def record(path: str, moves: list, verdict: str, source: str, **delta) -> dict:
    """Append one entry (moves: [{ref, x?, y?, rot?}] or {"moves": [...]}) and rewrite the file atomically.
    delta: free-form numbers / strings describing the outcome, e.g. score_route=+3.1. Returns the entry."""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
    if isinstance(moves, dict):
        moves = moves.get("moves", [])
    if not moves or not all(isinstance(m, dict) and m.get("ref") for m in moves):
        raise ValueError("moves must be a non-empty list of {ref, x, y, rot}")
    h = load(path)
    entry = {"moves": [_move(m) for m in moves], "verdict": verdict, "delta": dict(delta), "source": source,
             "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    h["entries"].append(entry)
    h["version"] = VERSION
    _atomic_write(path, h)
    return entry


def same_move(a: dict, b: dict, pos_tol_mil: float = 20.0, rot_tol: float = 0.5) -> bool:
    """Same ref, target within pos_tol_mil, same rotation (a missing rot matches any)."""
    if a.get("ref") != b.get("ref"):
        return False
    if any(a.get(k) is None or b.get(k) is None for k in ("x", "y")):
        return False
    if math.hypot(float(a["x"]) - float(b["x"]), float(a["y"]) - float(b["y"])) > pos_tol_mil:
        return False
    if a.get("rot") is None or b.get("rot") is None:
        return True
    d = abs(float(a["rot"]) - float(b["rot"])) % 360
    return min(d, 360 - d) <= rot_tol


def match(history: dict, move: dict, pos_tol_mil: float = 20.0):
    """The most recent entry that contains this move (see same_move), or None. An entry with several moves (a
    bundle) matches each of its moves: its verdict is taken to hold for every one of them."""
    for e in reversed((history or {}).get("entries", [])):
        if any(same_move(move, m, pos_tol_mil) for m in e.get("moves", [])):
            return e
    return None
