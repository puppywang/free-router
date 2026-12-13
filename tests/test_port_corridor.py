"""Joint planning of two connector pairs using only the original empty fixtures."""

import unittest
from dataclasses import replace

from test_mirrored_link import fixture
from test_side_trees import source

from free_router import bus_job, side_trees, transit, tree_layout, tree_paths
from free_router import port_corridor as pc
from free_router.model import Via


def trunk(board):
    bus = next(b for b in transit.discover(board) if not b.taps)
    fixed = replace(board, segs=transit.corridor(board, bus))
    return fixed, bus, dict(buses=dict(paths=transit.inspect(fixed, [bus])))


def case():
    src, a = source()
    q, bus, log = trunk(src.prior)
    a.layout_limit = 2
    return (
        bus_job.Source(
            None,
            None,
            src.original,
            q,
            None,
            set(),
            dict(src.plan, **log),
            src.before,
            dict(src.options, exchange_nets=sorted(bus.names)),
            {},
        ),
        a,
        bus,
    )


class PortCorridor(unittest.TestCase):
    def test_only_untouched_generated_planar_pairs_are_eligible(self):
        src, _, bus = case()
        q = src.prior
        self.assertEqual(pc.eligible(q, [bus], src.plan), bus.names)
        self.assertFalse(pc.eligible(q, [bus], {}))
        self.assertFalse(pc.eligible(q, [replace(bus, taps=("U1",))], src.plan))
        wrong = replace(q, segs=[replace(q.segs[0], w=q.segs[0].w + 1), *q.segs[1:]])
        hole = replace(q, vias=[Via(bus.pair["n"], 1, 2, 24, 12)])
        for b in (wrong, hole):
            self.assertFalse(pc.eligible(b, [bus], src.plan))
            stable, record = pc.reserve(b, [bus], 0.127)
            self.assertIs(stable, b)
            self.assertIsNone(record)

    def test_renamed_signals_and_blocked_board_edge(self):
        for name in ("h723", "rc4"):
            with self.subTest(board=name):
                board = replace(fixture(name)[0], sch={})
                for p in board.pads:
                    if p.net.startswith("PT_FCAND_"):
                        p.net = p.net.replace("PT_FCAND_", "CAN8_")
                q, bus, plan = trunk(board)
                self.assertEqual(bus.pair["p"], "CAN8_H")
                self.assertEqual(pc.eligible(q, [bus], plan), bus.names)
                moved, log = pc.reserve(q, [bus], 0.127)
                self.assertEqual(log["bus"], bus.pair["p"])
                self.assertEqual(q.segs, transit.corridor(board, bus))
                path = transit.inspect(moved, [bus])[bus.pair["p"]]
                self.assertEqual(path["uncoupled_mid_mm"], 0)
                self.assertLess(max(path["skews_mm"]), 1e-6)
                self.assertFalse(moved.vias)
                edge = max(p.x + p.w / 2 for p in q.comps[log["connector"]].pads)
                limited = replace(q, outline=(*q.outline[:2], edge + 1, q.outline[3]))
                stable, change = pc.reserve(limited, [bus], 0.127)
                self.assertIs(limited, stable)
                self.assertIsNone(change)

    def test_port_exchange_and_rollback_share_one_attempt_limit(self):
        src, a, bus = case()
        failures = []
        attempts = list(tree_layout.candidates(src, a, failures))
        self.assertEqual(len(attempts), 2)
        self.assertFalse(failures)
        (_, board, plan), (_, back, fallback) = attempts
        record = plan["tree_search"]["port_exchange"]
        self.assertEqual(record["chosen"], "outer")
        self.assertEqual(fallback["tree_search"]["port_exchange"]["chosen"], "central")
        self.assertEqual(plan["plans"], fallback["plans"])
        self.assertEqual([s for s in back.segs if s.net in bus.names], src.prior.segs)
        trees = side_trees.discover(board)
        first, second = trees
        old, new = record["options"]
        self.assertLess(new["wire_mm"], old["wire_mm"])
        self.assertLess(new["tuning_mm"], old["tuning_mm"])
        self.assertLess(new["uncoupled_mm"][second.pair["p"]], old["uncoupled_mm"][second.pair["p"]])
        self.assertEqual(
            [s for s in board.segs if s.net in first.names], [s for s in back.segs if s.net in first.names]
        )
        self.assertEqual(board.vias, back.vias)
        self.assertEqual(tree_paths.inspect(board, trees, a.skew), plan["tree_paths"])
        self.assertEqual(transit.inspect(board, [bus]), record["paths"])
        self.assertEqual(src.inherited, set())

    def test_wrong_exchange_cannot_disable_protection(self):
        src, a, _ = case()
        src.options["exchange_nets"] = ["CAN1_H", "CAN1_L"]
        with self.assertRaisesRegex(ValueError, "Invalid through-pair release"):
            next(tree_layout.candidates(src, a, []))
