"""Compare two verified routing branches without trading away local constraints."""

from free_router import parallel_fit
from free_router.link_job import require
from free_router.refine import pair_nets

from . import audit_launch


def summarize(metrics):
    """Classify measured changes without combining unrelated units."""
    changed = {item["change"] for item in metrics}
    if "better" in changed and "worse" in changed:
        return "tradeoff"
    if "better" in changed:
        return "better"
    if "worse" in changed:
        return "worse"
    return "equivalent"


def compare(boards, review):
    """The caller has verified and joined both paths through their common parent."""
    old, new = boards
    require(old.diff_pairs == new.diff_pairs, "Different differential declarations")
    nets = old.nets()
    expected = {
        dp["name"]
        for dp in old.diff_pairs
        if all(len(nets[n]) == 2 for n in pair_nets(dp))
    }
    require(review["pairs"].keys() == expected, "Missing differential evidence")
    pairs = {}
    metrics = []
    for dp in old.diff_pairs:
        name = dp["name"]
        if name not in review["pairs"]:
            continue  # Branched paths have their own invariant terminal check.
        a, b = review["pairs"][name]
        require(
            all(abs(a[k] - b[k]) <= 1e-6 for k in ("p_mm", "n_mm"))
            and [r["layers"] for r in a["steps"]] == [r["layers"] for r in b["steps"]],
            "Different endpoint budget or layer order",
        )
        if not a["steps"]:
            continue
        rows = []

        def metric(field, before, after, *, lower=True, rows=rows, **location):
            delta = (before - after) if lower else (after - before)
            change = "better" if delta > 1e-6 else "worse" if delta < -1e-6 else "same"
            rows.append(
                {
                    "metric": field,
                    **location,
                    "before": before,
                    "after": after,
                    "change": change,
                }
            )

        for i, (first, last) in enumerate(zip(a["steps"], b["steps"], strict=True)):
            for key in ("forward_mm", "reverse_mm"):
                metric(key, first[key], last[key], step=i)
        coverage = [parallel_fit.measure(board, dp) for board in boards]
        for leg in ("p", "n"):
            for key in ("parallel_mm", "near_mm", "within_two_pitches_mm"):
                metric(
                    key,
                    coverage[0][leg][key],
                    coverage[1][leg][key],
                    leg=leg,
                    lower=False,
                )
        initial, final = (audit_launch.measure(board, dp) for board in boards)
        require(initial.keys() == final.keys(), "Different launch terminals")
        pitch = dp["width_mil"] + dp["gap_mil"]
        for key in sorted(initial):
            for radius, u, v in zip(
                (pitch + 0.5, 2 * pitch, 2 * pitch + 4),
                initial[key],
                final[key],
                strict=True,
            ):
                metric(
                    "first_contact_mil",
                    u,
                    v,
                    net=key[0],
                    terminal=key[1],
                    radius_mil=radius,
                )
        scope = set(pair_nets(dp))
        for row in review["readings"]:
            if row["net"] in scope:
                metric(
                    "return_mil",
                    row["old_mil"],
                    row["new_mil"],
                    net=row["net"],
                    at=row["at"],
                )
        for net in sorted(scope):
            u, v = (
                min(s.length for s in board.segs if s.net == net) for board in boards
            )
            metric("shortest_mil", u, v, net=net, lower=False)
        metrics.extend(rows)
        pairs[name] = {
            "peak_mm": [a["peak_mm"], b["peak_mm"]],
            "status": summarize(rows),
            "metrics": rows,
        }
    require(pairs, "No transitions to compare")
    return {
        "schema": "transition-comparison/v1",
        "before": review["before"],
        "after": review["sha256"],
        "peak_mm": review["peak_mm"],
        "status": summarize(metrics),
        "pairs": pairs,
    }
