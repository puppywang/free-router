"""`rules gen`: power widths from estimated current, diff-pair geometry from impedance.
Run: python -m unittest discover -s tests."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from free_router import autorules as ar  # noqa: E402
from free_router.cli import main  # noqa: E402
from free_router.model import Board, Comp, Pad  # noqa: E402


def comp(ref, x, y, pins, value="", fp="X", pad=(30, 30)):
    """pins: [(num, net, dx, dy)] relative to (x, y)."""
    pads = [Pad(ref, str(n), net, x + dx, y + dy, pad[0], pad[1]) for n, net, dx, dy in pins]
    xs, ys = [p.x for p in pads], [p.y for p in pads]
    return Comp(ref, fp, x, y, 0.0, (min(xs) - 20, min(ys) - 20, max(xs) + 20, max(ys) + 20), pads, value=value)


def two(ref, x, y, a, b, value, fp="R0603"):
    return comp(ref, x, y, [(1, a, -30, 0), (2, b, 30, 0)], value, fp)


def board(comps, layers=("Top", "Bottom"), planes=None, spec=None):
    return Board(outline=(-2000, -2000, 2000, 2000), layers=list(layers), comps={c.ref: c for c in comps},
                 planes=planes or {}, source={"spec": spec or {}})


def supply_board(mcu="STM32F407VGT6", extra=()):
    """J1 (+5V_IN, GND) -> U2 AMS1117-3.3 -> +3V3 -> MCU U3, LED resistor R1; decaps on both rails."""
    j1 = comp("J1", -1500, 0, [(1, "+5V_IN", 0, 50), (2, "GND", 0, -50)], "CONN", "CONN-TH")
    u2 = comp("U2", -800, 0, [(1, "GND", -90, -60), (2, "+3V3", 0, -60), (3, "+5V_IN", 90, -60), (4, "+3V3", 0, 60)],
              "AMS1117-3.3", "SOT-223")
    u3 = comp("U3", 0, 0, [(i, ("+3V3" if i % 4 == 0 else "GND" if i % 4 == 1 else f"IO{i}"), -200 + 20 * i, -150)
                           for i in range(1, 21)], mcu, "LQFP", pad=(11, 60))
    r1 = two("R1", 300, 300, "+3V3", "LED_A", "330R")
    caps = [two(f"C{i}", -600 + 150 * i, 400, n, "GND", "10uF", "C0805") for i, n in enumerate(["+5V_IN", "+5V_IN",
                                                                                                 "+3V3", "+3V3"])]
    return board([j1, u2, u3, r1, *caps, *extra])


class Formulas(unittest.TestCase):
    def test_ipc2221(self):
        w = ar.ipc2221_width(1.0, 10, 1.0)
        self.assertTrue(11.0 < w < 13.0, w)  # the usual chart value: 1 A, 10 C, 1 oz outer ~ 12 mil
        self.assertAlmostEqual(ar.ipc2221_current(w, 10, 1.0), 1.0, places=6)
        self.assertGreater(ar.ipc2221_width(1.0, 10, 0.5, internal=True), 2.5 * w)  # inner: k halves, copper halves
        self.assertEqual(ar.ipc2221_width(0.0), 0.0)

    def test_clearance_by_voltage(self):
        self.assertAlmostEqual(ar.ipc2221_clearance(12), 0.1 / ar.MIL_MM)
        self.assertAlmostEqual(ar.ipc2221_clearance(48), 0.6 / ar.MIL_MM)
        self.assertIsNone(ar.ipc2221_clearance(None))

    def test_microstrip_50_ohm(self):
        # textbook case: 1.6 mm FR4 (er 4.4), 1 oz -> 50 ohm at about 3.0 mm
        z0, ee = ar.microstrip_z0(3.0, 1.6, 0.035, 4.4)
        self.assertTrue(48 < z0 < 52, z0)
        self.assertTrue(3.0 < ee < 3.6, ee)

    def test_diff_pair_solver(self):
        h, t, er = 0.2104 / ar.MIL_MM, ar.OZ_MIL, 4.4
        w = ar.solve_width(90, 6.0, h, t, er)
        self.assertAlmostEqual(ar.diff_microstrip_z(w, 6.0, h, t, er), 90, places=3)
        # a wider gap means less coupling: the same width gives more ohms, so the solver widens the trace
        self.assertGreater(ar.solve_width(90, 12.0, h, t, er), w)
        self.assertIsNone(ar.solve_width(5, 6.0, h, t, er))

    def test_parsing(self):
        for name, v in (("+3V3", 3.3), ("+12V_RAW", 12), ("1V8", 1.8), ("+3.3V", 3.3), ("VBUS", 5), ("USB5V", 5),
                        ("5V0", 5.0), ("VCORE", None), ("IGN_12", None)):
            self.assertEqual(ar.net_volts(name), v, name)
        for val, r in (("15k", 15e3), ("330R", 330), ("4k7", 4700), ("0R", 0), ("120R_DNP", None), ("NC", None)):
            self.assertEqual(ar.res_ohms(val), r, val)


class PowerTree(unittest.TestCase):
    def test_linear_chain(self):
        b = supply_board()
        t = ar.PowerTree(b)
        self.assertEqual(t.rails, {"+5V_IN", "+3V3"})
        self.assertIn(("+5V_IN", "+3V3", "U2", "linear", True), t.edges)
        i33 = t.current("+3V3")
        self.assertAlmostEqual(i33, 0.15 + 3.3 / 330, places=6)  # STM32F4 + LED resistor
        self.assertAlmostEqual(t.current("+5V_IN"), i33, places=6)  # an LDO passes its load current
        self.assertTrue(any("U2" in r for r in t.explain("+3V3")))

    def test_regulator_rating_caps_the_estimate(self):
        b = supply_board("ESP32-WROOM", extra=[
            comp(f"U{9 + k}", 500, 600 * k - 600, [(i, "+3V3" if i < 3 else "GND" if i < 5 else f"Q{k}{i}", 40 * i, 0)
                                                   for i in range(1, 9)], "ESP32-WROOM") for k in range(3)])
        t = ar.PowerTree(b)
        self.assertEqual(t.current("+3V3"), 1.0)  # 4 x 0.5 A asked, the AMS1117 gives 1 A
        self.assertTrue(any("超过来源额定" in r for r in t.explain("+3V3")))

    def test_switcher_scales_by_power_and_diode_direction(self):
        j1 = comp("J1", -1500, 0, [(1, "+12V_IN", 0, 50), (2, "GND", 0, -50)], "CONN", "CONN-TH")
        d1 = two("D1", -1200, 0, "+12V", "+12V_IN", "SS34", "SMA")  # pin 1 = cathode
        u1 = comp("U1", -800, 0, [(1, "+12V", -60, 0), (2, "GND", 0, 0), (3, "+5V", 60, 0)], "K7805M-1000R3", "TH")
        u2 = comp("U2", 0, 0, [(i, "+5V" if i < 3 else "GND" if i < 5 else f"S{i}", 40 * i, 0) for i in range(1, 9)],
                  "TCAN1044")
        b = board([j1, d1, u1, u2])
        t = ar.PowerTree(b)
        self.assertIn(("+12V_IN", "+12V", "D1", "pass", True), t.edges)
        self.assertEqual(t.rated("+5V"), 1.0)
        self.assertAlmostEqual(t.current("+12V"), 0.075 * 5 / (0.85 * 12), places=6)
        self.assertAlmostEqual(t.current("+12V_IN"), t.current("+12V"), places=6)

    def test_pass_through_connector_is_local(self):
        j1 = comp("J1", -1500, 0, [(1, "IGN", 0, 50), (2, "GND", 0, -50)], "CONN", "CONN-TH")
        j2 = comp("J2", 1500, 0, [(1, "IGN", 0, 50), (2, "GND", 0, -50)], "CONN", "CONN-TH")
        d1 = two("D1", -1200, 0, "+12V", "IGN", "SS34", "SMA")
        u1 = comp("U1", 0, 0, [(i, "+12V" if i < 2 else "GND" if i < 3 else f"S{i}", 40 * i, 0) for i in range(1, 9)],
                  "LM358")
        c = [two(f"C{i}", 200 * i, 500, "+12V", "GND", "100nF", "C0603") for i in range(2)]
        t = ar.PowerTree(board([j1, j2, d1, u1, *c]))
        self.assertAlmostEqual(t.current("IGN"), 0.005 + 0.5, places=6)  # op-amp + J1 -> J2 pass-through
        self.assertAlmostEqual(t.current("+12V"), 0.005, places=6)  # the pass-through never reaches +12V
        self.assertEqual(t.volts["IGN"], 12)  # voltage borrowed across the diode

    def test_override(self):
        t = ar.PowerTree(supply_board(), {"currents": {"+3V3": 2.0}})
        self.assertEqual(t.current("+3V3"), 2.0)
        self.assertEqual(t.current("+5V_IN"), 1.0)  # still capped by the regulator


class Generate(unittest.TestCase):
    def test_rows_and_pad_limit(self):
        b = supply_board()
        spec = {"net_rules": {"default": {"width": 5, "clearance": 6}, "+3V3": {"width": 8, "clearance": 6}},
                "rules_gen": {"currents": {"+5V_IN": 3.0}}}
        g = ar.generate(b, spec)
        rows = {r["net"]: r for r in g["rows"]}
        self.assertEqual(rows["+3V3"]["hand"], {"width": 8, "clearance": 6})
        self.assertEqual(rows["+3V3"]["width"], 5)  # 160 mA -> the default
        r5 = rows["+5V_IN"]  # 3 A wants ~ 50 mil: clamped to max width, then to the SOT-223 / C0805 pads (30 mil)
        self.assertLessEqual(r5["width"], 30)
        self.assertTrue(any("焊盘" in c for c in r5["clamp"]))
        self.assertEqual(rows["GND"]["class"], "gnd")
        md = ar.report_md(g, "t")
        self.assertIn("| +3V3 |", md)

    def test_plane_net_uses_stub_current(self):
        b = supply_board()
        b.planes = {"GND": ["Bottom"], "+3V3": ["Bottom"]}
        g = ar.generate(b, {})
        rows = {r["net"]: r for r in g["rows"]}
        self.assertEqual(rows["+3V3"]["class"], "plane")
        self.assertIn("扇出", rows["+3V3"]["reason"][0])
        self.assertEqual(g["default"]["source"], "JLC 能力（≥4/4，取 5/6）")  # 2-layer board: JLC 4 / 4 mil

    def test_diff_pairs(self):
        u = comp("U1", 0, 0, [(1, "USB_DP", 0, 0), (2, "USB_DM", 20, 0), (3, "CAN_H", 200, 0), (4, "CAN_L", 220, 0),
                              (5, "GND", 400, 0)], "STM32F723", pad=(11, 50))  # F723: internal USB HS PHY
        j = comp("J1", 1000, 0, [(1, "USB_DP", 0, 0), (2, "USB_DM", 40, 0), (3, "CAN_H", 200, 0), (4, "CAN_L", 240, 0),
                                 (5, "GND", 400, 0)], "CONN", "CONN")
        b = board([u, j], layers=("Top", "Inner1", "Inner2", "Bottom"), planes={"GND": ["Inner1"]})
        g = ar.generate(b, {"net_rules": {"default": {"width": 5, "clearance": 6}}})
        pairs = {p["p"]: p for p in g["pairs"]}
        usb, can = pairs["USB_DP"], pairs["CAN_H"]
        self.assertTrue(usb["controlled"])
        self.assertLessEqual(usb["width"], 11)  # the 11 mil MCU pins
        self.assertGreaterEqual(usb["gap"], 3.5)
        self.assertLess(abs(usb["zdiff_calc"] - 90) / 90, 0.12)
        self.assertEqual(usb["max_skew_mm"], 1.0)
        self.assertEqual(usb["ref_net"], "GND")
        self.assertFalse(can["controlled"])
        self.assertIsNone(can["gap"])
        self.assertEqual(can["max_skew_mm"], 10.0)  # same budgets as semantic.diffpair_analysis
        g = ar.generate(b, {"net_rules": {"default": {"width": 5, "clearance": 6}},
                            "rules_gen": {"uncontrolled": ["usb"]}})
        usb = {p["p"]: p for p in g["pairs"]}["USB_DP"]
        self.assertEqual((usb["controlled"], usb["width"], usb["gap"], usb["max_skew_mm"]), (False, 5, None, 1.0))
        u.value = "STM32F407"  # only a full-speed PHY: no impedance control, slow-bus skew budget
        usb = {p["p"]: p for p in ar.generate(b, {"net_rules": {"default": {"width": 5, "clearance": 6}}})["pairs"]}["USB_DP"]
        self.assertEqual((usb["speed"], usb["controlled"], usb["width"], usb["max_skew_mm"]), ("fs", False, 5, 10.0))

    def test_apply_skew_budget_only_for_high_speed_pairs(self):
        # dsn_prep declares a pair's max_skew_mm in the DSN, where our Freerouting fork length-matches to it:
        # full-speed USB and slow buses keep the analysis default instead.
        def pairs_written(mcu):
            u = comp("U1", 0, 0, [(1, "USB_DP", 0, 0), (2, "USB_DM", 20, 0), (3, "CAN_H", 200, 0),
                                  (4, "CAN_L", 220, 0), (5, "GND", 400, 0)], mcu, pad=(11, 50))
            j = comp("J1", 1000, 0, [(1, "USB_DP", 0, 0), (2, "USB_DM", 40, 0), (3, "CAN_H", 200, 0),
                                     (4, "CAN_L", 240, 0), (5, "GND", 400, 0)], "CONN", "CONN")
            b = board([u, j], layers=("Top", "Inner1", "Inner2", "Bottom"), planes={"GND": ["Inner1"]})
            spec = {"net_rules": {"default": {"width": 5, "clearance": 6}}}
            ar.apply(spec, ar.generate(b, spec))
            return {d["p"]: d for d in spec["diff_pairs"]}
        hs = pairs_written("STM32F723")  # internal USB HS PHY
        self.assertEqual(hs["USB_DP"]["max_skew_mm"], 1.0)
        self.assertIn("gap_mil", hs["USB_DP"])
        self.assertNotIn("max_skew_mm", hs["CAN_H"])
        fs = pairs_written("STM32F407")  # full speed only
        self.assertNotIn("max_skew_mm", fs["USB_DP"])
        self.assertNotIn("gap_mil", fs["USB_DP"])

    def test_apply_never_overwrites_silently(self):
        b = supply_board()
        b.comps["U3"].pads[0].net = "USB_DP"
        b.comps["U3"].pads[1].net = "USB_DM"
        b.comps["U3"].value = "USB3300"  # high-speed PHY: the pair is impedance controlled
        spec = {"net_rules": {"default": {"width": 5, "clearance": 6}, "+5V_IN": {"width": 30, "clearance": 6}},
                "rules_gen": {"currents": {"+3V3": 1.0}},
                "diff_pairs": [{"p": "USB_DP", "n": "USB_DM", "max_skew_mm": 2.0}]}
        g = ar.generate(b, spec)
        res = ar.apply(spec, g)
        self.assertEqual(spec["net_rules"]["+5V_IN"], {"width": 30, "clearance": 6})  # hand value kept
        self.assertIn("+5V_IN", [k[1] for k in res["kept"]])
        self.assertGreater(spec["net_rules"]["+3V3"]["width"], 5)  # new entry
        dp = spec["diff_pairs"][0]
        self.assertEqual(dp["max_skew_mm"], 2.0)  # hand value kept
        self.assertIn("width_mil", dp)
        self.assertIn("gap_mil", dp)
        res = ar.apply(spec, ar.generate(b, spec), overwrite=True)
        self.assertNotEqual(spec["net_rules"]["+5V_IN"]["width"], 30)
        self.assertEqual(spec["diff_pairs"][0]["max_skew_mm"], 1.0)
        self.assertTrue(res["changed"])
        res = ar.apply(spec, ar.generate(b, spec))  # idempotent
        self.assertEqual((res["added"], res["changed"], res["kept"]), ([], [], []))
        spec["rules_gen"]["uncontrolled"] = ["usb"]  # the pair drops impedance control: geometry keys go too
        res = ar.apply(spec, ar.generate(b, spec))
        self.assertIn("width_mil", spec["diff_pairs"][0])
        self.assertTrue(res["kept"])
        ar.apply(spec, ar.generate(b, spec), overwrite=True)
        dp = spec["diff_pairs"][0]
        self.assertNotIn("width_mil", dp)
        self.assertNotIn("gap_mil", dp)
        self.assertIs(dp["impedance_controlled"], False)


def _board_json(b: Board) -> dict:
    return {"comps": [{"des": c.ref, "fp": c.fp, "x": c.x, "y": c.y, "rot": 0, "layer": 1, "value": c.value,
                       "bbox": {"minX": c.bbox[0], "minY": c.bbox[1], "maxX": c.bbox[2], "maxY": c.bbox[3]},
                       "pins": [{"n": p.num, "net": p.net, "x": p.x, "y": p.y} for p in c.pads]}
                      for c in b.comps.values()]}


class Cli(unittest.TestCase):
    def test_gen_and_apply(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "work"))
            with open(os.path.join(d, "work", "board.json"), "w", encoding="utf-8") as f:
                json.dump(_board_json(supply_board()), f)
            fp = os.path.join(d, "floorplan.json")
            text = '{\r\n    "board_half": 2000,\r\n    "net_rules": {"default": {"width": 5, "clearance": 6}},\r\n' \
                   '    "rules_gen": {"currents": {"+3V3": 1.0}}\r\n}\r\n'
            with open(fp, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["rules", "gen", "--work", d]), 0)
            self.assertIn("自动网络规则", out.getvalue())
            with open(fp, encoding="utf-8", newline="") as f:
                self.assertEqual(f.read(), text)  # no --apply: untouched
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["rules", "gen", "--work", d, "--apply", "--json"]), 0)
            doc = json.loads(out.getvalue())
            self.assertTrue(doc["applied"]["added"])
            with open(fp, encoding="utf-8", newline="") as f:
                new = f.read()
            self.assertIn("\r\n", new)
            self.assertNotIn("\n", new.replace("\r\n", ""))  # line endings kept
            spec = json.loads(new)
            self.assertIn("+3V3", spec["net_rules"])
            self.assertEqual(list(spec)[:2], ["board_half", "net_rules"])  # key order kept
            self.assertTrue(os.path.isfile(fp + ".bak"))

    def test_case_apply_needs_a_copy(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "fixtures", "b1"))
            with open(os.path.join(d, "fixtures", "b1", "board.json"), "w", encoding="utf-8") as f:
                json.dump(_board_json(supply_board()), f)
            cases = os.path.join(d, "cases.json")
            with open(cases, "w", encoding="utf-8") as f:
                json.dump({"fixtures": "fixtures", "cases": [{"name": "b1"}]}, f)
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["rules", "gen", "--case", "b1", "--cases", cases, "--apply"]), 2)
            copy = os.path.join(d, "fp.json")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["rules", "gen", "--case", "b1", "--cases", cases, "--apply",
                                       "--floorplan", copy]), 0)
            with open(copy, encoding="utf-8") as f:
                self.assertIn("default", json.load(f)["net_rules"])
            self.assertFalse(os.path.exists(os.path.join(d, "fixtures", "b1", "floorplan.json")))


if __name__ == "__main__":
    unittest.main()
