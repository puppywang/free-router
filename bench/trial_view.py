"""Write an offline, interactive view of an independently audited route-pairs trial."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path

from free_router.io_easyeda import EASYEDA_LAYER, load_workdir

from .audit_pair_trial import digest, read, require, verify_files
from .audit_stitches import path_digest


def reference_site(board, limit, expected):
    """Locate the limiting track segment and reconstruct the required centreline envelope."""
    from free_router.model import is_gnd
    from free_router.spacing import octagonal_track_gap, trace
    from free_router.via_relief import hole

    groups = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
    holes = [hole(v) for v in board.vias if not is_gnd(v.net)]
    best = site = None
    for s in board.segs:
        if s.net not in groups:
            continue
        wire = trace(s)
        for v in holes:
            if groups.get(v.net) == groups[s.net]:
                continue
            gap = octagonal_track_gap(wire, v)
            key = [gap, s.net, v.net, list(v.points[0]), s.layer]
            if best is None or key < best:
                best = key
                site = dict(
                    track=s.net,
                    via=v.net,
                    at=v.points[0],
                    points=wire.points,
                    layer=s.layer,
                    measured=gap,
                    limit=limit,
                    radius=limit + v.radius + wire.radius,
                )
    require(
        limit > 0 and best == expected and (best is None or best[0] >= limit - 1e-7), "Unverified envelope"
    )
    return site


def payload(folder, review):
    report = read(folder / "report.json")
    require(report.get("accepted") and review["trial"] == folder.name, "Wrong trial")
    verify_files(report["outputs"], folder)
    require(digest(folder / "tracks.json") == review["sha256"], "Different audited copper")
    require(report.get("placements", []) == review.get("placements", []), "Different audited placement")
    negotiation = review.get("negotiation") or {}
    exchanges = negotiation.get("exchanges", [])
    if negotiation.get("exchange"):
        exchanges = [negotiation]
    signal_events = [s["stitch_exchange"] for s in report.get("signals", ()) if "stitch_exchange" in s]
    require(signal_events == [e["exchange"] for e in exchanges], "Different signal exchange")
    for stage in (
        "return_guard",
        "reference_fit",
        "prefix_fit",
        "transition_fit",
        "layer_fit",
        "return_exchange",
        "return_balance",
        "return_corridor",
        "pair_via_slides",
        "return_corner",
    ):
        if not report.get(stage):
            require(not review.get(stage), "Unexpected return assignment")
            continue
        check = review.get(stage) or {}
        require(
            all(check.get(k) == v for k, v in report[stage].items()) and check.get("readings"),
            "Missing verified return assignment",
        )
    data = geometry(folder, review)
    if report.get("options", {}).get("octagonal_reference"):
        require(report.get("reference_search") == review.get("reference_search"), "Changed reference retry")
        data["reference_search"] = review.get("reference_search")
        data["envelope"] = reference_site(
            load_workdir(folder),
            report["options"]["reference_gap"],
            review.get("octagonal_reference_minimum_mil"),
        )
    refit = negotiation.get("refit")
    if report.get("pocket_refit"):
        require(
            refit and all(refit[k] == value for k, value in report["pocket_refit"].items()),
            "Different replacement signal",
        )
    else:
        require(not refit, "Unexpected replacement signal")
    for i, item in enumerate(negotiation.get("pockets", [])):
        change = refit if refit and refit["signal"] == item["signal"] else None
        if not change and not item.get("via_retained"):
            continue
        key = "pocket" if i == 0 else f"pocket-{i + 1}"
        require(
            any(
                s["name"] == item["signal"]
                and "track_pocket" in s
                and all(item[k] == v for k, v in s["track_pocket"].items())
                for s in report["signal_searches"]
            ),
            "Different via clearance evidence",
        )
        data.setdefault("pockets", {})[key] = dict(item, refit=change)
    repairs = negotiation.get("ground_repairs", [])
    require(len(repairs) == len(report.get("ground_repairs", [])), "Missing plane exit review")
    for i, item in enumerate(repairs):
        proof = report["ground_repairs"][i]
        require(all(item[k] == v for k, v in proof.items()), "Different ground repair evidence")
        key = "ground" if i == 0 else f"ground-{i + 1}"
        data.setdefault("repairs", {})[key] = item
    choice = review.get("layout_comparison") or {}
    if choice.get("discarded") and choice["chosen"] == "centred":
        require(choice == report.get("layout_comparison"), "Different placement retries")
        dx, dy = choice["placement"]["delta_mil"]
        attempts = []
        for item in choice["discarded"]:
            x, y = item["placement"]["delta_mil"]
            attempts.append(dict(previous=[x, y], offset=[x - dx, y - dy], reasons=list(item["rejected"])))
        data["backoff"] = dict(
            refs=choice["placement"]["refs"],
            steps=attempts,
            before=choice["original"]["series_mm"],
            after=choice["alternative"]["series_mm"],
        )
    if gap := review.get("minimum_track_to_unrelated_non_ground_via_mil"):
        data["clearance"] = dict(
            measured=gap[0], track=gap[1], via=gap[2], limit=report["options"]["reference_gap"]
        )
    for i, entry in enumerate(exchanges):
        event = entry["exchange"]
        records = {t["name"]: t["moves"] for t in report["pairs"]}
        sites = []
        moves = entry.get("final_moves", [x["move"] for x in event["installed"]])
        for x, j in zip(event["installed"], moves, strict=True):
            if j is None:
                continue
            m = records[x["owner"]][j]
            require(
                m["net"] == x["ground"]
                and m["reason"] == "stitch"
                and any(n == m["net"] and [a, b] == m["after"] for n, a, b, *_ in data["holes"]),
                "Unverified final ground position",
            )
            sites.append(m["after"])
        key = "exchange" if i == 0 else f"exchange-{i + 1}"
        data.setdefault("exchanges", {})[key] = dict(event, sites=sites, cuts=negotiation["selective"])
    for cut in negotiation.get("selective", []):
        if not cut.get("witnesses"):
            continue
        log = next(
            s
            for s in reversed(report["signal_searches"])
            if s.get("name") == cut["failed"] and s.get("round") == cut["round"] and "path_cut" in s
        )
        proof = log["path_cut"]
        require(
            path_digest(proof) == cut["proof_sha256"]
            and proof["candidates"] == cut["candidates"]
            and log["rollback"] == cut["released"]
            and log["retained"] == cut["retained"],
            "Different rollback evidence",
        )
        cuts = data.setdefault("cuts", {})
        key = "cut" if not cuts else f"cut-{len(cuts) + 1}"
        cuts[key] = dict(
            cut,
            old_lines=[s for s in proof["old_lines"] if s["net"] in cut["released"]],
            old_vias=[s for s in proof["old_vias"] if s["net"] in cut["released"]],
        )
    return data


def layer_lengths(board, pairs):
    """Recompute P/N centreline lengths on each layer, independently of the barrel contribution."""
    by_net = {}
    for s in board.segs:
        by_net.setdefault(s.net, Counter())[s.layer] += s.length
    result = {}
    for key, row in pairs.items():
        p, n = (by_net[row["path"][leg]["net"]] for leg in ("p", "n"))
        layers = {
            layer: [p[layer] * 0.0254, n[layer] * 0.0254] for layer in board.layers if p[layer] or n[layer]
        }
        delta = sum(abs(a - b) for a, b in layers.values()) * 0.5
        if "layer_mismatch_mm" in row:
            require(abs(row["layer_mismatch_mm"] - delta) <= 0.0050001, "Different layer lengths on " + key)
        result[key] = dict(by_layer_mm=layers, mismatch_mm=delta)
    return result


def calibrated_sites(board, review):
    """Locate the closest ground land and each pair's closest approach to a foreign via void."""
    from free_router.copper import _pt_seg_dist
    from free_router.plane_feedback import review as check

    data = review.get("plane_feedback")
    if not data:
        return
    cfg = board.source.get("plane_feedback")
    require(
        cfg and data == {"profile": cfg, **check(board, cfg)} and data["passed"],
        "Different plane profile",
    )
    clearance = cfg["clearance_mil"]
    foreign = [(j, v) for j, v in enumerate(board.vias) if v.net != cfg["net"]]
    ground, via, index = min(
        (math.hypot(v.x - g.x, v.y - g.y) - (g.d + v.d) / 2 - clearance, j, i)
        for i, g in enumerate(board.vias)
        if g.net == cfg["net"]
        for j, v in foreign
    )
    sites = [{"via": via, "ground": index, "margin": ground}]
    for dp in board.diff_pairs:
        nets = {dp["p"], dp["n"]}
        best = None
        for i, s in enumerate(board.segs):
            if s.net not in nets:
                continue
            for j, v in foreign:
                if v.net == s.net:
                    continue
                dist, _ = _pt_seg_dist(v.x, v.y, s.x1, s.y1, s.x2, s.y2)
                edge = dist - v.d / 2 - clearance - s.w / 2
                row = edge, j, i, edge + s.w / 2
                if best is None or row < best:
                    best = row
        if best:
            edge, j, i, centre = best
            sites.append(
                {
                    "via": j,
                    "pair": dp["name"],
                    "segment": i,
                    "margin": edge,
                    "centre": centre,
                }
            )
    return {
        "gap": clearance,
        "ground_net": cfg["net"],
        "sites": sorted(sites, key=lambda r: r["margin"]),
        "ground_count": data["ground_vias"],
        "ground_margin": ground,
        "full": cfg.get("full_width", False),
    }


