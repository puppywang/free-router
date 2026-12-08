import math
import unittest

from free_router import autorules as ar
from free_router import fab


class FabData(unittest.TestCase):
    def test_capability_by_layers_and_copper(self):
        self.assertEqual(fab.min_width(4), 3.5)
        self.assertEqual(fab.min_space(6), 3.5)
        self.assertEqual(fab.min_width(2), 4.0)
        self.assertEqual(fab.min_width(4, outer_oz=2), 6.0)
        cap = fab.capability(4)
        self.assertEqual(cap["via"]["min_drill_mm"], 0.15)
        self.assertEqual(cap["silk"]["to_pad_mm"], 0.15)

    def test_stackups(self):
        st = fab.stackup("JLC04161H-7628")
        self.assertAlmostEqual(st["dielectric_mm"], 0.2104)
        self.assertEqual(st["er"], 4.3)            # what the JLC calculator uses
        self.assertEqual(st["er_published"], 4.4)  # what the stackup page says for 7628
        self.assertAlmostEqual(fab.stackup("JLC04161H-3313A")["dielectric_mm"], 0.2064)  # two plies to L2
        two = fab.stackup("FR4-2L-1.6")
        self.assertAlmostEqual(two["dielectric_mm"], 1.53)
        self.assertEqual(two["er"], 4.6)           # a core keeps its own value
        self.assertEqual(fab.default_stackup(4), "JLC04161H-7628")
        self.assertEqual(fab.default_stackup(6), "JLC06161H-default")
        self.assertIsNone(fab.default_stackup(8))


class Calibration(unittest.TestCase):
    def test_model_matches_the_jlc_calculator(self):
        t, er = ar.outer_copper_mil(1.0), fab.calculator()["prepreg_er"]
        errs = []
        for r in fab.reference_rows():
            h, z = r["h_mil"], r["ohm"]
            if r["kind"] == "se":
                lo, hi = 0.5, 80.0
                for _ in range(60):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if ar.coated_z0(mid, h, t, er) > z else (lo, mid)
                w = (lo + hi) / 2
            else:
                w = ar.solve_width(z, r["gap_mil"], h, t, er, lo=0.5, hi=80, coated=True)
            errs.append((w - r["width_mil"]) / r["width_mil"])
        rms = math.sqrt(sum(e * e for e in errs) / len(errs))
        self.assertLess(rms, 0.025, rms)
        self.assertLess(max(abs(e) for e in errs), 0.06)

    def test_mask_lowers_impedance_against_the_plain_formula(self):
        h, t = 0.2104 / ar.MIL_MM, ar.outer_copper_mil(1.0)
        coated = ar.solve_width(90, 6, h, t, 4.3, coated=True)
        plain = ar.solve_width(90, 6, h, t, 4.3)
        self.assertLess(coated, plain)  # the old formula always asked for too wide a trace

    def test_pair_geometry_hits_the_target(self):
        g = ar.pair_geometry(90, fab.stackup("JLC04161H-7628"), 6.0, 5.0, None)
        self.assertAlmostEqual(g["zdiff"], 90, delta=1.5)
        self.assertEqual(g["gap"], 6.0)
        self.assertTrue(8 < g["width"] < 11, g)


class StackupOf(unittest.TestCase):
    class _B:
        def __init__(self, n):
            self.layers = ["Top"] + [f"Inner{i}" for i in range(1, n - 1)] + ["Bottom"]

    def test_defaults_and_names(self):
        self.assertEqual(ar.stackup_of(self._B(4), {})["name"], "JLC04161H-7628")
        self.assertEqual(ar.stackup_of(self._B(6), {})["name"], "JLC06161H-default")
        st = ar.stackup_of(self._B(4), {"stackup": "JLC04161H-3313"})
        self.assertAlmostEqual(st["dielectric_mm"], 0.0994)
        st = ar.stackup_of(self._B(4), {"stackup": {"name": "JLC04161H-2116", "outer_oz": 2}})
        self.assertAlmostEqual(st["dielectric_mm"], 0.1164)
        self.assertEqual(st["outer_oz"], 2)
        own = ar.stackup_of(self._B(4), {"stackup": {"dielectric_mm": 0.3, "er": 4.0}})
        self.assertEqual((own["dielectric_mm"], own["er"], own["source"]), (0.3, 4.0, "floorplan"))
        self.assertIn("warning", ar.stackup_of(self._B(8), {}))


if __name__ == "__main__":
    unittest.main()
