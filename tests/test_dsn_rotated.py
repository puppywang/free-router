"""DSN rotated pins must retain identity, position, net and conservative bounds."""
import json
import math
from pathlib import Path
import tempfile
import unittest

from free_router.dsn import read_dsn
from free_router.io_easyeda import load_board


def fixture(pin, placement="0 0 front 0", unit="mil"):
    return f"""(PCB t (unit {unit})
      (structure (layer TopLayer (type signal))
        (boundary (rect pcb 0 0 1000 1000)))
      (placement (component image (place U1 {placement})))
      (library (image image {pin})
        (padstack rect (shape (rect TopLayer -15.55 -10.65 15.55 10.65))))
      (network (net N (pins U1-p1))))"""


class RotatedPins(unittest.TestCase):
    def test_rotation_before_or_after_pin_coordinates(self):
        variants = [
            "(pin rect (rotate 315) p1 10 20)",
            "(pin rect p1 10 20 (rotate 315))",
        ]
        for declaration in variants:
            with self.subTest(declaration=declaration):
                pin = read_dsn(fixture(declaration))["pins"][0]
                self.assertEqual(
                    {k: pin[k] for k in ("ref", "pin", "padstack", "x", "y", "rot", "net")},
                    {"ref": "U1", "pin": "p1", "padstack": "rect",
                     "x": 10.0, "y": 20.0, "rot": 315.0, "net": "N"},
                )

    def test_pin_rotation_keeps_scaled_component_transform(self):
        pin = read_dsn(fixture("(pin rect p1 1 2 (rotate 45))",
                               "10 20 front 90", "mm"))["pins"][0]
        self.assertAlmostEqual(pin["x"], 8 / 0.0254)
        self.assertAlmostEqual(pin["y"], 21 / 0.0254)
        self.assertEqual(pin["rot"], 135.0)
        self.assertEqual(pin["net"], "N")

    def test_missing_coordinate_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid DSN pin fields"):
            read_dsn(fixture("(pin rect p1 10 (rotate 315))"))

    def test_loaded_rotated_rectangle_is_enclosed(self):
        raw = {"comps": [{"des": "U1", "fp": "C0402", "x": 10, "y": 20,
                          "rot": 0, "layer": 1,
                          "bbox": {"minX": -20, "minY": -10, "maxX": 40, "maxY": 50},
                          "pins": [{"n": "p1", "net": "N", "x": 10, "y": 20}]}]}
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / "board.json").write_text(json.dumps(raw), encoding="utf-8")
            (base / "floorplan.json").write_text(
                json.dumps({"dsn_offset_x": 0, "dsn_offset_y": 0}), encoding="utf-8")
            for rotation in (0, 90, 315):
                (base / "route.dsn").write_text(
                    fixture(f"(pin rect p1 10 20 (rotate {rotation}))"), encoding="utf-8")
                board = load_board(str(base / "board.json"), None,
                                   str(base / "floorplan.json"), str(base / "route.dsn"))
                pad = board.comps["U1"].pads[0]
                expected = ((31.1, 21.3) if rotation == 0 else
                            (21.3, 31.1) if rotation == 90 else
                            ((31.1 + 21.3) / math.sqrt(2),) * 2)
                self.assertAlmostEqual(pad.w, expected[0])
                self.assertAlmostEqual(pad.h, expected[1])
                self.assertEqual((pad.x, pad.y, pad.net), (10.0, 20.0, "N"))


if __name__ == "__main__":
    unittest.main()
