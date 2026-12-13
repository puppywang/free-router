"""Exact DSN pad copper: contacts follow the real (rotated) shape, not its bounding box."""
import math
import unittest

from free_router.copper import CopperGraph, pad_copper_distance, pad_trace_contacts
from free_router.model import Board, Comp, Pad, PadShape, Seg, Via


def diamond_pad():
    # A 20 x 20 mil square pad rotated 45 degrees around (0, 0): its corners lie on the axes.
    r = 10 * math.sqrt(2)
    shape = PadShape("polygon", "Top", ((r, 0.0), (0.0, r), (-r, 0.0), (0.0, -r)))
    return Pad("U1", "1", "N", 0.0, 0.0, 2 * r, 2 * r, frozenset({"Top"}), (shape,))


class ExactPadGeometry(unittest.TestCase):
    def test_graph_splits_a_merged_segment_at_interior_pad(self):
        pad = diamond_pad()
        end = Pad("U1", "2", "N", 40, 0)
        c = Comp("U1", "", 0, 0, 0, (-20, -20, 50, 20), [pad, end])
        b = Board((-100, -100, 100, 100), ["Top"], {"U1": c},
                  segs=[Seg("N", "Top", -40, 0, 40, 0, 4)])
        g = CopperGraph(b)
        self.assertEqual(len(g.islands("N")), 1)
        self.assertAlmostEqual(g.pad_path(pad, end)[0], 40.0)
        self.assertAlmostEqual(g.shortest("seg:0:a", lambda n: n == "seg:0:b")[0], 80.0)

    def test_rotated_pad_corner_does_not_connect_via_or_line(self):
        pad = diamond_pad()
        c = Comp("U1", "", 0, 0, 0, (-20, -20, 20, 20), [pad])
        b = Board((-100, -100, 100, 100), ["Top"], {"U1": c},
                  segs=[Seg("N", "Top", 12, 14, 40, 14, 4)], vias=[Via("N", -12, -14, 6, 3)])
        self.assertEqual(len(CopperGraph(b).islands("N")), 3)

    def test_distance_uses_the_rotated_outline(self):
        pad = diamond_pad()
        self.assertEqual(pad_copper_distance(pad, "Top", 0.0, 0.0), 0.0)
        # (10, 10) is inside the axis-aligned bounds but 4.14 mil outside the rotated copper.
        self.assertAlmostEqual(pad_copper_distance(pad, "Top", 10.0, 10.0), 20 / math.sqrt(2) - 10, places=6)
        self.assertIsNone(pad_copper_distance(pad, "Bottom", 0.0, 0.0))

    def test_trace_touching_the_tip_contacts_and_a_corner_miss_does_not(self):
        pad = diamond_pad()
        r = 10 * math.sqrt(2)
        touching = Seg("N", "Top", r + 2.0, 0.0, 60.0, 0.0, 4.0)  # copper edge reaches the tip exactly
        self.assertEqual(pad_trace_contacts(pad, touching), (0.0,))
        # Passes the bounding-box corner: overlaps the old AABB, misses the real copper.
        corner = Seg("N", "Top", 12.0, 14.0, 40.0, 14.0, 4.0)
        self.assertEqual(pad_trace_contacts(pad, corner), ())
        other_layer = Seg("N", "Bottom", 0.0, 0.0, 30.0, 0.0, 4.0)
        self.assertEqual(pad_trace_contacts(pad, other_layer), ())

    def test_trace_through_the_pad_reports_entry_and_exit_positions(self):
        pad = diamond_pad()
        through = Seg("N", "Top", -40.0, 0.0, 40.0, 0.0, 4.0)
        contacts = pad_trace_contacts(pad, through)
        self.assertTrue(contacts)
        self.assertLessEqual(min(contacts), 0.5)
        self.assertGreaterEqual(max(contacts), 0.5)
        self.assertTrue(all(0.0 <= t <= 1.0 for t in contacts))


if __name__ == "__main__":
    unittest.main()
