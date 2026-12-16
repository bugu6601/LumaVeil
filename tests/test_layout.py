import math
import random
import unittest

from linguaglass.layout import overlaps, place_labels
from linguaglass.types import Box, TranslatedLine


class LayoutTests(unittest.TestCase):
    def make_line(self, x=20, y=20, w=100, h=24, text="translation"):
        return TranslatedLine("source", text, Box(x, y, w, h))

    def test_replace_default_stays_at_source(self):
        lines = [self.make_line(120, 30), self.make_line(120, 56, w=65)]
        result = place_labels(lines, 640, 480, lambda line: self.fail("no candidate search"))
        self.assertEqual(result, [(line, line.box) for line in lines])

    def test_right_is_preferred_and_centered(self):
        line = self.make_line()
        result = place_labels([line], 640, 480, lambda line: (80, 16), gap=5, mode="beside")
        self.assertEqual(result, [(line, Box(125, 24, 80, 16))])

    def test_right_edge_uses_other_side_on_same_row(self):
        line = self.make_line(500, 20)
        result = place_labels([line], 640, 480, lambda line: (100, 24), mode="beside")
        self.assertEqual(result, [(line, Box(395, 20, 100, 24))])

    def test_all_originals_reserved_even_untranslated(self):
        lines = [self.make_line(), self.make_line(128, 20, text="")]
        result = place_labels(lines, 640, 480, lambda line: (80, 24), mode="beside")
        self.assertEqual(result, [(lines[0], lines[0].box)])

    def test_region_edges_forbid_detours(self):
        line = self.make_line(220, 240)
        result = place_labels([line], 640, 480, lambda line: (80, 24),
                              mode="beside", region=Box(210, 90, 140, 280))
        self.assertEqual(result, [(line, line.box)])

    def test_no_space_and_oversize_fall_back_in_place(self):
        for line in [self.make_line(0, 0, 640, 480), self.make_line()]:
            self.assertEqual(place_labels([line], 640, 480, lambda line: (800, 24),
                                          mode="beside"), [(line, line.box)])

    def test_invalid_inputs(self):
        self.assertEqual(place_labels([self.make_line()], -1, 480, lambda line: (80, 24)), [])
        self.assertEqual(place_labels([self.make_line(w=math.nan)], 640, 480, lambda line: (10, 24)), [])
        self.assertEqual(place_labels([self.make_line(w=-1)], 640, 480, lambda line: (80, 24)), [])

    def test_slightly_overlapping_ocr_margins_are_split(self):
        lines = [self.make_line(20, 40), self.make_line(20, 18), self.make_line(118, 18)]
        result = place_labels(lines, 640, 480, lambda line: (80, 24))
        self.assertEqual(len(result), 3)
        for i, (line, rect) in enumerate(result):
            self.assertTrue(overlaps(rect, line.box))
            self.assertTrue(all(not overlaps(rect, prior) for _, prior in result[:i]))

    def test_duplicate_detection_does_not_duplicate_text(self):
        line = self.make_line(280, 40)
        result = place_labels([line, line], 640, 480, lambda line: (80, 24))
        self.assertEqual(result, [(line, line.box)])
        beside = place_labels([line, line], 640, 480, lambda line: (80, 24), mode="beside")
        self.assertEqual(len(beside), 1)

    def test_randomized_bounds_and_collision_invariants(self):
        rng = random.Random(51)
        for _ in range(20):
            lines = [self.make_line(rng.randint(-10, 620), rng.randint(-10, 460),
                                    rng.randint(30, 160), rng.randint(18, 40)) for _ in range(12)]
            for mode in ("replace", "beside"):
                result = place_labels(lines, 640, 480, lambda line: (88, 26), mode=mode)
                for index, (line, label) in enumerate(result):
                    self.assertGreaterEqual(label.x, 0)
                    self.assertGreaterEqual(label.y, 0)
                    self.assertLessEqual(label.right, 640)
                    self.assertLessEqual(label.bottom, 480)
                    if overlaps(label, line.box):
                        self.assertGreaterEqual(label.x, line.box.x)
                        self.assertGreaterEqual(label.y, line.box.y)
                        self.assertLessEqual(label.right, line.box.right)
                        self.assertLessEqual(label.bottom, line.box.bottom)
                    else:
                        self.assertEqual(mode, "beside")
                        self.assertEqual(label.y + label.h/2, line.box.y + line.box.h/2)
                        self.assertTrue(all(not overlaps(label, item.box) for item in lines))
                    self.assertTrue(all(not overlaps(label, prior) for _, prior in result[:index]))


if __name__ == "__main__":
    unittest.main()
