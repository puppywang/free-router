"""Signal-integrity checks (free_router/si.py) on synthetic boards. Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from free_router.analyze import analyze  # noqa: E402
from free_router.bench import si_md  # noqa: E402
from free_router.model import Board, Comp, Pad, Seg, Via  # noqa: E402
from free_router.si import classify_nets, run_si, SI_DEFAULTS  # noqa: E402

L4 = ["Top", "Inner1", "Inner2", "Bottom"]
FULL = {"x0": -950, "x1": 950, "y0": -950, "y1": 950}


def part(ref, x, y, nets, value="", fp="X", layer="Top"):
    """Pads stacked vertically, 50 mil apart, first pad at (x, y)."""
    pads = [Pad(ref, str(i + 1), n, x, y + 50 * i, 16, 16, frozenset({layer})) for i, n in enumerate(nets)]
    ys = [p.y for p in pads]
    return Comp(ref, fp, x, y, 0.0, (x - 20, min(ys) - 20, x + 20, max(ys) + 20), pads, value=value)


def ic(ref, x, y, nets, value=""):
    return part(ref, x, y, list(nets) + [""] * max(0, 6 - len(nets)), value=value, fp="SOIC")


def board(comps, segs, vias=(), pours=(), layers=L4):
    planes = {}
    for p in pours:
        for lay in p["layers"]:
            planes.setdefault(p["net"], []).append({15: "Inner1", 16: "Inner2", 1: "Top", 2: "Bottom"}[lay])
    return Board(outline=(-1000, -1000, 1000, 1000), layers=list(layers), comps={c.ref: c for c in comps},
                 segs=list(segs), vias=list(vias), planes=planes, routed=True,
                 source={"spec": {"pours": [dict(p) for p in pours]}})


SOLID = [{"net": "GND", "layers": [15], **FULL}, {"net": "+3V3", "layers": [16], **FULL}]


def usb_parts():
    # USB3300: a high-speed ULPI PHY, so the pair counts as high speed (a bare MCU pair would be USB full speed)
    return [ic("U1", -600, 0, ["USB_DP", "USB_DM", "GND"], "USB3300"), ic("U2", 600, 0, ["USB_DP", "USB_DM", "GND"])]


def kinds(res, kind):
    return [i for i in res["issues"] if i["kind"] == kind]


class TestPairSpeed(unittest.TestCase):
    def test_usb_full_speed_unless_a_high_speed_part(self):
        from free_router.semantic import pair_speed
        dp = {"p": "USB_DP", "n": "USB_DM"}
        mcu = ic("U1", 0, 0, ["USB_DP", "USB_DM"], "STM32H723ZGT6")
        self.assertEqual(pair_speed(board([mcu], []), dp), "fs")
        # through 22R series resistors to a ULPI PHY: high speed
        r1 = part("R1", 200, 0, ["USB_DP", "PHY_DP"], "22R", "R0603")
        r2 = part("R2", 260, 0, ["USB_DM", "PHY_DM"], "22R", "R0603")
        phy = ic("U2", 400, 0, ["PHY_DP", "PHY_DM"], "USB3300-EZK")
        self.assertEqual(pair_speed(board([mcu, r1, r2, phy], []), dp), "hs")
        self.assertEqual(pair_speed(board([mcu], []), {**dp, "speed": "hs"}), "hs")  # floorplan says so
        self.assertEqual(pair_speed(board([mcu], []), {"p": "CAN_H", "n": "CAN_L"}), "slow")
        self.assertEqual(pair_speed(board([mcu], []), {"p": "ETH_TXP", "n": "ETH_TXN"}), "hs")


class TestClassify(unittest.TestCase):
    def test_classes(self):
        b = board([ic("U1", 0, 0, ["USB_DP", "USB_DM", "CAN_H", "CAN_L", "HSE_IN", "USBC_CC1", "GND", "+3V3", "LED"],
                      "STM32F723IEK6")],
                  [Seg("LED", "Top", 0, 0, 10, 0, 5)])
        c = classify_nets(b, SI_DEFAULTS)
        self.assertEqual(c["USB_DP"]["class"], "diff")
        self.assertEqual(c["CAN_H"]["class"], "slow_pair")
        self.assertEqual(c["HSE_IN"]["class"], "clock")
        self.assertEqual(c["USBC_CC1"]["class"], "normal")
        self.assertEqual(c["LED"]["class"], "normal")
        self.assertNotIn("GND", c)
        self.assertNotIn("+3V3", c)
        c = classify_nets(b, {**SI_DEFAULTS, "si_critical": ["^LED$"], "si_ignore": ["CC1"]})
        self.assertEqual(c["LED"]["class"], "user")
        self.assertNotIn("USBC_CC1", c)


class TestReference(unittest.TestCase):
    def test_solid_planes_have_no_reference_issue(self):
        res = run_si(board(usb_parts(), [Seg("USB_DP", "Top", -600, 0, 600, 0, 5)], pours=SOLID))
        self.assertEqual(res["layers"]["Top"]["refs"], ["Inner1"])
        self.assertEqual(res["layers"]["Bottom"]["refs"], ["Inner2"])
        self.assertEqual(res["metrics"]["si_noref_mm"], 0.0)
        self.assertEqual(kinds(res, "si_reference"), [])
        self.assertEqual(res["nets"]["USB_DP"]["ref_nets_mm"], {"GND": 30.5})

    def test_signal_on_shared_plane_cuts_the_reference(self):
        # a trace on Inner1 (the GND plane) under the Top USB trace leaves a slot in its reference
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5), Seg("SIG", "Inner1", 0, -500, 0, 500, 6)]
        res = run_si(board(usb_parts(), segs, pours=SOLID))
        st = res["nets"]["USB_DP"]
        self.assertEqual((st["split"], st["slot"]), (0, 1))
        self.assertAlmostEqual(st["noref_mm"], (6 + 2 * 6.3) * 0.0254, delta=0.15)
        (iss,) = kinds(res, "si_reference")
        self.assertEqual(iss["nets"], ["USB_DP"])
        ev = iss["events"][0]
        self.assertEqual((ev["kind"], ev["layer"], ev["ref"]), ("void", "Top", "Inner1"))
        self.assertLess(abs(ev["at"][0]), 10)
        self.assertIn("缝隙", iss["why"])
        self.assertEqual(res["metrics"]["si_slot_crit"], 1)

    def test_split_plane_crossing(self):
        pours = [{"net": "GND", "layers": [15], **FULL},
                 {"net": "+3V3", "layers": [16], "x0": -950, "x1": 0, "y0": -950, "y1": 950},
                 {"net": "+5V", "layers": [16], "x0": 0, "x1": 950, "y0": -950, "y1": 950}]
        res = run_si(board(usb_parts(), [Seg("USB_DP", "Bottom", -600, 0, 600, 0, 5)], pours=pours))
        self.assertEqual(res["nets"]["USB_DP"]["split"], 1)
        (iss,) = kinds(res, "si_reference")
        ev = iss["events"][0]
        self.assertEqual(ev["kind"], "split")
        self.assertEqual(sorted(ev["nets"]), ["+3V3", "+5V"])
        self.assertLess(abs(ev["at"][0]), 10)
        self.assertGreaterEqual(iss["severity"], 0.4)
        self.assertEqual(res["metrics"]["si_split_crit"], 1)
        self.assertIn("平面分割", iss["why"])

    def test_trace_outside_the_pour(self):
        pours = [{"net": "GND", "layers": [15], "x0": -950, "x1": 0, "y0": -950, "y1": 950}]
        res = run_si(board(usb_parts(), [Seg("USB_DP", "Top", -600, 0, 600, 0, 5)], pours=pours))
        (iss,) = kinds(res, "si_reference")
        self.assertEqual(iss["events"][0]["kind"], "outside")
        self.assertAlmostEqual(iss["noref_mm"], 600 * 0.0254, delta=0.6)

    def test_two_layer_bottom_pour(self):
        pours = [{"net": "GND", "layers": [2], **FULL}]
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5), Seg("SIG", "Bottom", 200, -500, 200, 500, 6)]
        res = run_si(board(usb_parts(), segs, pours=pours, layers=["Top", "Bottom"]))
        self.assertEqual(res["layers"]["Top"]["refs"], ["Bottom"])
        self.assertEqual(res["layers"]["Bottom"]["kind"], "coplanar")
        self.assertEqual(res["nets"]["USB_DP"]["slot"], 1)
        self.assertEqual(res["nets"]["SIG"]["noref_mm"], 0.0)  # coplanar with its own layer's pour
        self.assertGreater(res["nets"]["SIG"]["coplanar_mm"], 0)

    def test_no_planes_reports_a_note_only(self):
        res = run_si(board(usb_parts(), [Seg("USB_DP", "Top", -600, 0, 600, 0, 5)], layers=["Top", "Bottom"]))
        self.assertTrue(res["enabled"])
        self.assertTrue(any("没有铺铜平面" in n for n in res["notes"]))
        self.assertEqual(kinds(res, "si_reference"), [])

    def test_unrouted_board_is_skipped(self):
        b = board(usb_parts(), [], pours=SOLID)
        b.routed = False
        self.assertFalse(run_si(b)["enabled"])


class TestReturnPath(unittest.TestCase):
    def segs(self):
        return [Seg("USB_DP", "Top", -600, 0, 0, 0, 5), Seg("USB_DP", "Bottom", 0, 0, 600, 0, 5)]

    def test_gnd_to_power_reference_needs_a_cap(self):
        res = run_si(board(usb_parts(), self.segs(), [Via("USB_DP", 0, 0)], pours=SOLID))
        (r,) = res["return_paths"]
        self.assertEqual((r["need"], r["missing"]), ("cap", True))
        self.assertEqual(r["refs"], ["Inner1/GND", "Inner2/+3V3"])
        self.assertEqual(len(kinds(res, "si_return_path")), 1)
        cap = part("C1", 60, 60, ["GND", "+3V3"], value="100nF", fp="C0402")
        res = run_si(board(usb_parts() + [cap], self.segs(), [Via("USB_DP", 0, 0)], pours=SOLID))
        self.assertFalse(res["return_paths"][0]["missing"])
        self.assertEqual(res["return_paths"][0]["cap"], "C1")
        self.assertEqual(kinds(res, "si_return_path"), [])

    def test_same_net_planes_need_a_ground_via(self):
        pours = [{"net": "GND", "layers": [15, 16], **FULL}]
        res = run_si(board(usb_parts(), self.segs(), [Via("USB_DP", 0, 0)], pours=pours))
        self.assertEqual((res["return_paths"][0]["need"], res["metrics"]["si_return_missing"]), ("via", 1))
        res = run_si(board(usb_parts(), self.segs(), [Via("USB_DP", 0, 0), Via("GND", 40, 40)], pours=pours))
        self.assertEqual(res["metrics"]["si_return_missing"], 0)
        self.assertLess(res["return_paths"][0]["nearest_mil"], 100)

    def test_ordinary_nets_are_not_checked(self):
        parts = [ic("U1", -600, 0, ["LED"]), ic("U2", 600, 0, ["LED"])]
        segs = [Seg("LED", "Top", -600, 0, 0, 0, 5), Seg("LED", "Bottom", 0, 0, 600, 0, 5)]
        self.assertEqual(run_si(board(parts, segs, [Via("LED", 0, 0)], pours=SOLID))["return_paths"], [])


class TestStubs(unittest.TestCase):
    def test_branch_to_protection_diode_and_dead_end(self):
        tvs = part("D1", 0, 300, ["USB_DP", "GND"], value="ESD5V0")
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5),
                Seg("USB_DP", "Top", 0, 0, 0, 300, 5),        # T-branch from the middle of the main trace
                Seg("USB_DP", "Top", -300, 0, -300, -200, 5)]  # dead end
        res = run_si(board(usb_parts() + [tvs], segs, pours=SOLID))
        st = {s["kind"]: s for s in res["stubs"]}
        self.assertEqual(st["branch"]["to"], "D1.1")
        self.assertAlmostEqual(st["branch"]["len_mm"], 300 * 0.0254, delta=0.3)
        self.assertAlmostEqual(st["dead_end"]["len_mm"], 200 * 0.0254, delta=0.3)
        (iss,) = kinds(res, "si_stub")
        self.assertEqual(len(iss["stubs"]), 2)

    def test_short_branch_is_fine(self):
        tvs = part("D1", 0, 60, ["USB_DP", "GND"], value="ESD5V0")
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5), Seg("USB_DP", "Top", 0, 0, 0, 60, 5)]
        self.assertEqual(run_si(board(usb_parts() + [tvs], segs, pours=SOLID))["stubs"], [])

    def test_via_barrel_stub(self):
        segs = [Seg("USB_DP", "Top", -600, 0, 0, 0, 5), Seg("USB_DP", "Inner1", 0, 0, 600, 0, 5)]
        res = run_si(board(usb_parts(), segs, [Via("USB_DP", 0, 0)], pours=SOLID))
        (v,) = res["via_stubs"]
        self.assertEqual((v["layers"], v["stub_layers"]), (["Top", "Inner1"], 2))
        (iss,) = kinds(res, "si_via_stub")
        self.assertLessEqual(iss["severity"], 0.2)


class TestDiffPair(unittest.TestCase):
    def test_legs_on_different_layers_and_unpaired_via(self):
        segs = [Seg("USB_DP", "Top", -600, 0, 0, 0, 5), Seg("USB_DP", "Bottom", 0, 0, 600, 0, 5),
                Seg("USB_DM", "Top", -600, 50, 600, 50, 5)]
        res = run_si(board(usb_parts(), segs, [Via("USB_DP", 0, 0)], pours=SOLID))
        (d,) = res["diff_pairs"]
        self.assertAlmostEqual(d["layer_mismatch_mm"], 600 * 0.0254, delta=0.2)
        self.assertEqual(len(d["unpaired_vias"]), 1)
        (iss,) = kinds(res, "si_diffpair")
        self.assertEqual(iss["nets"], ["USB_DP", "USB_DM"])
        self.assertIn("不同层", iss["why"])

    def test_pair_split_around_an_obstacle(self):
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5),
                Seg("USB_DM", "Top", -600, 50, -300, 50, 5), Seg("USB_DM", "Top", -300, 50, -300, 400, 5),
                Seg("USB_DM", "Top", -300, 400, 300, 400, 5), Seg("USB_DM", "Top", 300, 400, 300, 50, 5),
                Seg("USB_DM", "Top", 300, 50, 600, 50, 5)]
        res = run_si(board(usb_parts(), segs, pours=SOLID))
        (d,) = res["diff_pairs"]
        self.assertGreater(d["uncoupled_mid_mm"], 10)
        self.assertIn("分开走", kinds(res, "si_diffpair")[0]["why"])

    def test_coupled_pair_is_clean(self):
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5), Seg("USB_DM", "Top", -600, 12, 600, 12, 5)]
        res = run_si(board(usb_parts(), segs, pours=SOLID))
        self.assertEqual(res["issues"], [])


class TestIntegration(unittest.TestCase):
    def test_analyze_adds_si_issues_when_routed(self):
        segs = [Seg("USB_DP", "Top", -600, 0, 600, 0, 5), Seg("SIG", "Inner1", 0, -500, 0, 500, 6)]
        b = board(usb_parts(), segs, pours=SOLID)
        rep = analyze(b, {"engine": "proxy", "whatif": False})
        si = [i for i in rep["issues"] if i["kind"] == "si_reference"]
        self.assertEqual(len(si), 1)
        self.assertTrue(si[0]["id"].startswith("SR"))
        self.assertIn("why", si[0]["detail"])
        self.assertEqual(rep["metrics"]["si"]["si_slot"], 1)
        self.assertIn("si_reference", rep["meta"]["checks"])
        rep = analyze(b, {"engine": "proxy", "whatif": False, "si": False})
        self.assertFalse(any(i["kind"].startswith("si_") for i in rep["issues"]))
        self.assertNotIn("si", rep["metrics"])
        self.assertNotIn("si_reference", rep["meta"]["checks"])

    def test_bench_summary_table_marks_regressions(self):
        base = {"rc": {"name": "rc", "metrics": {"si": {"si_return_missing": 2, "si_noref_mm": 3.0}}}}
        doc = {"cases": [{"name": "rc", "metrics": {"si": {"si_return_missing": 3, "si_noref_mm": 1.0}}}]}
        md = "\n".join(si_md(doc, base))
        self.assertIn("信号完整性", md)
        self.assertIn("**3 (+1)**", md)
        self.assertIn("1.00 (-2.0)", md)
        self.assertEqual(si_md({"cases": [{"name": "x", "metrics": {"si": None}}]}, {}), [])


class TestReturnCover(unittest.TestCase):
    @staticmethod
    def paths():
        return [dict(net=f"SIG{i}", plane_nets=["GND"], refs=["Inner1/GND", "Inner4/GND"],
                     missing=True, need="via", at=(x, 0), limit_mil=100)
                for i, x in enumerate([0, 20, 150])]

    def test_shared_site_preserves_best_worst_distance(self):
        from free_router.si import return_via_subset
        sites = [(0, 2), (10, 0), (20, 3), (150, 12)]
        self.assertEqual(return_via_subset(self.paths(), sites, "GND", {"Inner1", "Inner4"}), [1, 3])
        # When the last target has a close site, do not make the worst case
        # 10 mil just to save a hole.
        sites[-1] = (150, 2)
        self.assertEqual(return_via_subset(self.paths(), sites, "GND", {"Inner1", "Inner4"}), [0, 2, 3])

    def test_uncovered_planes_or_too_distant_sites_are_not_accepted(self):
        from free_router.si import return_via_subset
        with self.assertRaisesRegex(ValueError, "planes"):
            return_via_subset(self.paths(), [(60, 0)], "GND", {"Inner1"})
        with self.assertRaisesRegex(ValueError, "eligible"):
            return_via_subset(self.paths(), [(0, 0)], "GND", {"Inner1", "Inner4"})
        self.assertEqual(return_via_subset(self.paths(), [], "VCC", {"Inner1", "Inner4"}), [])


if __name__ == "__main__":
    unittest.main()