def geometry(folder, review):
    """Build a view only after the corresponding job has verified its artifacts."""
    b = load_workdir(folder)
    pairs = {}
    for key, pair in review["pairs"].items():
        path = pair["path"]
        pairs[key] = [["", path["p"], path["n"], path["skew_mm"], pair["max_skew_mm"]]]
    for key, pair in review["branches"].items():
        pairs[key] = [
            [kind, pair["paths"]["p"][kind], pair["paths"]["n"][kind], skew, pair["max_skew_mm"]]
            for kind, skew in pair["skew_mm"].items()
        ]
    shapes = []
    for pad in b.pads:
        for g in pad.geometry:
            if not g.copper_known or g.kind not in ("polygon", "circle", "rect", "path"):
                raise ValueError("Unsupported pad shape " + pad.key)
            shapes.append([pad.net, g.layer, pad.key, g.points, g.radius])
    require(not b.arcs and not any(s.arc >= 0 for s in b.segs), "Straight copper only")
    checks = {
        k: [len(r["unconnected"]), sum(r["violations"].values())] for k, r in review["freerouting"].items()
    }
    return dict(
        bounds=b.outline,
        layers=b.layers,
        nets=sorted(n for n in b.nets() if n),
        wires=[[s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w] for s in b.segs],
        holes=[[v.net, v.x, v.y, v.d, v.drill] for v in b.vias],
        pads=shapes,
        pairs=pairs,
        layer_lengths=layer_lengths(b, review["pairs"]),
        branches={
            key: {
                k: pair[k]
                for k in (
                    "planar_total_skew_mm",
                    "planar_limit_mm",
                    "layer_mismatch_mm",
                    "unpaired_vias",
                    "uncoupled_mid_mm",
                )
                if k in pair
            }
            for key, pair in review["branches"].items()
        },
        checks=checks,
        alignments=review.get("alignments", [review["alignment"]] if review.get("alignment") else []),
        moves=[
            dict(
                ref=m["ref"],
                side=b.comps[m["ref"]].side,
                box=b.comps[m["ref"]].bbox,
                dx=m["move"]["x"] - m["before"]["x"],
                dy=m["move"]["y"] - m["before"]["y"],
            )
            for m in review.get("placements", [])
        ],
        returns=review["returns"],
        adjustments=review.get("return_adjustments", []),
        exchange=dict(review["return_exchange"], layerNames=EASYEDA_LAYER)
        if review.get("return_exchange")
        else None,
        balance=review.get("return_balance"),
        corridor=review.get("return_corridor"),
        slides=review.get("pair_via_slides"),
        corner=review.get("return_corner"),
        return_guard=review.get("return_guard"),
        reference_fit=review.get("reference_fit"),
        prefix_fit=review.get("prefix_fit"),
        transition_fit=review.get("transition_fit"),
        layer_fit=review.get("layer_fit"),
        sha=review["sha256"],
        trial=folder.name,
        **({"antipads": calibrated_sites(b, review)} if review.get("plane_feedback") else {}),
        ground=review.get("ground_fanout", {}),
        channels=review["channels"],
    )


