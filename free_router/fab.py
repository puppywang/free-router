"""Fab parameters (data/fab_jlc.json): what the fab can make and its stackups, with sources and the date they
were checked. rules gen and the bench gate take their limits from here instead of constants.

Units: mil for trace / space and impedance geometry, mm where JLC states mm (holes, rings, edges, thicknesses).
"""
from __future__ import annotations

import json
import os
from functools import lru_cache

MIL_MM = 0.0254
_DATA = os.path.join(os.path.dirname(__file__), "data", "fab_jlc.json")


@lru_cache(maxsize=None)
def data() -> dict:
    with open(_DATA, encoding="utf-8") as f:
        return json.load(f)


def capability(layers: int = 4, outer_oz: float = 1.0) -> dict:
    """Minimum trace / space (mil) for a layer count and outer copper weight, plus the shared limits."""
    cap = data()["capability"]
    tier = cap["2" if layers <= 2 else "multi"]
    oz = "2" if outer_oz >= 1.5 else "1"
    return {**tier[oz], "layers": layers, "outer_oz": outer_oz,
            **{k: v for k, v in cap.items() if k not in ("2", "multi")}}


def min_width(layers: int = 4, outer_oz: float = 1.0) -> float:
    return capability(layers, outer_oz)["min_width_mil"]


def min_space(layers: int = 4, outer_oz: float = 1.0) -> float:
    return capability(layers, outer_oz)["min_space_mil"]


def stackup_names(layers: int | None = None) -> list[str]:
    return [k for k, v in data()["stackups"].items() if layers is None or v["layers"] == layers]


def default_stackup(layers: int) -> str | None:
    for k, v in data()["stackups"].items():
        if v["layers"] == layers and v.get("default"):
            return k
    return None


def stackup(name: str) -> dict:
    """A named stackup in the shape rules gen uses: outer dielectric to the first plane (sum of the prepregs
    between L1 and L2), its published er, and the er the JLC calculator uses for impedance."""
    st = data()["stackups"][name]
    cu = data()["copper"]
    calc = data()["impedance"]["calculator"]
    build = st["build"]
    diel, ers = 0.0, []
    for item in build[1:]:
        if item[0] == "copper" or (item[0] == "core" and diel):
            break
        diel += item[1]
        ers.append((item[1], item[2]))
    er_pub = sum(t * e for t, e in ers) / diel if diel else None
    is_core = build[1][0] == "core"
    return {"name": name, "layers": st["layers"], "thickness_mm": st["thickness_mm"], "outer_oz": cu["outer_oz"],
            "inner_oz": cu["inner_oz"], "dielectric_mm": round(diel, 4),
            # the calculator puts 4.3 on every prepreg; a core (2-layer boards) keeps its own value
            "er": er_pub if is_core else calc["prepreg_er"], "er_published": round(er_pub, 3) if er_pub else None,
            "build": build, "source": "JLC " + data()["checked"]}


def impedance_model() -> dict:
    return data()["impedance"]["model"]


def calculator() -> dict:
    return data()["impedance"]["calculator"]


def reference_rows() -> list[dict]:
    ref = data()["impedance"]["reference"]
    return [dict(zip(ref["columns"], r)) for r in ref["rows"]]
