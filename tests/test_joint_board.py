"""Read-only integration checks on the local 55 mm snapshot when present."""
import hashlib
import json
from pathlib import Path
import unittest

from free_router.corner_channel import solve_corner
from free_router.fanout_escape import path_changes
from free_router.plane_evidence import plane_contacts
from free_router.branch_pair import branch_quality, branch_reasons, compact_branches, editor_skew_limit
from free_router.loop_prune import prune
from free_router.phase import rebalance
from free_router.refine import quality
from free_router.si import run_si
from free_router.via_contacts import audit
from free_router.io_easyeda import load_workdir
from free_router.native_patch import verify
from free_router.pair_path import channels, measure
from free_router.spacing import editor_gaps

RUNS = Path(__file__).resolve().parents[1] / "runs"
CASE = RUNS / "vl822-joint-20261212"
OLD = RUNS / "vl822-pair-repair-20261212"
Z_FILE = RUNS / "usb3-hub-mini-live-20261211" / "verified-55-six" / "p4-3313-z.json"
CHANNEL_FILE = RUNS / "vl822-tool-limit-20261212" / "channels.json"
LAYOUT = RUNS / "vl822-layout-20261212"
CROSSOVER = RUNS / "vl822-crossover-20261212"
MIRRORED = RUNS / "vl822-mirrored-20261212"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