def compare(after, before):
    """Only compare the same layout with all other copper frozen."""
    for key in ("bounds", "layers", "pads", "nets"):
        require(after[key] == before[key], "Mismatched layout or stack")
    require(after["pairs"].keys() == before["pairs"].keys(), "Different audited pairs")
    changed = sorted(k for k, rows in after["pairs"].items() if rows != before["pairs"][k])
    if (
        not after.get("return_guard")
        and not after.get("reference_fit")
        and not after.get("prefix_fit")
        and not after.get("transition_fit")
        and not after.get("layer_fit")
        and (plan := after.get("exchange"))
    ):
        require(
            before["sha"] == plan["before_sha256"]
            and not changed
            and before["moves"] == after["moves"]
            and len(before["holes"]) == len(after["holes"]),
            "Different return exchange baseline",
        )
        signals = {e["signal"] for e in plan["events"]}
        for key in ("holes", "wires"):
            prior = Counter(tuple(v) for v in before[key] if v[0] not in signals)
            current = Counter(tuple(v) for v in after[key] if v[0] not in signals)
            if key == "holes":
                for event in plan["events"]:
                    matches = [
                        v for v in current if v[0] == event["ground"] and list(v[1:3]) == event["site"]
                    ]
                    require(len(matches) == 1 and current[matches[0]] == 1, "Different new return via")
                    del current[matches[0]]
            require(current == prior, "Nonparticipant changed in return exchange")
        return sorted(signals)
    geometry = (
        after.get("return_guard")
        or after.get("reference_fit")
        or after.get("prefix_fit")
        or after.get("transition_fit")
        or after.get("layer_fit")
        or after.get("corner")
        or after.get("slides")
    )
    if joint := geometry or after.get("corridor"):
        require(
            before["sha"] == joint["before_sha256"],
            "Compare the paired reroute against its immediate baseline",
        )
        wires = list(after["wires"])
        holes = list(after["holes"])

        def wire(row):
            return [row[0], EASYEDA_LAYER[row[1]], *row[2:]]

        if geometry and "added" in geometry:
            extra = [wire(row) for row in geometry["added"]]
            require(extra and wires[-len(extra) :] == extra, "Unmatched transition extensions")
            del wires[-len(extra) :]
        for edit in geometry["lines"] if geometry else joint["edits"]:
            i = edit["index"]
            require(wires[i] == wire(edit["after"]), "Unmatched trace reroute")
            wires[i] = wire(edit["before"])
        if geometry:
            for edit in geometry["vias"]:
                j = edit["index"]
                require(holes[j] == edit["after"], "Unexpected paired via")
                holes[j] = edit["before"]
            expected = (
                [geometry["pair"]] if "pair" in geometry else sorted({g["pair"] for g in geometry["groups"]})
            )
        else:
            j = joint["via_index"]
            require(holes[j] == joint["after"], "Unmatched shared return")
            holes[j] = joint["before"]
            expected = [joint["blocker"]]
        if after.get("return_guard") or after.get("reference_fit"):
            # A translated bend can leave both measurable paths numerically identical.
            names = {row["after"][0] for row in geometry["lines"]}
            edited = sorted(
                k for k, items in after["pairs"].items() if any(s["net"] in names for s in items[0][1:3])
            )
            require(edited == expected and set(changed) <= set(edited), "Unrelated local repair")
            changed = edited
            signals = sorted(row["net"] for row in geometry.get("slides", ()))
            if signals:
                require(set(signals) <= names, "Missing signal slide")
                changed = expected = sorted(edited + signals)
        require(
            changed == expected
            and after["moves"] == before["moves"]
            and wires == before["wires"]
            and holes == before["holes"],
            "Unexpected copper or placement change",
        )
        return expected if geometry else [joint["target"], joint["blocker"]]
    if plan := after.get("balance"):
        holes = [list(v) for v in after["holes"]]
        for m in plan["changes"]:
            hole = holes[m["via_index"]]
            require(hole[:3] == [m["net"], *m["after"]], "Unmatched return assignment")
            hole[1:3] = m["before"]
        after = dict(after, holes=holes)
        if before["sha"] == plan["before_sha256"]:
            require(
                not changed
                and after["wires"] == before["wires"]
                and holes == before["holes"]
                and after["moves"] == before["moves"],
                "Nonreturn copper or placement changed",
            )
            return sorted(
                {
                    key
                    for key, rows in after["pairs"].items()
                    if any(
                        t["net"] in (rows[0][1]["net"], rows[0][2]["net"])
                        and t["new_mil"] < t["old_mil"] - 1e-6
                        for t in plan["readings"]
                    )
                }
            )
    nets = {row[leg]["net"] for k in changed for row in after["pairs"][k] for leg in (1, 2)}
    for key in ("wires", "holes"):

        def fixed(data):
            return Counter(tuple(row) for row in data[key] if row[0] not in nets)

        current = fixed(after)
        if key == "holes":
            for move in reversed(after["adjustments"]):
                matching = [
                    v for v, c in current.items() if c == 1 and v[:3] == (move["net"], *move["after"])
                ]
                require(len(matching) == 1 and move["pair"] in changed, "Missing adjusted return")
                via = matching[0]
                del current[via]
                current[(via[0], *move["before"], *via[3:])] += 1
        require(current == fixed(before), "Copper outside compared pairs and declared returns has changed")
    require(changed, "No difference in audited pair paths")
    return changed


