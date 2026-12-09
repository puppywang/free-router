"""Report writers: full JSON, compact agent summary (Markdown), and run-to-run diff."""
from __future__ import annotations

import json
import os

import numpy as np

MIL2MM = 0.0254


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items() if not k.startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    return o


def issue_key(i: dict) -> str:
    """Stable identity of an issue across runs (ids are re-numbered every run)."""
    k = i["kind"]
    d = i.get("detail", {})
    if k in ("decap_loop", "pin_escape"):
        return f"{k}:{d.get('part')}" + (f":{d['side']}" if d.get("side") else "")
    if k == "constraint" and d.get("constraint"):
        return f"{k}:{d['constraint']}"
    if k == "crossing" and d.get("bundle"):
        return f"{k}:{'-'.join(d['bundle'])}"
    if k == "detour":
        return f"{k}:{d.get('source', 'routed')}:{'+'.join(sorted(i.get('nets', []))[:3])}"
    if k == "congestion":
        top = sorted(b["ref"] for b in i.get("blame", [])[:2])
        return f"{k}:{d.get('source')}:{'+'.join(top)}"
    if i.get("nets"):
        return f"{k}:{'+'.join(sorted(i['nets'])[:3])}"
    return f"{k}:{'+'.join(sorted(b['ref'] for b in i.get('blame', [])[:2]))}"


def to_json(report: dict) -> dict:
    out = _clean(report)
    for i in out["issues"]:
        i["key"] = issue_key(i)
    return out


