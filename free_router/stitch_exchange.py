"""Trade isolated ground stitches for an otherwise blocked signal tree."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import combinations

from . import signal_maze as sm
from .branch_route import safe_drills
from .control_maze import protected
from .model import is_gnd
from .return_balance import _movable
from .si import run_si
from .spacing import SpacingIndex
from .via_relief import hole


def _options(board, rows, grounds, locked, hits, pins, launch=None, radius=None):
    pool = []
    points = [sm._xy(p) for p in pins]
    if launch:
        points.append(launch[0])
    for net in sorted(set(grounds) - set(locked) - protected(board)):
        if not is_gnd(net) or len(board.planes.get(net, ())) < 2:
            continue
        for k, i, j in _movable(board, rows, net):
            v = board.vias[k]
            count = hits.get((net, v.x, v.y), 0)
            if count:
                distance = min(math.dist(pt, (v.x, v.y)) for pt in points)
                if radius is not None and distance > radius:
                    continue
                pool.append((distance, -count, k, i, j))
    picks = [r[2:] for r in sorted(pool)[:3]]
    for k in (1, 2):
        yield from combinations(picks, k)


def _blocked(board, lines, vias, removed, gap):
    """A released hole must individually prevent the new signal at the original position."""
    index = SpacingIndex(
        replace(board, comps={}, segs=lines, vias=vias),
        octagonal_tracks=True,
        octagonal_vias=True,
    )
    return all(any(s.net == lines[0].net for s in index.blockers(hole(v), gap)) for v in removed)


def _repair(board, tree, rows, locked, chosen, size, repack):
    from .route_pairs import _check_copper

    removed = [board.vias[k] for k, _, _ in chosen]
    if not tree.lines or not _blocked(board, tree.lines, tree.vias, removed, tree.gap):
        raise ValueError("Released stitch not needed by signal")
    _check_copper(replace(board, segs=tree.lines, vias=tree.vias), {tree.name}, branched=True)
    trial = replace(tree.board, segs=tree.board.segs + tree.lines, vias=tree.board.vias + tree.vias)
    removed_ids = {(i, j) for _, i, j in chosen}
    remaining = [
        dict(row, moves=[m for j, m in enumerate(row["moves"]) if (i, j) not in removed_ids])
        for i, row in enumerate(rows)
    ]
    targets = {n for row in rows for n in row["nets"]}
    missing = [p for p in run_si(trial)["return_paths"] if p["missing"] and p["net"] in targets]
    final, revised = repack(trial, remaining, locked, size)
    extra = final.vias[len(trial.vias) :]
    if len(extra) > 2 * len(removed):
        raise ValueError("Excessive replacement stitches")
    safe_drills(final, tree.vias + extra)
    event = dict(
        signal=tree.name,
        released=[
            dict(ground=v.net, at=[v.x, v.y], owner=rows[i]["name"], move=j, hits=0)
            for (_, i, j), v in zip(chosen, removed)
        ],
        uncovered=[dict(net=p["net"], at=p["at"]) for p in missing],
        installed=[
            dict(owner=new["name"], move=j, ground=m["net"], at=m["after"])
            for old, new in zip(remaining, revised)
            for j, m in enumerate(new["moves"])
            if j >= len(old["moves"])
        ],
    )
    return extra, revised, event


class Exchange:
    """Keep ground ownership in step with signal prefixes under one shared search budget."""

    def __init__(self, rows, grounds, locked, budget, repack, limit=3):
        self.rows = rows
        self.grounds, self.locked = grounds, locked
        self.remaining = min(48000, budget)
        self.repack = repack
        self.limit = limit
        self.history = []
        self.prior_sites = {}

    @property
    def event(self):
        return self.history[-1][0] if self.history else None

    @property
    def revised(self):
        return self.history[-1][1] if self.history else self.rows

    def rollback(self, keep=0):
        """Undo a discarded signal prefix without replenishing its search budget."""
        if not 0 <= keep <= len(self.history):
            raise ValueError("Missing ground exchange prefix")
        del self.history[keep:]

    def recover(self, board, failed, pins, reservations, launch=None):
        if self.remaining < 32 or len(self.history) >= self.limit or not failed.hit_sites:
            return
        if any(event["signal"] == failed.name for event, _ in self.history):
            return
        # Reservations remain prospective obstacles for both A* and stitch placement.
        guards = [s for _, lines, _ in reservations for s in lines]
        drills = [v for _, _, v in reservations]
        attempts = []
        # Keep distant hits on a reserved trunk for ordinary signal negotiation.
        radius = 3 * failed.size[0] if launch else None
        options = list(
            _options(
                board,
                self.revised,
                self.grounds,
                self.locked,
                failed.hit_sites,
                pins,
                launch,
                radius,
            )
        )

        # Rolling back a signal suffix also undoes the stitches it traded.
        # Retry the proven sites first, but rebuild every route and return
        # against the new prefix and debit the same shared search budget.
        def sites(option):
            return frozenset(
                (board.vias[k].net, board.vias[k].x, board.vias[k].y)
                for k, _, _ in option
            )

        if board.source.get("plane_feedback") and len(pins) >= 3 and not launch:
            # A branched trunk may need both endpoint launches at once.
            # _repair rejects any released via that does not actually block it.
            options.sort(key=lambda item: -len(item))
        if previous := self.prior_sites.get(failed.name):
            options.sort(key=lambda item: sites(item) != previous)
        # A later failed branch can roll the entire prefix back. Preserve
        # one replay for each committed exchange instead of letting the
        # last failing branch consume all the work left for its neighbours.
        reserve = 0
        if board.source.get("plane_feedback"):
            reserve = sum(
                min(16000, 2 * e["attempts"][-1]["checks"]) for e, _ in self.history
            )
        for chosen in options:
            if self.remaining - reserve < 32:
                break
            ids = {k for k, _, _ in chosen}
            base = replace(
                board, vias=[v for k, v in enumerate(board.vias) if k not in ids]
            )
            fixed = replace(base, segs=base.segs + guards, vias=base.vias + drills)
            index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True)
            log = sm._record(failed.name)
            tree = sm.SignalTree(
                fixed,
                failed.name,
                index,
                failed.size,
                failed.via_limit,
                log,
                min(16000, self.remaining - reserve),
            )
            item = dict(sites=[[board.vias[k].x, board.vias[k].y] for k in sorted(ids)])
            attempts.append(item)
            try:
                tree.route(pins, launch)
                extra, revised, event = _repair(
                    board, tree, self.revised, self.locked, chosen, failed.size, self.repack
                )
            except ValueError as exc:
                item["reason"] = str(exc)
                continue
            finally:
                item["checks"] = log["checks"]
                self.remaining -= log["checks"]
                failed.log["stitch_attempts"] = attempts
            for released in event["released"]:
                released["hits"] = failed.hit_sites[(released["ground"], *released["at"])]
            event["attempts"] = attempts
            self.history.append((event, revised))
            self.prior_sites[failed.name] = sites(chosen)
            return replace(base, vias=base.vias + extra), tree