def pair_changes(before, after):
    """Expose local tradeoffs hidden by a better whole-board maximum."""

    def values(view, name):
        row = view["pairs"][name][0]
        p, n = row[1:3]
        nets = {p["net"], n["net"]}
        distances = [
            r["nearest_mil"] for r in view["returns"] if r["net"] in nets and r["nearest_mil"] is not None
        ]
        result = dict(
            length_mm=max(p["mm"], n["mm"]),
            skew_mm=row[3],
            layer_mm=view["layer_lengths"][name]["mismatch_mm"],
            return_mil=max(distances, default=0.0),
            vias=p["vias"] + n["vias"],
        )
        if "peaks" in view:
            result["peak_mm"] = view["peaks"].get(name, 0.0)
        return result

    changes = {}
    for key in sorted(after["layer_lengths"]):
        a, b = values(before, key), values(after, key)
        increases = {metric: [a[metric], v] for metric, v in b.items() if v > a[metric] + 1e-6}
        if increases:
            changes[key] = increases
    return changes


def _peaks(view, folder, review, path):
    from free_router.pair_path import transition_profile

    require(digest(path) in read(folder / "report.json")["inputs"].values(), "Wrong comparison layer heights")
    z, board = read(path), load_workdir(folder)
    view["peaks"] = {
        k: transition_profile(board, row["path"], z)["peak_mm"] for k, row in review["pairs"].items()
    }


