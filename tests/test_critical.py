"""Critical nets first: DSN restriction, protected wiring, session copper, survival check, stage-1 choice."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from free_router import bench, critical  # noqa: E402
from free_router.dsn import _kid, _kids, parse_sexpr, read_dsn  # noqa: E402
from free_router.route_evidence import attach_route_evidence  # noqa: E402

DSN = """(PCB "t"
  (parser (string_quote ") (host_cad "x"))
  (resolution mil 1000)
  (structure
    (boundary (path signal 0 0 0 1000 0 1000 600 0 600 0 0))
    (via via0)
    (layer TopLayer (type signal))
    (layer Inner1 (type power))
    (layer BottomLayer (type signal))
    (plane GND (polygon Inner1 0 10 10 990 10 990 590 10 590))
  )
  (placement (component u1 (place u1 0 0 front 0)))
  (library
    (image u1
      (pin p1 a1 100 300) (pin p1 a2 900 300)
      (pin p1 b1 100 250) (pin p1 b2 900 250)
      (pin p1 g1 500 100) (pin p1 g2 500 500))
    (padstack p1 (shape (circle TopLayer 20 0 0)))
    (padstack via0 (shape (circle TopLayer 24 0 0)) (shape (circle BottomLayer 24 0 0))))
  (network
    (net USB_DP (pins u1-a1 u1-a2))
    (net USB_DM (pins u1-b1 u1-b2))
    (net "SIG 1" (pins u1-g1 u1-g2))
    (net GND (pins))
    (class USB_DP USB_DP (circuit (use_via via0)) (rule (width 5) (clearance 6)))
    (class USB_DM USB_DM (rule (width 5)))
    (class rest "SIG 1" GND (rule (width 8)))
  )
)
"""

SES = """(session s (routes (resolution mil 1000)
  (network_out
    (net "USB_DP" (wire (path TopLayer 5000 100000 300000 900000 300000) (type protect)))
    (net "USB_DM"
      (wire (path TopLayer 5000 100000 250000 500000 250000))
      (via via0 500000 250000)
      (wire (path BottomLayer 5000 500000 250000 900000 250000)))
    (net "SIG 1" (wire (path BottomLayer 8000 500000 100000 500000 500000))))))"""


def _network(text):
    return _kid(parse_sexpr(text), "network")


class Restrict(unittest.TestCase):
    def test_keeps_only_critical_nets_and_their_classes(self):
        out = critical.restrict_dsn(DSN, ["USB_DP", "USB_DM"])
        self.assertEqual(critical.dsn_nets(out), ["USB_DP", "USB_DM"])
        net = _network(out)
        self.assertEqual([c[1] for c in _kids(net, "class")], ["USB_DP", "USB_DM"])
        # the dropped nets' pins stay on the board as obstacles; planes stay
        d = read_dsn(out)
        self.assertEqual(len(d["pins"]), 6)
        self.assertIn("(plane GND", out)
        # everything outside the network is byte for byte the same
        self.assertEqual(out[:out.index("(network")], DSN[:DSN.index("(network")])

    def test_class_members_are_filtered(self):
        out = critical.restrict_dsn(DSN, ["SIG 1"])
        cls = _kids(_network(out), "class")
        self.assertEqual(len(cls), 1)
        self.assertEqual(cls[0][1:3], ["rest", "SIG 1"])
        self.assertNotIn("GND", [v for v in cls[0] if not isinstance(v, list)])
        self.assertIn('"SIG 1"', out)

    def test_use_layer(self):
        out = critical.restrict_dsn(DSN, ["USB_DP", "USB_DM"], ["TopLayer"])
        for c in _kids(_network(out), "class"):
            circ = _kid(c, "circuit")
            self.assertEqual(_kid(circ, "use_layer"), ["use_layer", "TopLayer"])
        dp = [c for c in _kids(_network(out), "class") if c[1] == "USB_DP"][0]
        self.assertEqual(_kid(_kid(dp, "circuit"), "use_via"), ["use_via", "via0"])  # rest of the circuit kept

    def test_partial_nets_and_layers_only_for_the_critical_ones(self):
        out = critical.restrict_dsn(DSN, ["USB_DP"], ["TopLayer"], pins={"SIG 1": ["u1-g1"]}, layer_nets=["USB_DP"])
        self.assertEqual(read_dsn(out)["nets"], {"USB_DP": ["u1-a1", "u1-a2"], "SIG 1": ["u1-g1"]})
        cls = {c[1]: c for c in _kids(_network(out), "class")}
        self.assertEqual(sorted(cls), ["USB_DP", "rest"])
        self.assertIsNotNone(_kid(_kid(cls["USB_DP"], "circuit"), "use_layer"))
        self.assertIsNone(_kid(cls["rest"], "circuit"))
        # a class mixing critical and context nets is split: only the critical part gets the layer rule
        mixed = DSN.replace("(class USB_DM USB_DM (rule (width 5)))", "(class USB_DM USB_DM USB_DP (rule (width 5)))")
        mixed = mixed.replace("(class USB_DP USB_DP (circuit (use_via via0)) (rule (width 5) (clearance 6)))", "")
        out = critical.restrict_dsn(mixed, ["USB_DP", "USB_DM"], ["TopLayer"], layer_nets=["USB_DP"])
        cls = {c[1]: c for c in _kids(_network(out), "class")}
        self.assertEqual(cls["USB_DM"][2], "USB_DM")
        self.assertEqual(cls["USB_DM_fr_layer"][2], "USB_DP")
        self.assertIsNotNone(_kid(_kid(cls["USB_DM_fr_layer"], "circuit"), "use_layer"))

    def test_context_pins(self):
        # GND gets a plane and a pin next to USB_DP's a1: plane nets only bring the nearby pins
        dsn = DSN.replace("(net GND (pins))", "(net GND (pins u1-c1 u1-c2))").replace(
            "(pin p1 g1 500 100)", "(pin p1 g1 500 100) (pin p1 c1 130 300) (pin p1 c2 600 100)")
        c = critical.context_pins(dsn, ["USB_DP"], 60)
        self.assertEqual(c, {"nets": ["USB_DM"], "pins": {"GND": ["u1-c1"]}})
        self.assertEqual(critical.context_pins(dsn, ["USB_DP"], 0), {"nets": [], "pins": {}})

    def test_signal_layers(self):
        self.assertEqual(critical.signal_layers(DSN), ["TopLayer", "BottomLayer"])


class Wiring(unittest.TestCase):
    def test_read_copper_converts_units_and_keeps_type(self):
        c = critical.read_copper(SES, {"USB_DP", "USB_DM"})
        self.assertEqual(len(c["wires"]), 3)
        self.assertEqual(c["wires"][0]["type"], "protect")
        self.assertEqual(c["wires"][0]["pts"], [(100.0, 300.0), (900.0, 300.0)])
        self.assertEqual(c["vias"], [{"net": "USB_DM", "padstack": "via0", "x": 500.0, "y": 250.0, "type": None}])

    def test_inject_adds_protected_wiring(self):
        c = critical.read_copper(SES)
        out = critical.inject_wiring(DSN, c)
        w = _kid(parse_sexpr(out), "wiring")
        wires, vias = _kids(w, "wire"), _kids(w, "via")
        self.assertEqual(len(wires), 4)
        self.assertEqual(vias[0][:4], ["via", "via0", "500", "250"])
        self.assertTrue(all(_kid(x, "type") == ["type", "protect"] for x in wires + vias))
        self.assertIn('(net "SIG 1")', out)
        self.assertEqual(_kid(wires[0], "path")[:4], ["path", "TopLayer", "5", "100"])
        # a second injection goes into the same wiring scope
        out2 = critical.inject_wiring(out, {"wires": [], "vias": [{"net": "USB_DP", "padstack": "via0", "x": 1, "y": 2}]})
        self.assertEqual(len(_kids(parse_sexpr(out2), "wiring")), 1)
        self.assertEqual(len(_kids(_kid(parse_sexpr(out2), "wiring"), "via")), 2)

    def test_inject_in_mm_units(self):
        mm = DSN.replace("(resolution mil 1000)", "(resolution mm 1000)")
        out = critical.inject_wiring(mm, {"wires": [], "vias": [{"net": "USB_DP", "padstack": "via0", "x": 1000, "y": 0}]})
        self.assertEqual(_kids(_kid(parse_sexpr(out), "wiring"), "via")[0][2], "25.4")

    def test_round_trip_is_intact_and_changes_are_caught(self):
        locked = critical.read_copper(SES, {"USB_DP", "USB_DM"})
        final = {"wires": [dict(w, type="protect") for w in locked["wires"]],
                 "vias": [dict(v, type="protect") for v in locked["vias"]]}
        self.assertTrue(critical.check_intact(locked, final)["intact"])
        moved = {"wires": final["wires"], "vias": [dict(final["vias"][0], x=510.0)]}
        self.assertFalse(critical.check_intact(locked, moved)["intact"])
        extra = {"wires": final["wires"] + [{"net": "USB_DP", "layer": "TopLayer", "width": 5, "type": None,
                                             "pts": [(0, 0), (10, 0)]}], "vias": final["vias"]}
        r = critical.check_intact(locked, extra)
        self.assertFalse(r["intact"])
        self.assertTrue(any("unlocked" in p for p in r["problems"]))
        # split wires with the same copper still count as intact
        w = final["wires"][0]
        split = {"wires": [dict(w, pts=[(100.0, 300.0), (400.0, 300.0)]), dict(w, pts=[(400.0, 300.0), (900.0, 300.0)])]
                 + final["wires"][1:], "vias": final["vias"]}
        self.assertTrue(critical.check_intact(locked, split)["intact"])


class Stage1(unittest.TestCase):
    def test_tries(self):
        ids = [t["id"] for t in critical.tries(["TopLayer", "BottomLayer"])]
        self.assertEqual(ids, ["base", "seed2", "seed3", "p-first", "n-first", "via200", "dir2.5", "only-TopLayer",
                               "only-BottomLayer"])
        self.assertEqual([t["id"] for t in critical.tries([], seq=False, seeds=())], ["base", "via200", "dir2.5"])
        self.assertEqual(critical.tries([])[1]["params"], {bench.SEED_KEY: "2"})

    def test_try_cost(self):
        c = critical.read_copper(SES, {"USB_DP", "USB_DM"})
        pair = {"p": "USB_DP", "n": "USB_DM", "multidrop": False, "skew_mm": 1.5, "budget_mm": 1.0,
                "vias_p": 0, "vias_n": 1, "coupling": 0.5}
        r = critical.try_cost([pair], ["USB_DP", "USB_DM"], c, {"incomplete": 0, "violations": 0})
        self.assertEqual(r["vias"], 1)
        self.assertAlmostEqual(r["diff"], 5 * 0.5 + 5 * 1 + 10 * 0.5)
        self.assertAlmostEqual(r["mm"], 1600 * 0.0254, places=2)
        # a multi-drop pair has no skew term; open connections dominate
        r2 = critical.try_cost([dict(pair, multidrop=True)], ["USB_DP", "USB_DM"], c, {"incomplete": 1, "violations": 0})
        self.assertAlmostEqual(r2["diff"], 10.0)
        self.assertGreater(r2["cost"], 200)

    def test_route_critical_first_locks_the_best_try(self):
        """Both stages with a stand-in router: stage 1 tries write sessions of different quality, the cheapest is
        locked into the stage-2 DSN as protect, and the final session is checked."""
        good = SES.replace("(via via0 500000 250000)", "").replace("BottomLayer 5000 500000 250000",
                                                                   "TopLayer 5000 500000 250000")
        with tempfile.TemporaryDirectory() as d:
            dsn = os.path.join(d, "route.dsn")
            with open(dsn, "w", encoding="utf-8") as f:
                f.write(DSN)
            seen = {}

            def fake_router(args, log_path, timeout_s):
                src, out = args[args.index("-de") + 1], args[args.index("-do") + 1]
                with open(src, encoding="utf-8") as f:
                    text = f.read()
                seen[os.path.basename(src)] = text
                if os.path.basename(src) == "stage2.dsn":  # the router writes locked copper back as protect
                    w = critical.read_copper(good)
                    body = "".join(f"(net \"{x['net']}\" (wire (path {x['layer']} 5000 "
                                   + " ".join(f"{int(a * 1000)} {int(b * 1000)}" for a, b in x["pts"])
                                   + ") (type protect)))" for x in w["wires"] if x["net"] != "SIG 1")
                    ses = f"(session s (routes (resolution mil 1000) (network_out {body})))"
                else:
                    ses = good if os.path.basename(src) == "only-TopLayer.dsn" else SES
                with open(out, "w", encoding="utf-8") as f:
                    f.write(ses)
                return attach_route_evidence(
                    {"exit": 0, "killed": False, "seconds": 0.5, "timed_out": False, "incomplete": 0,
                     "total_violations": 0, "pre_existing_violations": 0, "input_dsn_file": src},
                    src, out)

            pairs = [{"p": "USB_DP", "n": "USB_DM", "multidrop": False, "skew_mm": 0.0, "budget_mm": 1.0,
                      "vias_p": 0, "vias_n": 0, "coupling": 0.9}]
            sel = {"pairs": [{"p": "USB_DP", "n": "USB_DM", "multidrop": False}], "nets": ["USB_DM", "USB_DP"]}
            with mock.patch.object(bench, "run_router", side_effect=fake_router), \
                    mock.patch.object(critical, "_pair_metrics", return_value=pairs), \
                    mock.patch.object(critical, "critical_nets", return_value=sel), \
                    mock.patch("free_router.io_easyeda.load_board", return_value=None):
                r = critical.route_critical_first("fr", dsn, os.path.join(d, "route.ses"), os.path.join(d, "r.log"),
                                                  {"board": "b.json"}, 30, 60, {"x": "1"}, jobs=2)
            c = r["critical"]
            self.assertEqual(c["chosen"], "only-TopLayer")  # no via -> cheapest
            self.assertEqual(len(c["tries"]), 7)  # no context net near the pair: no seed tries
            self.assertTrue(c["intact"], c.get("problems"))
            self.assertIn("(type protect)", seen["stage2.dsn"])
            self.assertEqual(critical.dsn_nets(seen["stage2.dsn"]), ["USB_DP", "USB_DM", "SIG 1", "GND"])
            self.assertEqual(critical.dsn_nets(seen["base.dsn"]), ["USB_DP", "USB_DM"])
            self.assertEqual(critical.dsn_nets(seen["p-first-a.dsn"]), ["USB_DP"])
            self.assertIn("(type protect)", seen["p-first.dsn"])  # P locked while N is routed
            self.assertIsNone(c["fallback"])


class BenchOption(unittest.TestCase):
    def test_bench_run_critical_first_without_pairs_routes_plainly(self):
        try:
            import test_bench as tb
        except ImportError:
            from tests import test_bench as tb
        import contextlib
        import io
        from free_router.cli import main
        with tempfile.TemporaryDirectory() as d:
            cases = tb._setup(d)
            with contextlib.redirect_stdout(io.StringIO()):
                main(["bench", "freeze", "--cases", cases])

            def fake_router(args, log_path, timeout_s):
                src, out = args[args.index("-de") + 1], args[args.index("-do") + 1]
                tb._write(out, tb.SES)
                return attach_route_evidence(
                    {"exit": 0, "killed": False, "seconds": 1.0, "timed_out": False, "incomplete": 0,
                     "total_violations": 0, "pre_existing_violations": 0, "input_dsn_file": src},
                    src, out)

            out = os.path.join(d, "run")
            with mock.patch.object(bench, "find_router", return_value="fr"),                     mock.patch.object(bench, "run_router", side_effect=fake_router) as rr:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["bench", "run", "--cases", cases, "--out", out, "--critical-first"]), 0)
            self.assertEqual(rr.call_count, 1)  # nothing to lock: one plain route
            doc = bench.read_results(out)
            self.assertEqual(doc["meta"]["options"]["critical_first"], "p2p")
            r = doc["cases"][0]
            self.assertTrue(r["gate"])
            self.assertEqual(r["critical"]["fallback"], "no critical nets")
            with open(os.path.join(out, "summary.md"), encoding="utf-8") as f:
                self.assertIn("## 关键网络先布", f.read())


if __name__ == "__main__":
    unittest.main()
