"""Benchmark harness: fixtures, router command line, scoring, the full case pipeline with a stand-in router."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from free_router import bench  # noqa: E402
from free_router.cli import main  # noqa: E402

BOARD = {"comps": [
    {"des": "R1", "fp": "R0603", "layer": 1, "rot": 0, "x": -200, "y": 0,
     "bbox": {"minX": -240, "minY": -20, "maxX": -160, "maxY": 20},
     "pins": [{"n": "1", "net": "S", "x": -220, "y": 0}, {"n": "2", "net": "GND", "x": -180, "y": 0}]},
    {"des": "R2", "fp": "R0603", "layer": 1, "rot": 0, "x": 200, "y": 0,
     "bbox": {"minX": 160, "minY": -20, "maxX": 240, "maxY": 20},
     "pins": [{"n": "1", "net": "S", "x": 180, "y": 0}, {"n": "2", "net": "GND", "x": 220, "y": 0}]}]}
FLOORPLAN = {"board_half_x": 500, "board_half_y": 300}
# S routed on top; DSN frame = lower-left corner origin, 1/1000 mil units
SES = """(session s (routes (resolution mil 1000)
  (library_out (padstack via0 (shape (circle TopLayer 24000 0 0)) (shape (circle BottomLayer 24000 0 0))))
  (network_out
    (net S (wire (path TopLayer 5000 280000 300000 680000 300000)))
    (net GND (wire (path TopLayer 5000 320000 300000 720000 300000))))))"""
# stand-in for dsn_prep.py: copy the raw DSN
PREP = "import shutil, sys\nshutil.copy(sys.argv[1], sys.argv[2])\nprint('planes: none')\n"


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


def _setup(d):
    src = os.path.join(d, "pcb_work")
    _write(os.path.join(src, "floorplan.json"), FLOORPLAN)
    _write(os.path.join(src, "work", "board.json"), BOARD)
    _write(os.path.join(src, "work", "route_raw.dsn"), "(pcb x)")
    _write(os.path.join(d, "prep.py"), PREP)
    cases = os.path.join(d, "cases.json")
    _write(cases, {"dsn_prep": "prep.py", "fixtures": "fx",
                   "cases": [{"name": "a", "source": src, "timeout_s": 60}]})
    return cases


class Bench(unittest.TestCase):
    def test_freeze_copies_inputs_and_skips_existing(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = bench.load_cases(_setup(d))
            r = bench.freeze(cfg)
            self.assertTrue(r[0]["status"].startswith("frozen"))
            fx = os.path.join(d, "fx", "a")
            self.assertEqual(sorted(os.listdir(fx)), ["board.json", "floorplan.json", "meta.json", "route_raw.dsn"])
            self.assertIn("exists", bench.freeze(cfg)[0]["status"])

    def test_router_args(self):
        a = bench.router_args("fr", "in.dsn", "out.ses", 20, 125, params={"scoring.via_costs": 30})
        self.assertIn("--router.job_timeout=00:02:00", a)
        self.assertIn("--router.optimizer.enabled=false", a)
        self.assertIn("--router.scoring.via_costs=30", a)
        self.assertIn("--router.automatic_neckdown=false", a)
        self.assertIn("--router.automatic_neckdown=true",
                      bench.router_args("fr", "i", "o", 20, 125, params={"automatic_neckdown": "true"}))
        self.assertNotIn("--router.optimizer.enabled=false", bench.router_args("fr", "i", "o", 20, 125, optimize=True))

    def test_router_jar_runs_with_java(self):
        with tempfile.TemporaryDirectory() as d:
            jar = os.path.join(d, "freerouting-fork.jar")
            jdk = os.path.join(d, "jdk")
            java = os.path.join(jdk, "bin", "java" + (".exe" if os.name == "nt" else ""))
            _write(jar, "")
            _write(java, "")
            # FREEROUTING_JAVA may be the java executable or the JDK home; options go before -jar
            for jv in (java, jdk):
                env = {"FREEROUTING_CLI": jar, "FREEROUTING_JAVA": jv, "FREEROUTING_JAVA_OPTS": "-Xmx2g -Xss8m"}
                with mock.patch.dict(os.environ, env):
                    self.assertEqual(bench.find_router(), jar)
                    a = bench.router_args(bench.find_router(), "in.dsn", "out.ses", 20, 125)
                self.assertEqual(a[:6], [java, "-Xmx2g", "-Xss8m", "-jar", jar, "-de"])
                self.assertIn("--router.automatic_neckdown=false", a)
            # no FREEROUTING_JAVA: java from PATH
            with mock.patch.dict(os.environ, {"FREEROUTING_CLI": jar}), \
                    mock.patch.object(bench.shutil, "which", return_value="/usr/bin/java"):
                os.environ.pop("FREEROUTING_JAVA", None)
                os.environ.pop("FREEROUTING_JAVA_OPTS", None)
                self.assertEqual(bench.router_args(jar, "i", "o", 20, 125)[:3], ["/usr/bin/java", "-jar", jar])
            with mock.patch.dict(os.environ, {"FREEROUTING_CLI": jar, "FREEROUTING_JAVA": os.path.join(d, "nope")}):
                self.assertRaises(FileNotFoundError, bench.find_router)
        # the native CLI is still run directly
        self.assertEqual(bench.router_args("fr.exe", "i", "o", 20, 125)[:2], ["fr.exe", "-de"])

    def test_score_gate(self):
        m = {"unrouted": 0, "vias_signal": 10, "vias_plane_fanout": 4, "total_mm": 100.0, "plane_net_trace_mm": 0.0,
             "plane_layer_signal_mm": 0.0, "detour_p90": 1.5,
             "diff_pairs": [{"skew_mm": 3.0, "budget_mm": 1.0, "vias_p": 1, "vias_n": 2, "coupling": 0.5}]}
        ok = bench.score({"incomplete": 0, "violations": 0}, m)
        self.assertTrue(ok["gate"])
        self.assertAlmostEqual(ok["score"], 10 + 1 + 5 + 10 + (10 + 5 + 5))
        bad = bench.score({"incomplete": 2, "violations": 1}, m)
        self.assertFalse(bad["gate"])
        self.assertAlmostEqual(bad["score"] - ok["score"], 2 * 200 + 100)
        fs = bench.score({"incomplete": 0, "violations": 0},
                         {**m, "diff_pairs": [{**m["diff_pairs"][0], "speed": "fs"}]})
        self.assertAlmostEqual(ok["score"] - fs["score"], 5)  # coupling counts only for high-speed pairs
        thin = bench.score({"incomplete": 0, "violations": 0}, {**m, "thin_traces": 2})
        self.assertFalse(thin["gate"])  # neck-downs below the fab minimum fail the gate
        self.assertEqual(thin["score"], ok["score"])

    def test_fab_min_width(self):
        with tempfile.TemporaryDirectory() as d:
            fp = os.path.join(d, "floorplan.json")
            self.assertEqual(bench.fab_min_width(fp), bench.FAB_MIN_WIDTH)  # missing file -> default
            _write(fp, json.dumps({"min_width": 4}))
            self.assertEqual(bench.fab_min_width(fp), 4.0)

    def test_run_scores_the_session_and_compare_marks_regressions(self):
        with tempfile.TemporaryDirectory() as d:
            cases = _setup(d)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["bench", "freeze", "--cases", cases]), 0)

            def fake_router(args, log_path, timeout_s):
                _write(args[args.index("-do") + 1], SES)
                _write(log_path, "incomplete connections: 0, clearance violations: 0")
                from free_router.route_evidence import attach_route_evidence
                src, output = args[args.index("-de") + 1], args[args.index("-do") + 1]
                return attach_route_evidence(
                    {"exit": 0, "killed": False, "seconds": 1.0, "timed_out": False, "incomplete": 0,
                     "total_violations": 0, "pre_existing_violations": 0, "input_dsn_file": src},
                    src, output)

            out = os.path.join(d, "run1")
            with mock.patch.object(bench, "find_router", return_value="fr"), \
                    mock.patch.object(bench, "run_router", side_effect=fake_router):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["bench", "run", "--cases", cases, "--out", out]), 0)
            doc = bench.read_results(out)
            r = doc["cases"][0]
            self.assertNotIn("error", r)
            self.assertTrue(r["gate"])
            self.assertEqual(r["metrics"]["unrouted"], 0)
            self.assertAlmostEqual(r["metrics"]["total_mm"], 20.3, places=1)  # 2 x 400 mil
            self.assertTrue(os.path.isfile(os.path.join(out, "summary.md")))
            # a worse run against it: more vias -> bold delta
            worse = json.loads(json.dumps(doc))
            worse["cases"][0]["metrics"]["vias_signal"] += 3
            worse["cases"][0]["score"] += 3
            md = bench.summary_md(worse, doc)
            self.assertIn("**3 (+3)**", md)

    def test_grid_combinations_and_seed_pooling(self):
        g = bench.parse_grid(["a.x=1,2", "autorouter.item_order_seed=1,2,3"])
        self.assertEqual(len(bench.combos(g)), 6)
        self.assertEqual(bench.combos({"a": ["1", "2", "3"], "b": ["x", "y"]}, "axes"),
                         [{"a": "1", "b": "x"}, {"a": "2", "b": "x"}, {"a": "3", "b": "x"}, {"a": "1", "b": "y"}])
        runs = []
        for p in bench.combos(g):
            s = 100 + 10 * int(p["a.x"]) + int(p["autorouter.item_order_seed"])
            runs.append({"tag": bench.combo_tag(p), "params": p, "total": {"score": s, "gate": True},
                         "cases": {"b1": {"score": s, "score_route": s - 5, "vias_signal": 10, "total_mm": 50.0, "gate": True}}})
        groups = bench.seed_groups({"meta": {"cases": ["b1"], "grid": g}, "runs": runs})
        self.assertEqual([gr["params"] for gr in groups], [{"a.x": "1"}, {"a.x": "2"}])
        self.assertEqual(groups[0]["cases"]["b1"]["score_mean"], 112.0)
        self.assertEqual(groups[0]["cases"]["b1"]["score_best"], 111)
        self.assertEqual(groups[0]["cases"]["b1"]["gate"], "3/3")

    def test_missing_fixture_is_reported_per_case(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = bench.load_cases(_setup(d))
            r = bench.run_case(cfg, cfg["cases"][0], os.path.join(d, "o"), {}, "fr")
            self.assertIn("bench freeze", r["error"])
            self.assertFalse(r["gate"])


if __name__ == "__main__":
    unittest.main()
