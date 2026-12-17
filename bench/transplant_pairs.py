"""Import differential pairs from a donor layout, then reroute whatever they displace.

A donor, such as the board read back from the editor, may route a pair with
fewer layer transitions than the current copper. This script copies the copper
of ``--pairs`` from the donor into a new workdir, after checking that every pad
of those nets sits at the same place in both boards. Donor vias are resized to
the calibrated plane-feedback via. GND stitches named in ``--drop`` are removed,
typically those that only served the replaced transitions.

It then lists every net whose copper still conflicts with the imported pairs.
With ``--reroute-pairs`` and ``--reroute-nets`` the conflicting copper is
withheld and rerouted by ``route-pairs`` under ``--target`` as the return
limit, with frozen DRC. The accepted copy keeps the input floorplan, exactly as
in ``tighten_returns``.

Every subprocess has a timeout and is killed with its whole process tree on
expiry.
"""

import argparse
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path

from bench.tighten_returns import LIMIT, _read, _run, _sha, _write, accept_copy, objectives
from free_router.io_easyeda import load_workdir
from free_router.link_job import require
from free_router.refine import pair_nets
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole

COPIED = ("board.json", "drc_rules.json", "floorplan.json", "route.dsn", "sch.json")
PAD_TOLERANCE_MIL = 0.15


def _point(text):
    x, y = (float(v) for v in text.split(","))
    return x, y


def pad_offsets(board, donor, nets):
    """Largest pad displacement between the two boards over every pad of ``nets``."""
    theirs = {(p.comp, p.num): p for p in donor.pads if p.net in nets}
    ours = {(p.comp, p.num): p for p in board.pads if p.net in nets}
    require(ours.keys() == theirs.keys(), "Donor pads differ on the imported nets")
    return max(max(abs(p.x - theirs[k].x), abs(p.y - theirs[k].y)) for k, p in ours.items())


def merge(tracks, donor, nets, drop, size):
    """Current tracks without ``nets`` and the dropped stitches, plus the donor's ``nets``."""

    def dropped(v):
        return v[0] == "GND" and any(abs(v[1] - x) < 0.05 and abs(v[2] - y) < 0.05 for x, y in drop)

    hits = sum(dropped(v) for v in tracks["vias"])
    require(hits == len(drop), f"Found {hits} of {len(drop)} stitches to drop")
    keep = [v for v in tracks["vias"] if v[0] not in nets and not dropped(v)]
    return {
        "lines": [l for l in tracks["lines"] if l[0] not in nets] + [l for l in donor["lines"] if l[0] in nets],
        "vias": keep + [[v[0], v[1], v[2], *size] for v in donor["vias"] if v[0] in nets],
        "arcs": [a for a in tracks.get("arcs", []) if a[0] not in nets]
        + [a for a in donor.get("arcs", []) if a[0] in nets],
    }