@unittest.skipUnless((CASE / "fresh-verified" / "report.json").exists(), "VL822 snapshots not installed")
class TestBoard(unittest.TestCase):
    @unittest.skipUnless((MIRRORED / "audit-stripped.json").exists(), "Mirrored trial not installed")
    def test_all_pairs_without_dsn_wiring(self):
        from bench.audit_pair_trial import verify as audit_trial

        routed = MIRRORED / "route-stripped"
        result = audit_trial(
            CASE / "junctionverified-audit",
            MIRRORED / "input-stripped",
            routed,
            routed / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual((result["omitted"], result["pair_count"], result["signal_nets"]), (73, 20, 33))
        self.assertEqual(result["endpoint_groups"], 21)
        self.assertEqual(result["dsn_wiring_removed"], 1665)
        self.assertEqual(result["withheld_hints"], {"vias": 3, "wires": 7})
        self.assertEqual(result["issues"], [])
        self.assertLess(result["max_skew_mm"], 0.024)
        self.assertEqual(result["board_uncoupled_mid_mm"], 0)
        branch = result["branches"]["DP20"]
        self.assertLess(branch["worst_mm"], 1.074)
        self.assertLess(branch["planar_total_skew_mm"], 0.222)
        self.assertEqual(branch["unpaired_vias"], 0)
        self.assertIn("connector_tie_growth", branch["retrofit_rejections"])
        self.assertEqual(result["freerouting"]["bodies"]["violations"], {"track_dangling": 22})
        self.assertEqual(result["drill_check"]["checked"], 50)
        self.assertGreaterEqual(result["drill_check"]["drill_to_drill_mil"], 14.19)
        self.assertEqual(len(result["landing_review"]["changed_track_nets"]), 73)
        for tag in ("launch", "repeat", "final", "checked"):
            saved = MIRRORED / ("route-" + tag) / "tracks.json"
            if saved.exists():
                self.assertEqual(hashlib.sha256(saved.read_bytes()).hexdigest(), result["sha256"])

    @unittest.skipUnless((MIRRORED / "audit-isolated.json").exists(), "Single branch trial not installed")
    def test_mirrored_pair_displaces_only_one_control(self):
        from bench.audit_pair_trial import verify as audit_trial

        routed = MIRRORED / "route-isolated"
        result = audit_trial(
            CROSSOVER / "route-gated",
            MIRRORED / "input-isolated",
            routed,
            routed / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual(
            (result["omitted"], result["point_to_point_count"], result["endpoint_groups"]), (2, 0, 2)
        )
        self.assertEqual(result["branch_max_skew_mm"], result["branches"]["DP20"]["worst_mm"])
        (control,) = read(routed / "report.json")["control_paths"]
        self.assertEqual(control["net"], "IN_CC1")
        self.assertLess(control["delta_mm"], 0.106)
        self.assertEqual(control["before_spans"], control["after_spans"])

    @unittest.skipUnless((MIRRORED / "route-pair" / "tracks.json").exists(), "Return rejection not installed")
    def test_reject_stitch_over_real_plane_opening(self):
        from bench.audit_pair_trial import verify as audit_trial

        routed = MIRRORED / "route-pair"
        with self.assertRaisesRegex(ValueError, "via is dangling"):
            audit_trial(
                CROSSOVER / "route-gated",
                MIRRORED / "input-pair",
                routed,
                routed / "physical",
                read(Z_FILE),
                read(CHANNEL_FILE),
            )

    @unittest.skipUnless((MIRRORED / "audit-adaptive.json").exists(), "Indirect trial not installed")
    def test_shifted_bridge_after_indirect_blockage(self):
        from bench.audit_pair_trial import verify as audit_trial

        routed = MIRRORED / "route-adaptive"
        result = audit_trial(
            CASE / "junctionverified-audit",
            MIRRORED / "input-shift",
            routed,
            routed / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertFalse(read(MIRRORED / "route-perturbed" / "report.json")["accepted"])
        self.assertEqual(result["omitted"], 73)
        self.assertEqual({r["ref"] for r in result["placements"]}, {"CTX9", "CTX10"})
        self.assertEqual(result["issues"], [])
        last = read(routed / "report.json")["attempts"][-1]
        self.assertEqual(last["placement"]["conflict_chain"]["via_pair"], "DP17")
        self.assertEqual(last["placement"]["delta_mil"], [0, 8])
        self.assertEqual(last["deferred"], ["DP8"])
        self.assertFalse(any(row.get("reused") for row in last["searches"]))

    @unittest.skipUnless((CROSSOVER / "physical-final" / "report.json").exists(), "Crossover trial not installed")
    def test_crossover_trial_and_rejected_corner(self):
        from bench.audit_pair_trial import verify as audit_trial

        def check(tag):
            return audit_trial(CASE / "junctionverified-audit", LAYOUT / "input-71", CROSSOVER / ("route-" + tag),
                               CROSSOVER / ("physical-" + tag), read(Z_FILE), read(CHANNEL_FILE))

        result = check("final")
        self.assertEqual((result["omitted"], result["pair_count"], result["signal_nets"]), (71, 19, 33))
        self.assertLess(result["max_length_increase_mm"], 1.84)
        self.assertLess(result["pairs"]["DP12"]["path"]["p"]["mm"], 28)
        self.assertEqual(result["uncoupled_mid_mm"], 0)
        self.assertLess(result["max_skew_mm"], .024)
        if (CROSSOVER / "physical-first" / "report.json").exists():
            with self.assertRaisesRegex(ValueError, "Frozen clearance violation"):
                check("first")

    @unittest.skipUnless((CROSSOVER / "physical-short" / "report.json").exists(), "Shortening trial not installed")
    def test_shortening_preserves_closed_neighbours_and_layer_balance(self):
        from bench.audit_pair_trial import verify as audit_trial

        result = audit_trial(LAYOUT / "route-71h", None, CROSSOVER / "route-short", CROSSOVER / "physical-short",
                             read(Z_FILE), read(CHANNEL_FILE))
        self.assertEqual((result["omitted"], result["pair_count"], result["signal_nets"]), (0, 1, 0))
        self.assertLess(max(result["pairs"]["DP12"]["delta_mm"]), -14.9)
        self.assertLess(result["pairs"]["DP12"]["layer_mismatch_mm"], .49)

    @unittest.skipUnless((LAYOUT / "physical-71h" / "report.json").exists(), "Full point-to-point trial not installed")
    def test_independent_physical_audit_of_all_point_to_point_pairs(self):
        from bench.audit_pair_trial import verify as audit_trial

        checked = audit_trial(CASE / "junctionverified-audit", LAYOUT / "input-71", LAYOUT / "route-71h",
                              LAYOUT / "physical-71h", read(Z_FILE), read(CHANNEL_FILE))
        self.assertEqual((checked["omitted"], checked["pair_count"], checked["signal_nets"]), (71,19,33))
        self.assertEqual(len(checked["adjacent_pair_paths"]), 6)
        self.assertEqual(len(checked["ordinary_paths"]), 51)
        self.assertEqual(checked["uncoupled_mid_mm"], 0)
        self.assertLess(checked["max_skew_mm"], .024)
        self.assertEqual(len(checked["channels"]), 5)
        self.assertGreaterEqual(checked["minimum_track_to_unrelated_non_ground_via_mil"][0],9.35)
        report = read(LAYOUT / "route-71h" / "report.json")
        self.assertEqual(len(report["inferred_channels"]), 5)
        self.assertTrue(any(row.get("reused") for row in report["searches"]))

    @unittest.skipUnless((LAYOUT / "physical-71g" / "report.json").exists(), "Via corner trial not installed")
    def test_independent_audit_rejects_connected_candidate_with_hole_clearance(self):
        from bench.audit_pair_trial import verify as audit_trial

        with self.assertRaisesRegex(ValueError, "Frozen clearance violation"):
            audit_trial(CASE / "junctionverified-audit", LAYOUT / "input-71", LAYOUT / "route-71g",
                        LAYOUT / "physical-71g", read(Z_FILE), read(CHANNEL_FILE))

    @unittest.skipUnless((LAYOUT / "physical-37" / "report.json").exists(), "Layout trial not installed")
    def test_recovered_displaced_channel_uses_real_dsn_anchors(self):
        from free_router.copper import CopperGraph, connectivity_report
        from free_router.dsn import read_dsn
        from free_router.gap_repair import load_diagnostics
        from free_router.io_easyeda import find_inputs

        old = load_workdir(str(LAYOUT / "input-37"))
        result = LAYOUT / "route-37"
        board = load_workdir(str(result))
        report = read(result / "report.json")
        self.assertTrue(report["accepted"])
        self.assertFalse(any(a["accepted"] for a in report["attempts"] if "placement" not in a))
        self.assertEqual(len(report["signal_targets"]), 33)
        self.assertEqual(len(report["inferred_channels"]), 5)
        self.assertEqual({r for r in old.comps if board.comps[r] != old.comps[r]}, {"CTX9", "CTX10"})
        dsn = read_dsn((result / "route.dsn").read_text(encoding="utf-8-sig"))
        dx, dy = board.source["dsn_to_board_offset"]
        for ref in ("CTX9","CTX10"):
            self.assertAlmostEqual(board.comps[ref].y - old.comps[ref].y, 8)
            self.assertEqual(board.comps[ref].x, old.comps[ref].x)
            for row in dsn["pins"]:
                if row["ref"] == ref:
                    pad = board.pad(ref+"."+row["pin"])
                    self.assertEqual(row["net"], pad.net)
                    self.assertAlmostEqual(row["x"] + dx, pad.x, delta=.1)
                    self.assertAlmostEqual(row["y"] + dy, pad.y, delta=.1)
        self.assertFalse(any(connectivity_report(board, CopperGraph(board)).values()))
        self.assertTrue(all(c["accepted"] for c in channels(board, read(CHANNEL_FILE), read(Z_FILE))))
        load_diagnostics(LAYOUT / "physical-37", find_inputs(str(result)))

    @unittest.skipUnless((LAYOUT / "physical-69" / "report.json").exists(), "Dense fixture not installed")
    def test_coupled_launch_and_split_tuning_on_69_omitted_nets(self):
        from free_router.copper import CopperGraph, connectivity_report
        from free_router.gap_repair import load_diagnostics
        from free_router.io_easyeda import find_inputs

        result = LAYOUT / "route-69"
        report = read(result / "report.json")
        self.assertTrue(report["accepted"])
        self.assertEqual(len(report["signal_targets"]), 33)
        self.assertEqual(len(report["targets"]), 18)
        routed = {p["name"]:p for p in report["pairs"]}
        self.assertEqual(routed["DP6"]["strategy"], "diagonal")
        self.assertEqual(len(set(routed["DP6"]["tune"]["layers"])), 2)
        self.assertEqual(routed["DP17"]["strategy"], "crossing")
        self.assertEqual(routed["DP12"]["strategy"], "reverse_vias")
        self.assertTrue(any(a.get("deferred") for a in report["attempts"]))
        board = load_workdir(str(result))
        self.assertFalse(any(connectivity_report(board, CopperGraph(board)).values()))
        for dp in board.diff_pairs:
            if dp["name"] in routed:
                q = quality(board, dp, read(Z_FILE))
                self.assertTrue(q["path"]["symmetric"])
                self.assertLessEqual(q["path"]["skew_mm"], q["max_skew_mm"])
                self.assertEqual(q["uncoupled_mid_mm"], 0)
        self.assertEqual(run_si(board)["metrics"]["si_return_missing"], 0)
        load_diagnostics(LAYOUT / "physical-69", find_inputs(str(result)))

    @unittest.skipUnless((CASE / "fanout-checked" / "report.json").exists(), "Fanout replay not installed")
    def test_combined_fanout_passive_and_return_readback(self):
        job = CASE / "fanout-checked"
        report, patch = read(job / "report.json"), read(job / "patch.json")
        base = (CASE / "branchverified.source").read_text(encoding="utf8")
        actual = (CASE / "groundverified.source").read_text(encoding="utf8")
        self.assertEqual(verify(base, patch, actual), report["readback"])
        self.assertEqual(report["readback"]["after"], read(CASE / "groundverified-receipt.json")["sha"])
        self.assertEqual([report[k]["after"] for k in ("fanouts", "passives", "grounds")], [40, 39, 32])
        self.assertTrue(any(a.get("neighbour") == "LED3" for a in report["fanouts"]["actions"]))
        self.assertEqual([m["ref"] for m in patch["moves"]], ["RUP4"])
        before, after = (load_workdir(str(CASE / (tag + "-audit")))
                         for tag in ("branchverified", "groundverified"))
        si, current = run_si(before), run_si(after)
        self.assertEqual(si["diff_pairs"], current["diff_pairs"])
        self.assertEqual(si["return_paths"], current["return_paths"])
        self.assertEqual(len(current["return_paths"]), 25)
        self.assertEqual((len(after.vias), len(after.segs)), (197, 1466))
        self.assertEqual(audit(after)["smd_drill_overlap"], 32)
        self.assertFalse(audit(after)["single_layer_nonplane"])
        paths = [p for n in patch["nets"] if n not in ("VCC_3V3", "GND")
                 for p in path_changes(before, after, n, read(Z_FILE), report["max_growth"])]
        self.assertEqual(len(paths), 33)
        self.assertEqual({tuple(x["terminals"]) for x in paths},
                         {tuple(x["terminals"]) for x in report["escape_paths"]})
        targets = [a["after"] for a in report["grounds"]["actions"] if a["accepted"]]
        self.assertEqual(len(targets), 7)
        proof = plane_contacts(actual, "GND", after.planes["GND"], targets)
        self.assertEqual(set(proof), {"Inner1", "Inner4"})
        for plane in proof.values():
            self.assertEqual((plane["full_annuli"], plane["other_net_antipads"]), (85, 112))
        self.assertTrue(read(CASE / "groundverified-audit" / "drc.json")["pass"])
        self.assertTrue(all(read(CASE / "groundverified-audit" / "layered.json")["checks"].values()))
        diag = read(CASE / "freeze-groundverified" / "report.json")
        for mode in ("diagnostics", "body_diagnostics"):
            for kind in ("raw", "registered"):
                self.assertFalse({"clearance", "holeClearance"} & diag[mode][kind]["violations"].keys())

    @unittest.skipUnless((CASE / "branch-replay" / "report.json").exists(), "Extended snapshot not installed")
    def test_refinements_match_editor_copper_and_keep_strict_clearance(self):
        report = read(CASE / "branch-replay" / "report.json")
        proof = verify((CASE / "verified.source").read_text(encoding="utf-8"),
                       read(CASE / "branch-replay" / "patch.json"),
                       (CASE / "branchverified.source").read_text(encoding="utf-8"))
        self.assertEqual(proof, report["readback"])
        self.assertEqual(proof["after"], read(CASE / "branchverified-receipt.json")["sha"])
        self.assertEqual(sum(1 for row in report["gap_repairs"] if row["accepted"]), 12)
        self.assertEqual(len(report["feeds"]), 1)
        self.assertEqual(len(report["pruned"]), 1)
        self.assertTrue(read(CASE / "branchverified-audit" / "drc.json")["pass"])
        self.assertTrue(all(read(CASE / "branchverified-audit" / "layered.json")["checks"].values()))
        raw = read(CASE / "freeze-branchverified" / "report.json")["diagnostics"]["raw"]
        self.assertFalse({"clearance", "holeClearance"}.intersection(raw["violations"]))
        board = load_workdir(str(CASE / "branchverified-audit"))
        self.assertFalse(audit(board)["single_layer_nonplane"])

    @unittest.skipUnless((CASE / "branchverified.source").exists(), "Extended snapshot not installed")
    def test_branched_pair_endpoint_and_editor_gates(self):
        start = load_workdir(str(CASE / "feedverified-audit"))
        done = load_workdir(str(CASE / "branchverified-audit"))
        rules = read(CASE / "feedverified-audit" / "work" / "drc_rules.json")
        for b in (start, done):
            b.source.update(editor_gaps=editor_gaps(rules), editor_skew_mm=editor_skew_limit(rules))
        dp, = (p for p in start.diff_pairs if p["name"] == "DP20")
        z = read(Z_FILE)
        old, saved = [branch_quality(b, dp, z) for b in (start, done)]
        self.assertFalse(branch_reasons(old, saved, growth=0))
        self.assertLess(saved["worst_mm"], .95)
        self.assertLess(saved["planar_total_skew_mm"], .254)
        self.assertEqual(saved["unpaired_vias"], 1)
        candidate, result = compact_branches(start, dp, z, read(CHANNEL_FILE))
        self.assertTrue(result["accepted"])
        self.assertLess(result["trunk_bound"]["remaining_mm"], .0015)
        self.assertAlmostEqual(result["trunk_bound"]["lower_bound_mm"], .94517, places=5)
        self.assertAlmostEqual(branch_quality(candidate, dp, z)["worst_mm"], saved["worst_mm"], places=5)
        self.assertEqual(old, branch_quality(start, dp, z))

    @unittest.skipUnless((CASE / "phased.source").exists(), "Phase snapshot not installed")
    def test_coupled_transition_search_and_loop_removal(self):
        start = load_workdir(str(CASE / "verified-audit"))
        start.source["editor_gaps"] = editor_gaps(read(CASE / "verified-audit" / "work" / "drc_rules.json"))
        z = read(Z_FILE)
        b, si, pruned = prune(start, z, run_si(start))
        self.assertEqual(pruned[0]["paths"][0]["delta_mm"], 0)
        dp, = (p for p in b.diff_pairs if p["name"] == "DP8")
        old = quality(b, dp, z)
        candidate, info = rebalance(b, dp, z, read(CHANNEL_FILE), before=old, si=si)
        self.assertTrue(info["accepted"])
        self.assertEqual(quality(candidate, dp, z)["layer_mismatch_mm"], .85)
        self.assertLess(info["after"]["path"]["skew_mm"], old["path"]["skew_mm"])
        self.assertEqual(len(info["moves"]), 3)

    def test_cold_and_cached_trials_match_saved_snapshot(self):
        a, b = [read(CASE / name / "report.json") for name in ("verified-replay", "fresh-verified")]
        self.assertEqual(a["tracks_sha256"], b["tracks_sha256"])
        self.assertEqual(b["tracks_sha256"], hashlib.sha256(
            (CASE / "fresh-verified" / "tracks.json").read_bytes()).hexdigest())
        checked = verify((OLD / "final.source").read_text(encoding="utf-8"),
                         read(CASE / "fresh-verified" / "patch.json"),
                         (CASE / "verified.source").read_text(encoding="utf-8"))
        self.assertEqual(checked, b["readback"])
        self.assertEqual(checked["after"], read(CASE / "verified-receipt.json")["sha"])
        self.assertEqual(len(b["selected"]), 6)
        self.assertEqual({m["ref"] for m in b["moves"]}, {"CV14", "CX1"})
        self.assertEqual(b["after"]["issues"], 2)
        self.assertTrue(read(CASE / "verified-audit" / "drc.json")["pass"])
        self.assertTrue(all(read(CASE / "verified-audit" / "layered.json")["checks"].values()))

    def test_fanout_with_actual_editor_matrix(self):
        directory = CASE / "routed-audit"
        board = load_workdir(str(directory))
        board.source["editor_gaps"] = editor_gaps(read(directory / "work" / "drc_rules.json"))
        pair, = (d for d in board.diff_pairs if d["name"] == "DP6")
        z, series = read(Z_FILE), read(CHANNEL_FILE)
        old = measure(board, pair, z)
        updated, info = solve_corner(board, pair, z, series, budget=500)
        self.assertTrue(info["accepted"], info)
        self.assertEqual(info["after"]["uncoupled_mid_mm"], 0)
        self.assertEqual(len(info["neighbour_paths"]), 6)
        self.assertTrue(all(row["same_transitions"] for row in info["neighbour_paths"]))
        self.assertTrue(all(row["accepted"] for row in channels(updated, series, z)))
        self.assertEqual(measure(board, pair, z), old)
        self.assertEqual({r["net"] for r in info["moves"]}, {"USBOC1", "USBPE1"})
        self.assertLessEqual(info["states"], 500)

    @unittest.skipUnless((CASE / "joint-escape-verified" / "report.json").exists(), "Joint replay not installed")
    def test_joint_escape_reproduces_editor_and_rechecks_geometry(self):
        from free_router.escape_readback import _parts
        from free_router.joint_escape import joint_escape

        job = CASE / "joint-escape-verified"
        report, patch = read(job / "report.json"), read(job / "patch.json")
        base = (CASE / "branchverified.source").read_text(encoding="utf8")
        actual = (CASE / "junctionverified.source").read_text(encoding="utf8")
        self.assertEqual(verify(base, patch, actual), report["readback"])
        self.assertEqual(report["readback"]["after"], read(CASE / "junctionverified-receipt.json")["sha"])
        self.assertEqual({m["ref"] for m in patch["moves"]}, {"QPE3", "RVD", "RUP4"})
        for kind in ("lines", "vias"):
            self.assertEqual(report["readback"][kind]["max_error_mil"], 0)
        observed = report["observed"]
        self.assertEqual(set(observed["pairs"]), {"DP12", "DP15"})
        self.assertEqual(len(observed["paths"]), 37)
        self.assertEqual(len(observed["trace_references"]), 14)
        self.assertGreater(min(t["margin_mil"] for t in observed["trace_references"]), 1.2)
        self.assertFalse({"clearance", "holeClearance"} & observed["freeze"]["violations"].keys())
        self.assertFalse(any(observed["connectivity"].values()))
        self.assertEqual(len(observed["channels"]), 5)
        self.assertTrue(all(row["accepted"] for row in observed["channels"]))
        current = CASE / "junctionverified-audit"
        saved = load_workdir(str(current))
        self.assertEqual((len(saved.segs), len(saved.vias)), (1469, 196))
        contacts = audit(saved)
        self.assertEqual(contacts["smd_drill_overlap"], 29)
        self.assertEqual({row["net"] for row in contacts["contacts"]
                          if any(p["drill_touches"] and not p["through"] for p in row["pads"])},
                         {"GND", "VCC_3V3", "VBUS_5V"})
        self.assertTrue(read(current / "drc.json")["pass"])
        self.assertTrue(all(read(current / "layered.json")["checks"].values()))
        start = CASE / "groundverified-audit"
        board = load_workdir(str(start))
        board.source["editor_gaps"] = editor_gaps(read(start / "work" / "drc_rules.json"))
        si = run_si(board)
        updated, after, result = joint_escape(board, read(Z_FILE), si, gap=9.35, original=board)
        self.assertEqual((result["before"], result["after"]), (32, 29))
        self.assertEqual({a["ref"]: a["paired"]["pair"] for a in result["actions"] if a["accepted"]},
                         {"QPE3": "DP12", "RVD": "DP15"})
        self.assertEqual(len(updated.vias), len(saved.vias))
        for status in (after, run_si(saved)):
            self.assertEqual(si["diff_pairs"], status["diff_pairs"])
            self.assertCountEqual(si["return_paths"], status["return_paths"])
        self.assertEqual(len(_parts(updated, saved, [a["move"] for a in result["actions"] if a["accepted"]])), 2)
        self.assertEqual(audit(board)["smd_drill_overlap"], 32)


    @unittest.skipUnless((RUNS / "vl822-open-20261212/physical-final/report.json").exists(),
                         "Open pair benchmark not installed")
    def test_open_pair_transaction_recovers_missing_tracks_and_releases_blocker(self):
        from free_router.bundle_job import tracks
        from free_router.copper import CopperGraph, connectivity_report
        from free_router.gap_repair import load_diagnostics
        from free_router.io_easyeda import find_inputs
        from free_router.route_pairs import route_pairs
        root = RUNS / "vl822-open-20261212"
        source = root / "input-12"
        snapshot = root / "route-final"
        before = load_workdir(str(source))
        before.source["editor_gaps"] = editor_gaps(read(source / "drc_rules.json"))
        withheld = read(source / "withheld.json")
        self.assertEqual(len(withheld["nets"]), 24)
        self.assertFalse(set(withheld["nets"]) & {c.net for c in before.segs + before.vias})
        self.assertEqual(len(connectivity_report(before, CopperGraph(before))["unrouted"]), 24)
        base = tracks(before)
        final, log = route_pairs(before, read(Z_FILE), read(CHANNEL_FILE))
        self.assertTrue(log["accepted"], log["searches"])
        self.assertEqual(tracks(before), base)
        self.assertEqual([r["released"] for r in log["attempts"]], [[], ["DP14"]])
        self.assertGreater(log["attempts"][1]["conflicts"], 0)
        self.assertEqual(log["dsn_anchors"], 52)
        self.assertEqual(len(log["pairs"]), 13)
        self.assertFalse(any(connectivity_report(final, CopperGraph(final)).values()))
        self.assertTrue(all(row["accepted"] for row in log["channels"]))
        self.assertEqual(log["metrics"]["si_return_missing"], 0)
        self.assertTrue(all(row["after"]["uncoupled_mid_mm"] == 0 for row in log["pairs"]))
        self.assertLess(max(row["after"]["path"]["skew_mm"] for row in log["pairs"]), .024)
        self.assertEqual(tracks(final), read(snapshot / "tracks.json"))
        self.assertEqual(tracks(final), tracks(load_workdir(str(snapshot))))
        for key, digest in read(snapshot / "report.json")["outputs"].items():
            self.assertEqual(hashlib.sha256((snapshot / key).read_bytes()).hexdigest(), digest)
        load_diagnostics(root / "physical-final", find_inputs(str(snapshot)))
        diagnostics = read(root / "physical-final" / "report.json")
        for entry in ("diagnostics", "body_diagnostics"):
            for kind in ("raw", "registered"):
                self.assertFalse(set(diagnostics[entry][kind]["violations"]) & {"clearance", "holeClearance"})

    @unittest.skipUnless((RUNS / "vl822-open-20261212/physical-ssrx0/report.json").exists(),
                         "Open SSRX0 benchmark not installed")
    def test_crossing_guard_on_real_neighbor_copper(self):
        from free_router.route_pairs import route_pairs
        from free_router.model import is_gnd
        from free_router.spacing import separation, trace
        from free_router.via_relief import hole
        root = RUNS / "vl822-open-20261212"
        original = load_workdir(str(root / "input-ssrx0"))
        original.source["editor_gaps"] = editor_gaps(read(root / "input-ssrx0" / "drc_rules.json"))
        out, r = route_pairs(original, read(Z_FILE), read(CHANNEL_FILE), reference_gap=9.35)
        self.assertTrue(r["accepted"], r["searches"])
        row, = r["pairs"]
        self.assertEqual({m["net"] for m in row["moves"]}, {"GND", "HSD0+", "HSD0-"})
        self.assertEqual(len(row["neighbour_paths"]), 6)
        self.assertLess(max(abs(p["delta_mm"]) for p in row["neighbour_paths"]), .00001)
        legs = set(row["nets"])
        for seg in out.segs:
            if seg.net not in legs:
                continue
            for via in out.vias:
                if via.net not in legs and not is_gnd(via.net):
                    self.assertGreaterEqual(separation(trace(seg), hole(via)), 9.35-1e-7)


    @unittest.skipUnless((RUNS / "vl822-open-20261212/physical-wide/report.json").exists(),
                         "Wide clearance experiment not installed")
    def test_wide_clearance_result_against_serialized_copper_and_freeze(self):
        from free_router.copper import CopperGraph, connectivity_report
        from free_router.gap_repair import load_diagnostics
        from free_router.io_easyeda import find_inputs
        from free_router.model import is_gnd
        from free_router.pair_path import endpoint_changes
        from free_router.spacing import separation, trace
        from free_router.via_relief import hole

        root = RUNS / "vl822-open-20261212"
        snapshot = root / "route-wide"
        report = read(snapshot / "report.json")
        self.assertTrue(report["accepted"])
        self.assertEqual(report["options"]["reference_gap"], 9.35)
        self.assertEqual(len(report["targets"]), 13)
        self.assertEqual([a["released"] for a in report["attempts"]], [[], ["DP14"]])
        self.assertEqual(len(report["before"]["unrouted"]), 24)
        self.assertTrue(all(sum(s["checks"].values()) <= report["options"]["budget"]
                            for a in report["attempts"] for s in a["searches"]))
        self.assertTrue(any(len(s.get("grids", [])) > 1 for s in report["searches"]))
        for file, digest in report["outputs"].items():
            self.assertEqual(hashlib.sha256((snapshot / file).read_bytes()).hexdigest(), digest)
        b = load_workdir(str(snapshot))
        old = load_workdir(str(root / "input-12"))
        z = read(Z_FILE)
        self.assertFalse(any(connectivity_report(b, CopperGraph(b)).values()))
        self.assertEqual(audit(b)["smd_drill_overlap"], 29)
        self.assertTrue(all(c["accepted"] for c in channels(b, read(CHANNEL_FILE), z)))
        self.assertEqual(run_si(b)["metrics"]["si_return_missing"], 0)
        changes = endpoint_changes(old, b, {"HSD0+", "HSD0-"}, z)
        self.assertEqual(len(changes), 6)
        self.assertTrue(all(row["same_transitions"] and abs(row["delta_mm"]) < .00001 for row in changes))
        group = {d[key]: d["name"] for d in b.diff_pairs for key in ("p", "n")}
        targets = set(report["targets"])
        rows = [quality(b, d, z) for d in b.diff_pairs if d["name"] in targets]
        self.assertEqual(len(rows), 13)
        for r in rows:
            self.assertTrue(r["path"]["symmetric"])
            self.assertLessEqual(r["path"]["skew_mm"], r["max_skew_mm"])
            self.assertEqual(r["uncoupled_mid_mm"], 0)
        gap = min(separation(trace(s), hole(v)) for s in b.segs if s.net in group for v in b.vias
                  if not is_gnd(v.net) and group.get(v.net) != group[s.net]
                  and (group[s.net] in targets or group.get(v.net) in targets))
        self.assertGreaterEqual(gap, 9.35)
        load_diagnostics(root / "physical-wide", find_inputs(str(snapshot)))
        for mode in ("raw", "registered", "bodies"):
            drc = read(root / "physical-wide" / mode / "physical.json")
            self.assertFalse({v["type"] for v in drc["violations"]} & {"clearance", "holeClearance"})


    @unittest.skipUnless((RUNS / "vl822-mixed-20261212/physical-final/report.json").exists(),
                         "Mixed six-layer benchmark not installed")
    def test_mixed_open_board_independent_readback(self):
        from free_router.control_maze import eligible
        from free_router.copper import CopperGraph, connectivity_report
        from free_router.gap_repair import load_diagnostics
        from free_router.io_easyeda import find_inputs
        from free_router.pair_path import endpoint_changes
        from free_router.spacing import SpacingIndex, trace
        from free_router.via_relief import hole
        root = RUNS / "vl822-mixed-20261212"
        snapshot = root / "route-final"
        source = load_workdir(str(root / "input-57"))
        board = load_workdir(str(snapshot))
        report = read(snapshot / "report.json")
        signals = eligible(source, ())
        withheld = read(root / "input-57/withheld.json")
        missing = connectivity_report(source, CopperGraph(source))["unrouted"]
        self.assertEqual({i["net"] for i in missing}, set(withheld["nets"]))
        self.assertEqual((len(withheld["nets"]), len(missing)), (57, 66))
        self.assertFalse(set(withheld["nets"]) & {c.net for c in source.segs + source.vias})
        self.assertEqual(len(signals), 33)
        self.assertEqual(set(report["signal_targets"]), signals)
        self.assertEqual(set(r["net"] for r in report["signals"]), signals)
        self.assertFalse(any(connectivity_report(board, CopperGraph(board)).values()))
        cluster = max(report["escapes"], key=lambda g: len(g["sites"]))
        self.assertEqual(len(cluster["sites"]), 4)
        self.assertGreater(cluster["nodes"], 4)
        for net, point in cluster["sites"].items():
            self.assertTrue(any(v.net == net and [v.x, v.y] == point for v in board.vias))
        self.assertEqual(board.comps, source.comps)
        self.assertEqual(len(board.source["keepouts"]), 12)
        board.source.update(pair_reference_gap=9.35, editor_gaps=editor_gaps(read(snapshot / "drc_rules.json")))
        index = SpacingIndex(board)
        for shape in [trace(s) for s in board.segs] + [hole(v) for v in board.vias]:
            if shape.net in signals:
                self.assertIsNone(index.blocker(shape, 6.05))
        self.assertFalse(any(r["pads"] for r in audit(board)["contacts"] if r["net"] in signals))
        old = load_workdir(str(CASE / "junctionverified-audit"))
        z = read(Z_FILE)
        self.assertEqual(len(endpoint_changes(old, board, signals, z)), 51)
        self.assertEqual(len(report["pairs"]), 13)
        for pair in board.diff_pairs:
            if pair["name"] in report["targets"]:
                q = quality(board, pair, z)
                self.assertTrue(q["path"]["symmetric"])
                self.assertLess(q["path"]["skew_mm"], .024)
                self.assertEqual(q["uncoupled_mid_mm"], 0)
        self.assertTrue(all(c["accepted"] for c in channels(board, read(CHANNEL_FILE), z)))
        self.assertEqual(run_si(board)["metrics"]["si_return_missing"], 0)
        for file, digest in report["outputs"].items():
            self.assertEqual(hashlib.sha256((snapshot / file).read_bytes()).hexdigest(), digest)
            self.assertEqual(hashlib.sha256((root / "route-repeat" / file).read_bytes()).hexdigest(), digest)
        load_diagnostics(root / "physical-final", find_inputs(str(snapshot)))
        for mode in ("raw", "registered", "bodies"):
            drc = read(root / "physical-final" / mode / "physical.json")
            self.assertFalse({v["type"] for v in drc["violations"]} & {"clearance", "holeClearance"})
