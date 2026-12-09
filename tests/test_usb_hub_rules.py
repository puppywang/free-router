"""Regression cases from the VL822 SuperSpeed hub, without private board data."""
import unittest

from free_router import autorules as ar
from free_router.semantic import pair_speed
from test_rules import board, comp, two


class UsbHubRules(unittest.TestCase):
    def test_superspeed_named_and_ac_coupled_segments_use_90_ohms(self):
        b = board([
            two("C1", 0, 0, "$1N11", "SSTX2+", "100nF", "C0603"),
            two("C2", 0, 100, "$1N12", "SSTX2-", "100nF", "C0603"),
        ])
        self.assertEqual(ar.pair_type("SSRX0+", "SSRX0-")[:3], ("usb3", 90.0, True))
        self.assertEqual(ar.pair_type("$1N11", "$1N12", b)[:3], ("usb3", 90.0, True))
        self.assertEqual(ar.pair_type("$1N11", "$1N12")[:3], ("generic", 100.0, True))

    def test_mismatched_or_ambiguous_series_topology_stays_unknown(self):
        b = board([
            two("C1", 0, 0, "$1N11", "SSTX2+", "100nF", "C0603"),
            two("C2", 0, 100, "$1N12", "LVDS_N", "100nF", "C0603"),
        ])
        self.assertEqual(ar.pair_type("$1N11", "$1N12", b)[0], "generic")
        b.comps["C2"].pads[1].net = "SSTX2-"
        extra = two("C3", 0, 200, "$1N11", "LVDS_P", "100nF", "C0603")
        b.comps[extra.ref] = extra
        self.assertEqual(ar.pair_type("$1N11", "$1N12", b)[0], "generic")

    def test_hsd_on_vl822_is_high_speed_but_existing_fs_mcus_remain_fs(self):
        u = comp("U1", 0, 0, [(1, "HSD0+", 0, 0), (2, "HSD0-", 30, 0)], "VL822-QFN76")
        b = board([u])
        self.assertEqual(ar.pair_type("HSD0+", "HSD0-")[0:2], ("usb", 90.0))
        self.assertEqual(pair_speed(b, {"p": "HSD0+", "n": "HSD0-"}), "hs")
        u.value = "STM32F407"
        u.pads[0].net, u.pads[1].net = "USB_DP", "USB_DM"
        self.assertEqual(pair_speed(b, {"p": "USB_DP", "n": "USB_DM"}), "fs")

    def test_usb2_relaxation_does_not_relax_superspeed(self):
        spec = {"diff_pairs": [{"p": "SSTX0+", "n": "SSTX0-"}],
                "rules_gen": {"uncontrolled": ["usb"]}}
        u = comp("U1", 0, 0, [(1, "SSTX0+", 0, 0), (2, "SSTX0-", 30, 0)], "VL822-QFN76")
        b = board([u], layers=("Top", "Inner1", "Inner2", "Bottom"),
                  planes={"GND": ["Inner1", "Inner2"]}, spec=spec)
        result = next(x for x in ar.generate(b, spec)["pairs"] if x["p"] == "SSTX0+")
        self.assertEqual(result["type"], "usb3")
        self.assertTrue(result["controlled"])
        self.assertEqual(result["speed"], "hs")
        self.assertEqual(result["impedance_ohm"], 90.0)