def strict_view(after, before):
    """Switch between audited whole routes, never treat them as a local edit."""
    decision = after.get("reference_search") or {}
    choice = decision.get("comparison") or {}
    require(
        decision.get("mode") == "compared"
        and before["sha"] == choice.get("strict_sha256")
        and before.get("envelope")
        and before["envelope"]["limit"] == after["envelope"]["limit"]
        and all(after[k] == before[k] for k in ("bounds", "layers", "pads", "nets", "moves"))
        and after["pairs"].keys() == before["pairs"].keys(),
        "Different strict trial or layout",
    )
    for board, values in ((after, choice["selected"]), (before, choice["strict"])):
        require(len(board["holes"]) == values["vias"], "Wrong strict view hole count")
    changed = sorted(k for k, rows in after["pairs"].items() if rows != before["pairs"][k])
    return dict(
        before=before, after=after, changed=changed, choice=choice, increases=pair_changes(before, after)
    )


def sequence(stages):
    """Check each adjacent copper comparison before joining the measured transitions."""
    readings = {}
    changed = set()
    for before, after in zip(stages, stages[1:]):
        changed.update(compare(after, before))
        plan = (
            after.get("return_guard")
            or after.get("reference_fit")
            or after.get("prefix_fit")
            or after.get("transition_fit")
            or after.get("layer_fit")
            or after.get("exchange")
            or after.get("corner")
            or after.get("slides")
            or after.get("corridor")
            or after.get("balance")
        )
        require(plan and plan["before_sha256"] == before["sha"], "Missing intermediate return stage")
        next_rows = {}
        for r in plan["readings"]:
            prev = r.get("before_at", r["at"])
            item = dict(r, before_at=prev)
            if readings:
                earlier = readings.get((r["net"], tuple(prev), r["reference"]))
                require(
                    earlier
                    and earlier["after"] == r["before"]
                    and abs(earlier["new_mil"] - r["old_mil"]) < 1e-6,
                    "Return measurements disagree at an intermediate transition",
                )
                item.update(
                    before_at=earlier["before_at"], before=earlier["before"], old_mil=earlier["old_mil"]
                )
            key = (r["net"], tuple(r["at"]), r["reference"])
            require(key not in next_rows, "Duplicate measured transition")
            next_rows[key] = item
        require(
            next_rows and (not readings or len(next_rows) == len(readings)), "Missing reference measurements"
        )
        readings = next_rows
    return dict(
        before=stages[0],
        after=stages[-1],
        changed=sorted(changed),
        total=dict(before_sha256=stages[0]["sha"], readings=list(readings.values()), count=len(stages) - 1),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--routed", type=Path, required=True)
    p.add_argument("--review", type=Path, required=True)
    p.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("ROUTED", "REVIEW"),
        help="compare with an audited board on the same fixed layout",
    )
    p.add_argument("--layer-z", type=Path, help="include individual accumulated via differences in --strict")
    p.add_argument(
        "--strict",
        nargs=2,
        type=Path,
        metavar=("ROUTED", "REVIEW"),
        help="compare the retained strict-route candidate with the selected route",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--through",
        nargs=2,
        type=Path,
        action="append",
        metavar=("ROUTED", "REVIEW"),
        help="intermediate audited return stage, earliest first",
    )
    args = p.parse_args()
    if args.layer_z and not args.strict:
        p.error("--layer-z requires --strict")
    if args.strict and (args.compare or args.through):
        p.error("--strict compares two complete routes, incompatible with local edit sequences")
    if args.through and not args.compare:
        p.error("--through requires --compare")
    after = payload(args.routed, read(args.review))
    data = dict(after=after)
    if args.strict:
        strict_review = read(args.strict[1])
        before = payload(args.strict[0], strict_review)
        if args.layer_z:
            _peaks(before, args.strict[0], strict_review, args.layer_z)
            _peaks(after, args.routed, read(args.review), args.layer_z)
        data = strict_view(after, before)
    if args.compare:
        before = payload(args.compare[0], read(args.compare[1]))
        if args.through:
            middle = [payload(folder, read(review)) for folder, review in args.through]
            data = sequence([before, *middle, after])
        else:
            data.update(before=before, changed=compare(after, before))
    render(data, args.out)


def render(data, out):
    page = Path(__file__).with_name("trial-view.html").read_text(encoding="utf-8")
    text = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    with out.open("x", encoding="utf-8") as f:
        f.write(page.replace("/*BOARD_DATA*/null", text))


if __name__ == "__main__":
    main()