def write_report(report: dict, out_dir: str, top: int = 12) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    data = to_json(report)
    paths = {"json": os.path.join(out_dir, "report.json"), "summary": os.path.join(out_dir, "summary.md")}
    with open(paths["json"], "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    with open(paths["summary"], "w", encoding="utf-8") as f:
        f.write(summary_md(data, top))
    return paths


def _fmt_gain(g: dict) -> str:
    if not g:
        return ""
    parts = []
    if g.get("crossings"):
        parts.append(f"crossings {g['crossings']:+d}" if isinstance(g["crossings"], int) else f"crossings {g['crossings']:+g}")
    if g.get("mst_mm") and abs(g["mst_mm"]) >= 0.5:
        parts.append(f"wire {g['mst_mm']:+.1f} mm")
    if g.get("rudy_overflow") and abs(g["rudy_overflow"]) >= 0.01:
        parts.append(f"rudy overflow {g['rudy_overflow']:+.2f}")
    if "gr_overflow" in g:
        gr = []
        if abs(g["gr_overflow"]) >= 0.01:
            gr.append(f"overflow {g['gr_overflow']:+.2f}")
        if g.get("gr_vias"):
            gr.append(f"vias {g['gr_vias']:+d}")
        if abs(g.get("gr_wire_mm", 0)) >= 0.5:
            gr.append(f"wire {g['gr_wire_mm']:+.1f} mm")
        if g.get("gr_failed"):
            gr.append(f"failed nets {g['gr_failed']:+d}")
        parts.append("routed: " + (", ".join(gr) or "neutral"))
    return ", ".join(parts) or "neutral"


def _fmt_sugg(s: dict) -> str:
    a = s.get("action")
    if a in ("move", "move_rotate"):
        f = s.get("from")
        src = f"({f[0]}, {f[1]}) rot {f[2]} " if f else ""
        dmm = (s.get("dx", 0) ** 2 + s.get("dy", 0) ** 2) ** 0.5 * MIL2MM
        txt = f"{a} {s['ref']} {src}→ ({s['x']}, {s['y']}) rot {s['rot']} ({dmm:.1f} mm)"
        extra = []
        if "dist_after_mm" in s:
            extra.append(f"dist {s.get('dist_before_mm', '?')}→{s['dist_after_mm']} mm")
        if s.get("dist_to_crystal_mm") is not None:
            extra.append(f"{s['dist_to_crystal_mm']} mm to crystal")
        extra.append(_fmt_gain(s.get("gain", {})))
        if s.get("group"):
            extra.append(f"group {s['group']}")
        if not s.get("legal", True):
            extra.append(f"BLOCKED by {s.get('blocked_by')}")
        if s.get("conflicts_with"):
            extra.append(f"CONFLICTS with {', '.join(s['conflicts_with'])}")
        if s.get("depends_on"):
            extra.append(f"assumes {s['depends_on']} stays put")
        if s.get("tabu"):
            extra.append(f"TRIED BEFORE: {s['tabu']['verdict']} ({s['tabu']['source']}, {s['tabu']['time']})")
        return txt + " [" + "; ".join(e for e in extra if e) + "]"
    if a == "make_room":
        return f"make room for {s['ref']} near {s['near_pin']} (no legal spot now)"
    if a == "routing_setup":
        return f"routing setup for {s['net']}: {s['why']}"
    if a == "delete_copper":
        return f"delete stray {s['net']} copper in {s['rect']}"
    return json.dumps(s, ensure_ascii=False)


def summary_md(d: dict, top: int = 12) -> str:
    m = d["metrics"]
    p, r, s = m["placement"], m.get("routing"), m["semantic"]
    L = ["# free-router analysis", ""]
    L.append(f"units: mil, editor origin, y up · layers {', '.join(d['meta']['board']['layers'])} · "
             f"planes {d['meta']['board']['planes']} · fixed {', '.join(d['meta']['board']['fixed']) or '-'}")
    L.append("")
    L.append("## Metrics")
    L.append(f"- placement: {p['components']} parts, {p['routing_nets']} nets requiring traces, air-wire crossings **{p['crossings']}**, "
             f"MST {p['mst_mm']} mm, RUDY peak {p['rudy_peak']} / overflow {p['rudy_overflow']}")
    g = m.get("global_route")
    if g:
        L.append(f"- global route (estimate): {g['wire_mm']} mm, **{g['vias_signal']} signal vias** "
                 f"(+{g['vias_plane']} plane fan-out), overflow **{g['overflow']}** on {g['overflow_edges']} edges / "
                 f"{g['overflow_via_cells']} via cells, pin-access overflow {g['overflow_fanout']}, "
                 f"failed {len(g.get('failed_nets', []))}, util peak {g['util_peak']}")
    if r:
        vk = (f" ({r['vias_signal']} signal, {r['vias_plane_fanout']} plane fan-out, {r['vias_stitch']} stitching)"
              if "vias_signal" in r else "")
        L.append(f"- routing: {r['total_mm']} mm, **{r['vias']} vias**{vk}, unrouted **{r['unrouted']}**, dangling {r['dangling']}, "
                 f"detour p50/p90 {r['detour_p50']}/{r['detour_p90']}, copper util peak {r['routed_peak']}")
    L.append(f"- decaps: {s.get('decaps_far', 0)}/{s.get('decaps', 0)} beyond limit, median {s.get('decap_dist_p50_mm')} mm, "
             f"max {s.get('decap_dist_max_mm')} mm · crystal max {s.get('crystal_dist_max_mm')} mm · "
             f"diff pairs {s.get('diff_pairs')}, worst skew {s.get('diff_worst_skew_mm')} mm")
    si = m.get("si")
    if si:
        L.append(f"- signal integrity ({si.get('critical_nets')} critical nets): no reference {si['si_noref_mm']} mm "
                 f"(critical {si['si_noref_crit_mm']}), split crossings {si['si_split']} (critical {si['si_split_crit']}), "
                 f"slot crossings {si['si_slot']}, layer changes without return path **{si['si_return_missing']}**/"
                 f"{si['si_return_checked']}, stubs {si['si_stubs']} ({si['si_stub_mm']} mm), via stubs {si['si_via_stubs']}, "
                 f"diff layer mismatch {si['si_diff_layer_mm']} mm")
    L.append("")
    by_kind = {}
    for i in d["issues"]:
        by_kind[i["kind"]] = by_kind.get(i["kind"], 0) + 1
    L.append("## Issues (" + ", ".join(f"{k} {v}" for k, v in by_kind.items()) + ")")
    L.append("")
    for i in d["issues"][:top]:
        L.append(f"### {i['id']} {i['kind']} · severity {i['severity']}")
        if i.get("region"):
            L.append(f"- region {i['region']}")
        if i.get("nets"):
            L.append(f"- nets: {', '.join(i['nets'][:8])}" + (" …" if len(i["nets"]) > 8 else ""))
        det = {k: v for k, v in i.get("detail", {}).items()
               if k not in ("problems", "isolated_pads", "related_parts", "load_caps_dist_mm", "why", "events", "vias",
                            "stubs", "len_by_layer_mm", "unpaired_vias")}
        if i.get("detail", {}).get("problems"):
            L.append(f"- problems: {'; '.join(i['detail']['problems'])}")
        if i.get("detail", {}).get("why"):
            L.append(f"- why: {i['detail']['why']}")
        if det:
            L.append("- detail: " + ", ".join(f"{k}={v}" for k, v in det.items() if v is not None))
        bl = i.get("blame", [])[:5]
        if bl:
            L.append("- blame: " + "; ".join(f"{b['ref']}{' (fixed)' if b.get('fixed') else ''} {b['score']}: {b['why']}"
                                            for b in bl))
        for sg in i.get("suggestions", [])[:6]:
            L.append(f"  - {_fmt_sugg(sg)}")
        L.append("")
    if len(d["issues"]) > top:
        L.append(f"… {len(d['issues']) - top} more issues in report.json")
        L.append("")
    bd = d.get("bundle") or {}
    if bd.get("moves"):
        L.append(f"## Recommended bundle ({len(bd['moves'])} moves, jointly legal: {bd.get('legal')}, "
                 f"gain {_fmt_gain(bd.get('gain') or {})})")
        L.append("Picked greedily by issue severity, skipping conflicting, dependent, colliding or not-worth-it moves. "
                 "Pass `moves` as-is to `analyze --moves` / `pcb_flow_analyze {moves}` / `pcb_flow_apply_moves`.")
        L.append("")
        for m in bd["detail"]:
            f, t = m["from"], m["to"]
            L.append(f"- {m['issue']} {m['ref']}{' ' + m['value'] if m.get('value') else ''}: ({f['x']}, {f['y']}, {f['rot']}°) → "
                     f"({t['x']}, {t['y']}, {t['rot']}°), {m['delta_mm']} mm — {m['why']}")
        L.append("")
        L.append("```json")
        L.append(json.dumps(bd["moves"], ensure_ascii=False))
        L.append("```")
        sk = {}
        for x in bd.get("skipped", []):
            sk.setdefault(x["reason"], []).append(f"{x['issue']}/{x['ref']}")
        if sk:
            L.append("Not in the bundle: " + "; ".join(f"{k}: {', '.join(v[:8])}{' …' if len(v) > 8 else ''}"
                                                       for k, v in sk.items()))
        L.append("")
    cs = d.get("constraints") or {}
    rej, tabu = d.get("rejected_by_constraint") or [], d.get("tabu") or []
    if cs.get("accepted") or rej or tabu:
        L.append(f"## Accepted constraints ({cs.get('accepted', 0)}): {cs.get('violations', 0)} violated, "
                 f"penalty {cs.get('penalty_mil') or 0} mil (issues `CN*`)")
        for w in cs.get("warnings", [])[:5]:
            L.append(f"- warning: {w}")
        if rej:
            L.append(f"- rejected (would violate a constraint): " + "; ".join(
                f"{x.get('issue')}/{x['ref']} → {', '.join(v['constraint'] for v in x['violates'])}" for x in rej[:10])
                     + (" …" if len(rej) > 10 else ""))
        if tabu:
            L.append(f"- tried before (history): " + "; ".join(
                f"{x.get('issue')}/{x['ref']} {x['verdict']} → {x['action']}" for x in tabu[:10])
                     + (" …" if len(tabu) > 10 else ""))
        L.append("")
    rules = d.get("rules_proposed", [])
    if rules:
        L.append(f"## Proposed rules ({len(rules)}; accept with `free-router rules accept --ids ...`)")
        groups = {}
        for ru in rules:
            groups.setdefault(ru["type"], []).append(ru)
        rid = lambda x: f"{x['id']} " if x.get("id") else ""
        for t, rs in groups.items():
            if t == "near":
                L.append(f"- near ({len(rs)}): " + ", ".join(f"{rid(x)}{x['ref']}→{x['pin']}≤{x['max_mil']:g}"
                                                            for x in rs[:20]) + (" …" if len(rs) > 20 else ""))
            elif t == "orient":
                L.append("- orient: " + ", ".join(f"{rid(x)}{x['ref']}={x['allowed']}" for x in rs))
            elif t == "keepout":
                L.append("- keepout: " + "; ".join(f"{rid(x)}{x['except_nets_of']} band {x['rect']}" for x in rs))
            elif t == "reserve_channel":
                L.append("- reserve_channel: " + "; ".join(
                    f"{rid(x)}{x['region']} ≥{x['min_width_mil']} mil ({len(x['nets'])} nets)" for x in rs))
            elif t == "plane_fanout":
                L.append("- plane_fanout: " + ", ".join(f"{rid(x)}{x['net']}→{'/'.join(x['layers'])}" for x in rs))
            elif t == "diff_pair":
                L.append("- diff_pair: " + ", ".join(f"{rid(x)}{x['p']}/{x['n']}" for x in rs))
            else:
                L.append(f"- {t}: " + ", ".join(rid(x).strip() or "?" for x in rs))
        if d.get("rules_already_accepted"):
            L.append(f"- not repeated (already accepted): {len(d['rules_already_accepted'])}")
        L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------- diff
def diff_reports(a: dict, b: dict) -> dict:
    """a = previous run, b = current run (both report.json dicts)."""
    def flat(m, prefix=""):
        out = {}
        for k, v in (m or {}).items():
            if isinstance(v, dict):
                out.update(flat(v, f"{prefix}{k}."))
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                out[f"{prefix}{k}"] = v
        return out

    routed_a = a["metrics"].get("routing") is not None
    routed_b = b["metrics"].get("routing") is not None
    comparable = routed_a == routed_b
    ma, mb = a.get("meta", {}), b.get("meta", {})
    checks_a, checks_b = set(ma.get("checks") or P1_CHECKS), set(mb.get("checks") or P1_CHECKS)
    eng_a = ma.get("engine") or ("global" if "global_route" in a["metrics"] else "proxy")
    eng_b = mb.get("engine") or ("global" if "global_route" in b["metrics"] else "proxy")
    same_tool = checks_a == checks_b and eng_a == eng_b
    noise = ("global_route.seconds", "global_route.iterations", "global_route.overflow_first_pass")
    fa = {k: v for k, v in flat(a["metrics"]).items() if k not in noise}
    fb = {k: v for k, v in flat(b["metrics"]).items() if k not in noise}
    if not comparable:  # routed vs pre-route (e.g. a what-if move set): compare placement-level facts only
        fa = {k: v for k, v in fa.items() if not k.startswith("routing.") and k != "semantic.diff_worst_skew_mm"}
        fb = {k: v for k, v in fb.items() if not k.startswith("routing.") and k != "semantic.diff_worst_skew_mm"}
    metrics = {k: {"before": fa.get(k), "after": fb.get(k),
                   "delta": round(fb[k] - fa[k], 3) if k in fa and k in fb else None}
               for k in sorted(set(fa) | set(fb)) if fa.get(k) != fb.get(k)}
    keep_r = (lambda i: True) if comparable else (lambda i: not _routing_dependent(i))
    common = checks_a & checks_b

    def keep(i):
        if i["kind"] not in common:
            return False
        # congestion / detour estimates come from different engines: not comparable
        if eng_a != eng_b and i["kind"] in ("congestion", "detour") and i.get("detail", {}).get("source") != "routed":
            return False
        return keep_r(i)
    ka = {i.get("key") or issue_key(i): i for i in a["issues"] if keep(i)}
    kb = {i.get("key") or issue_key(i): i for i in b["issues"] if keep(i)}
    new_checks = [{"key": i.get("key") or issue_key(i), "id": i["id"], "severity": i["severity"]}
                  for i in b["issues"] if i["kind"] not in checks_a]
    resolved = [{"key": k, "was": ka[k]["id"], "severity": ka[k]["severity"]} for k in ka if k not in kb]
    new = [{"key": k, "id": kb[k]["id"], "severity": kb[k]["severity"]} for k in kb if k not in ka]
    changed = []
    for k in ka.keys() & kb.keys():
        ds = round(kb[k]["severity"] - ka[k]["severity"], 3)
        if abs(ds) >= 0.02:
            changed.append({"key": k, "id": kb[k]["id"], "before": ka[k]["severity"], "after": kb[k]["severity"], "delta": ds})
    changed.sort(key=lambda c: c["delta"])
    sev = lambda d: round(sum(i["severity"] for i in d.values()), 3)
    notes = []
    if not comparable:
        notes.append("routed vs pre-route: routing metrics and routing-dependent issues excluded")
    if not same_tool:
        notes.append(f"analyzer differs ({ma.get('phase', '?')}/{eng_a} → {mb.get('phase', '?')}/{eng_b}): issues of "
                     "checks only one side has, and estimate-based congestion/detour, are excluded from the totals")
    return {"comparable": comparable, "same_tool": same_tool,
            "versions": {"before": f"{ma.get('phase')} {ma.get('version')}", "after": f"{mb.get('phase')} {mb.get('version')}"},
            "note": "; ".join(notes) or None,
            "metrics": metrics, "resolved": resolved, "new": new, "changed": changed, "new_checks": new_checks,
            "total_severity": {"before": sev(ka), "after": sev(kb), "delta": round(sev(kb) - sev(ka), 3)}}


P1_CHECKS = ("unrouted", "dangling_copper", "congestion", "crossing", "pin_escape", "decap_loop", "crystal",
             "diffpair", "detour")


def _routing_dependent(i: dict) -> bool:
    k, src = i["kind"], i.get("detail", {}).get("source")
    if k in ("detour", "congestion"):
        return src in (None, "routed")
    return k in ("unrouted", "dangling_copper", "diffpair", "plane_net_traces") or k.startswith("si_")


def diff_md(dd: dict) -> str:
    L = ["# free-router diff", ""]
    t = dd["total_severity"]
    L.append(f"total severity {t['before']} → {t['after']} ({t['delta']:+})")
    if dd.get("versions"):
        L.append(f"analyzer: {dd['versions']['before']} → {dd['versions']['after']}")
    if dd.get("note"):
        L.append(f"note: {dd['note']}")
    L.append("")
    L.append("## Metrics changed")
    for k, v in dd["metrics"].items():
        dl = f" ({v['delta']:+g})" if v["delta"] is not None else ""
        L.append(f"- {k}: {v['before']} → {v['after']}{dl}")
    for name in ("resolved", "new", "changed", "new_checks"):
        L.append("")
        L.append(f"## {name} ({len(dd[name])})")
        for x in dd[name]:
            L.append("- " + ", ".join(f"{k}={v}" for k, v in x.items()))
    return "\n".join(L) + "\n"
