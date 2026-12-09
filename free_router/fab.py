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


# ------------------------------------------------------------------------------------------------- editor DRC rules
# pcb_Drc.getCurrentRuleConfiguration() of EasyEDA Pro: the rules the editor's DRC checks. Where they are stricter
# than the fab, routing has to follow them or the DRC gate fails; where they are looser, the DRC will not catch
# what the fab cannot make.
_COPPER = ("Track", "SMD Pad", "TH Pad", "Via")


def editor_limits(cfg: dict) -> dict:
    """The routing-relevant limits of an editor rule configuration, in mil (widths / spacings) and mm (holes,
    outline). Missing entries are left out."""
    cfg = cfg.get("config", cfg) if isinstance(cfg, dict) else {}
    out = {}

    def rule(group, name):
        g = (cfg.get(group) or {}).get(name) or {}
        if isinstance(g, list):
            return None
        for v in g.values():  # the default entry of the group (isSetDefault), else the first
            if isinstance(v, dict) and v.get("isSetDefault"):
                return v
        return next((v for v in g.values() if isinstance(v, dict)), None)

    def mm(value, entry):
        # EasyEDA stores the selected unit on each rule, not once on the document.
        # Older snapshots omitted it and used mm. Never infer it from the magnitude.
        unit = str(entry.get("unit", "mm")).strip().lower()
        if unit not in ("mm", "mil"):
            raise ValueError(f"Unsupported editor rule unit: {unit!r}")
        return float(value) * (MIL_MM if unit == "mil" else 1.0)

    tr = rule("Physics", "Track")
    if tr:
        row = (tr.get("form", {}).get("data") or {}).get("1") or {}
        if row.get("minValue") is not None:
            out["track_min_mil"] = mm(row["minValue"], tr) / MIL_MM
    sp = rule("Spacing", "Safe Spacing")
    if sp and sp.get("tables"):
        rows, cols = sp["row"], sp["column"]
        tab = (sp["tables"].get("1") or {}).get("content") or []

        def get(a, b):
            i, j = rows.index(a), cols.index(b) if b in cols else None
            if j is None or i >= len(tab):
                return None
            r = tab[i]
            if j < len(r):
                return r[j]
            i2, j2 = rows.index(b), cols.index(a) if a in cols else None  # lower triangle: swap
            return tab[i2][j2] if j2 is not None and i2 < len(tab) and j2 < len(tab[i2]) else None
        tt = get("Track", "Track")
        if tt is not None:
            out["track_track_mil"] = mm(tt, sp) / MIL_MM
        cu = [get(a, b) for a in _COPPER for b in _COPPER]
        cu = [v for v in cu if v is not None]
        if cu:
            out["copper_clear_mil"] = mm(max(cu), sp) / MIL_MM  # one DSN clearance has to satisfy every copper pair
        tp = get("SMD Pad", "Track")
        if tp is not None:
            out["track_pad_mil"] = mm(tp, sp) / MIL_MM
        ol = [get("Board Outline", c) for c in _COPPER]
        ol = [v for v in ol if v is not None]
        if ol:
            out["copper_to_outline_mm"] = mm(max(ol), sp)
        hole = [get("Hole", c) for c in _COPPER]
        hole = [v for v in hole if v is not None]
        if hole:
            out["hole_to_copper_mm"] = mm(max(hole), sp)
    via = rule("Physics", "Via Size")
    if via:
        f = via.get("form", {})
        if f.get("viaInnerdiameterMin") is not None:
            out["via_drill_min_mm"] = mm(f["viaInnerdiameterMin"], via)
        if f.get("viaOuterdiameterMin") is not None:
            out["via_diameter_min_mm"] = mm(f["viaOuterdiameterMin"], via)
    oth = rule("Spacing", "Other Spacing")
    if oth and oth.get("form", {}).get("hole2Hole") is not None:
        out["hole_to_hole_mm"] = mm(oth["form"]["hole2Hole"], oth)
    dp = rule("Physics", "Differential Pair")
    if dp:
        f = dp.get("form", {})
        w = ((f.get("strokeWidthTables") or {}).get("data") or {}).get("1") or {}
        s = ((f.get("diffPairSpacingTables") or {}).get("data") or {}).get("1") or {}
        if w.get("minValue") is not None:
            out["pair_width_min_mil"] = mm(w["minValue"], dp) / MIL_MM
        if s.get("minValue") is not None:
            out["pair_gap_min_mil"] = mm(s["minValue"], dp) / MIL_MM
    return {k: round(v, 3) for k, v in out.items()}


# item -> (label, fab value(layers, oz), unit, larger is stricter)
def _fab_items(layers: int, oz: float) -> dict:
    cap = capability(layers, oz)
    return {
        "track_min_mil": ("最小线宽", cap["min_width_mil"], "mil"),
        "track_track_mil": ("线到线", cap["min_space_mil"], "mil"),
        "track_pad_mil": ("线到焊盘", cap["pad_to_track_mm"] / MIL_MM, "mil"),
        "copper_to_outline_mm": ("铜到板边", cap["copper_to_edge_mm"], "mm"),
        "via_drill_min_mm": ("过孔最小孔径", cap["via"]["min_drill_mm"], "mm"),
        "via_diameter_min_mm": ("过孔最小外径", cap["via"]["min_diameter_mm"], "mm"),
        "hole_to_hole_mm": ("孔到孔", cap["via"]["hole_to_hole_mm"], "mm"),
    }


def effective(layers: int = 4, outer_oz: float = 1.0, editor: dict | None = None) -> dict:
    """The limits routing has to keep: the stricter of the fab and (when given) the editor's DRC rules."""
    cap = capability(layers, outer_oz)
    ed = editor or {}
    width = max(cap["min_width_mil"], ed.get("track_min_mil", 0))
    space = max(cap["min_space_mil"], ed.get("track_track_mil", 0))
    return {"min_width_mil": width, "min_space_mil": space,
            "copper_clear_mil": max(space, ed.get("copper_clear_mil", 0), cap["pad_to_track_mm"] / MIL_MM),
            "pair_width_min_mil": max(width, ed.get("pair_width_min_mil", 0)),
            "pair_gap_min_mil": max(space, ed.get("pair_gap_min_mil", 0)),
            "source": "fab + editor DRC" if editor else "fab"}


def check(editor: dict, layers: int = 4, outer_oz: float = 1.0) -> list[dict]:
    """Item by item: fab capability vs the editor's DRC rule. stricter = the editor asks for more than the fab
    needs (routing must follow the editor); looser = the editor DRC lets through what the fab cannot make."""
    rows = []
    for key, (label, fv, unit) in _fab_items(layers, outer_oz).items():
        ev = editor.get(key)
        if ev is None:
            rows.append({"item": key, "label": label, "unit": unit, "fab": round(fv, 3), "editor": None,
                         "verdict": "missing"})
            continue
        d = ev - fv
        tol = 0.05 if unit == "mil" else 0.002
        verdict = "same" if abs(d) <= tol else ("stricter" if d > 0 else "looser")
        rows.append({"item": key, "label": label, "unit": unit, "fab": round(fv, 3), "editor": round(ev, 3),
                     "effective": round(max(ev, fv), 3), "verdict": verdict})
    return rows
