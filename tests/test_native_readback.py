"""Rounding at editor precision must not reverse the logical identity of a segment."""

import unittest

from free_router.native_patch import _match


class NativeReadback(unittest.TestCase):
    expected = ("P", 1, 493.808333, 1264.889211, 493.80833301, 1252.9492073, 5.45)
    rounded = ("P", 1, 493.8083, 1264.8892, 493.8083, 1252.9492, 5.45)

    def test_near_vertical_rounding_reverses_sort_order(self):
        row = self.rounded
        for candidate in (row, (*row[:2], *row[4:6], *row[2:4], row[6])):
            self.assertAlmostEqual(_match([self.expected], [candidate]), 0.00003301)

    def test_other_net_width_layer_or_coordinate_error(self):
        for i, changed in ((0, "N"), (1, 2), (4, 493.8084), (5, 1252.9493), (6, 5.46)):
            candidate = list(self.rounded)
            candidate[i] = changed
            with self.subTest(index=i), self.assertRaises(ValueError):
                _match([self.expected], [tuple(candidate)])

    def test_one_to_one_and_ambiguous_candidates(self):
        alternate = (*self.rounded[:3], 1264.88923, *self.rounded[4:])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            _match([self.expected, self.expected], [self.rounded, alternate])
        with self.assertRaisesRegex(ValueError, "Missing"):
            _match([self.expected, self.expected], [self.rounded])

    def test_via_is_not_reversible(self):
        with self.assertRaisesRegex(ValueError, "Missing"):
            _match([("GND", 120, 300, 18, 8)], [("GND", 300, 120, 18, 8)])