def conflicts(board, nets, plane="GND"):
    """Nets, and plane stitches by centre, closer to the imported pairs than the pair clearance."""
    mine = [trace(s) for s in board.segs if s.net in nets] + [hole(v) for v in board.vias if v.net in nets]
    gap = max(board.rules.clearance_of(n) for n in nets)
    skip, stitches = set(nets), set()
    while True:
        fixed = replace(board, segs=[s for s in board.segs if s.net not in skip],
                        vias=[v for v in board.vias if v.net not in skip and (v.x, v.y) not in stitches])
        index = SpacingIndex(fixed)
        hit = next((h for h in (index.blocker(s, gap) for s in mine) if h), None)
        if hit is None:
            return sorted(skip - set(nets)), sorted(stitches)
        stitch = next((v for v in fixed.vias if v.net == plane == hit.net and hit.points == ((v.x, v.y),)), None)
        if stitch:
            stitches.add((stitch.x, stitch.y))
        else:
            skip.add(hit.net)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True, help="routed workdir with calibrated plane feedback")
    p.add_argument("--donor", required=True, help="workdir with the same placement to copy pairs from")
    p.add_argument("--pairs", nargs="+", required=True)
    p.add_argument("--drop", nargs="*", default=[], metavar="X,Y", help="GND stitch centres to remove")
    p.add_argument("--reroute-pairs", nargs="*", default=[])
    p.add_argument("--reroute-nets", nargs="*", default=[])
    p.add_argument("--target", type=float, help="return limit in mil while rerouting")
    p.add_argument("--layer-z")
    p.add_argument("--channels")
    p.add_argument("--check-clearance", nargs=2, metavar=("ROUTER", "DSN_PREP"))
    p.add_argument("--timeout", type=int, default=1800, help="seconds per child process")
    p.add_argument("--out", required=True)
    p.add_argument("--route-args", nargs=argparse.REMAINDER, default=[],
                   help="remaining arguments are passed to route-pairs")
    a = p.parse_args(argv)
    work, out = Path(a.work), Path(a.out)
    require(not out.exists(), "Use a new output directory")
    board, donor = load_workdir(work), load_workdir(a.donor)
    names = {d["name"]: d for d in board.diff_pairs}
    require(set(a.pairs) <= set(names), "Unknown pair")
    nets = set().union(*(pair_nets(names[n]) for n in a.pairs))
    offset = pad_offsets(board, donor, nets)
    require(offset <= PAD_TOLERANCE_MIL, f"Donor pads moved by {offset:.3f} mil")
    size = list(board.source["plane_feedback"]["via_size_mil"])

    out.mkdir(parents=True)
    imported = out / "imported"
    imported.mkdir()
    for f in COPIED:
        shutil.copyfile(work / f, imported / f)
    tracks = merge(_read(work / "tracks.json"), _read(Path(a.donor) / "tracks.json"), nets,
                   [_point(t) for t in a.drop], size)
    _write(imported / "tracks.json", tracks)
    blocking, stitches = conflicts(load_workdir(imported), nets)
    report = {"schema": "transplant-pairs/v1", "input": a.work, "donor": a.donor, "pairs": a.pairs,
              "dropped": a.drop, "via_size_mil": size, "pad_offset_mil": round(offset, 4),
              "input_tracks_sha256": _sha(work / "tracks.json"),
              "donor_tracks_sha256": _sha(Path(a.donor) / "tracks.json"),
              "imported_tracks_sha256": _sha(imported / "tracks.json"), "conflicting_nets": blocking,
              "conflicting_stitches": [f"{x},{y}" for x, y in stitches]}
    if a.reroute_pairs or a.reroute_nets:
        require(a.target and a.layer_z and a.channels and a.check_clearance, "Rerouting needs routing inputs")
        require(not stitches, f"Add the conflicting stitches to --drop: {report['conflicting_stitches']}")
        released = set(a.reroute_nets).union(*(pair_nets(names[n]) for n in a.reroute_pairs))
        require(set(blocking) <= released, f"Conflicts left unreleased: {sorted(set(blocking) - released)}")
        py = [sys.executable, "-B", "-m"]
        fixture = out / "open"
        cmd = py + ["bench.withhold_pairs", "--work", str(imported), "--strip-route-hints", "--preserve-ground-rules",
                    "--preserve-connector-widths", "--preserve-pin-widths", "--out", str(fixture)]
        cmd += ["--pairs", *a.reroute_pairs] if a.reroute_pairs else []
        cmd += ["--nets", *a.reroute_nets] if a.reroute_nets else []
        code, msg = _run(cmd, a.timeout)
        require(code == 0, f"Fixture failed: {msg}")
        floor = _read(fixture / "floorplan.json")
        floor.setdefault("analysis", {})[LIMIT] = a.target
        _write(fixture / "floorplan.json", floor)
        routed = out / "routed"
        code, msg = _run(py + ["free_router", "route-pairs", "--work", str(fixture), "--layer-z", a.layer_z,
                               "--channels", a.channels, "--check-clearance", *a.check_clearance,
                               "--plane-full-width", *a.route_args, "--out", str(routed)], a.timeout)
        report["route"] = msg if code is None or not msg.startswith("{") else json.loads(msg)
        if code == 0:
            accepted = accept_copy(imported, routed, out / "accept")
            base = _read(work / "floorplan.json").get("analysis", {}).get(LIMIT)
            report["before"] = objectives(work, 3.0, base)[1]
            report["after"] = objectives(accepted, 3.0, base)[1]
            report["result"] = str(accepted)
            report["result_tracks_sha256"] = _sha(accepted / "tracks.json")
    _write(out / "report.json", report)
    print(json.dumps({k: report[k] for k in ("conflicting_nets", "conflicting_stitches", "result", "after")
                      if k in report}))
    return 0 if "result" in report or not (a.reroute_pairs or a.reroute_nets) else 1


if __name__ == "__main__":
    sys.exit(main())
