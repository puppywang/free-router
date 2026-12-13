"""Replay two tree jobs and compare a through / switched-pair exchange at one placement."""

import argparse
from pathlib import Path

from free_router.io_easyeda import load_workdir
from free_router.link_job import digest, read, require, save

from . import audit_trees, trial_view


def _measure(board, review, meta):
    info = review["improvement"]
    connector = meta["connector"]
    branch = info["trees"][meta["branch"]]
    transit = info["buses"][meta["bus"]]
    routed = {}
    for key, pair in (("branch", branch), ("through", transit)):
        names = [pair[k]["net"] for k in ("p", "n")]
        lengths = [sum(s.length for s in board.segs if s.net == n) * 0.0254 for n in names]
        vias = [sum(v.net == n for v in board.vias) for n in names]
        require(vias[0] == vias[1] and (key == "branch" or vias[0] == 0), "Asymmetric or nonplanar replacement")
        measure = info["pair_comparison"][names[0]]["after"]
        require(
            not measure["unpaired"] and not measure["missing_p"] and not measure["missing_n"],
            "Return regression",
        )
        routed[key] = dict(nets=names, lengths_mm=lengths, uncoupled_mm=measure["uncoupled_mm"], vias=vias)
    routed.update(
        wire_mm=sum(sum(r["lengths_mm"]) for r in routed.values()),
        connector=connector,
        connector_delta_mm=abs(branch["connector_delta_mm"]),
        tuning_mm=abs(review["search"][connector]["connector_balance"].get("before_mm", 0)),
        board=info["after"],
        contact_max_mm=max(
            path["skew_mm"] for rows in info["contacts"]["after"].values() for path in rows.values()
        ),
        sha256=review["sha256"],
    )
    return routed


def compare(first, last, left, right):
    require(left["parent_sha256"] == right["parent_sha256"], "Different bus inputs")
    for f in ("board.json", "floorplan.json", "placement.dsn"):
        require(digest(first / f) == digest(last / f), "Different placement or rules")
    meta = right["search"].get("port_exchange", {})
    require(
        not left["search"].get("port_exchange") and meta.get("chosen") == "outer",
        "Need a central and an outer route",
    )
    choices = {row["route"]: row for row in meta["options"]}
    require(set(choices) == {"central", "outer"}, "Missing fixed-copper comparison")
    a, b = load_workdir(first), load_workdir(last)
    old, new = [_measure(board, review, choices["outer"]) for board, review in ((a, left), (b, right))]
    for row, expected in ((old, choices["central"]), (new, choices["outer"])):
        require(
            abs(row["wire_mm"] - expected["wire_mm"]) < 1e-5
            and abs(row["tuning_mm"] - expected["tuning_mm"]) < 1e-5,
            "Different two-pair geometry",
        )
        require(not row["board"]["issues"] and not row["board"]["missing_returns"], "Unresolved board")
    released = set(new["branch"]["nets"] + new["through"]["nets"])
    names = {s.net for s in a.segs if s.net in released}
    require(len(names) == 4 and names == released, "Missing pair copper")
    for group in ("branch", "through"):
        require(
            old[group]["nets"] == new[group]["nets"]
            and old[group]["vias"] == new[group]["vias"]
            and new[group]["uncoupled_mm"] <= old[group]["uncoupled_mm"],
            "Pair quality regression",
        )
    require(new["wire_mm"] < old["wire_mm"] and new["tuning_mm"] < old["tuning_mm"], "No joint benefit")
    require(
        [v for v in a.vias if v.net in names] == [v for v in b.vias if v.net in names], "Signal via changed"
    )
    # Compare only the fixed subset. SES is free to rebuild ordinary nets.
    critical = []
    for folder in (first, last):
        c = read(folder / "critical.json")
        critical.append(
            {kind: [item for item in c[kind] if item[0] not in names] for kind in ("lines", "vias")}
        )
    require(critical[0] == critical[1], "Unrelated critical copper changed")
    return dict(
        before=old,
        after=new,
        saved_mm=old["wire_mm"] - new["wire_mm"],
        board_delta_mm=new["board"]["wire_mm"] - old["board"]["wire_mm"],
        via_delta=new["board"]["vias"] - old["board"]["vias"],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "out", "view"):
        p.add_argument("--" + key, type=Path, required=True)
    p.add_argument("--title", default="连接器差分通道对比")
    args = p.parse_args()
    first, left, *_ = audit_trees.verify(args.before)
    last, right, *_ = audit_trees.verify(args.after)
    report = compare(first, last, left, right)
    frames = {}
    for stage, folder, review in (("before", first, left), ("after", last, right)):
        frames[stage] = audit_trees.compare(folder, review, args.title, review["improvement"], "after")
        frames[stage]["bus"]["port"] = report[stage]
    trial_view.render(
        dict(**frames, changed=[report["after"][k]["nets"][0] for k in ("branch", "through")]), args.view
    )
    save(args.out, report)
    print("saved", round(report["saved_mm"], 6), "mm")


if __name__ == "__main__":
    main()
