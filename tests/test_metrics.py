import math
import unittest

from helpers import FIXTURES

from plainvoice.metrics import compute_text, percentile, render


class FixedText(unittest.TestCase):
    """Values computed by hand from tests/fixtures/metrics_fixed.md.

    Sentence lengths are 5, 7, 3, 11, 7, 11 (the spaced hyphen is not a word,
    '(mostly)' is one). Sorted that is 3, 5, 7, 7, 11, 11 with 44 words.
    """

    @classmethod
    def setUpClass(cls):
        cls.m = compute_text((FIXTURES / "metrics_fixed.md").read_text(encoding="utf-8"))

    def eq(self, key, value):
        self.assertAlmostEqual(self.m[key], value, places=3, msg=key)

    def test_counts(self):
        self.assertEqual(self.m["n_sentences"], 6)
        self.assertEqual(self.m["n_words"], 44)

    def test_length_distribution(self):
        self.eq("len_p10", 3 + (5 - 3) * 0.5)
        self.eq("len_p25", 5 + (7 - 5) * 0.25)
        self.eq("len_p50", 7)
        self.eq("len_p75", 7 + (11 - 7) * 0.75)
        self.eq("len_p90", 11)
        self.eq("len_mean", 44 / 6)
        self.eq("len_stdev", math.sqrt(77) / 3)

    def test_shares_and_runs(self):
        self.eq("short_share", 4 / 6)
        self.eq("long_share", 0)
        self.assertEqual(self.m["max_short_run"], 3)
        self.eq("para_sentences_mean", 3)

    def test_densities(self):
        self.eq("parentheticals_per_100s", 100 / 6)
        self.eq("ellipses_per_1000w", 1000 / 44)
        self.eq("spaced_hyphens_per_1000w", 1000 / 44)
        self.eq("questions_per_100s", 100 / 6)
        self.eq("rather_than_per_1000w", 1000 / 44)
        self.eq("instead_of_per_1000w", 1000 / 44)

    def test_joiners(self):
        self.eq("joiner_and", 2 / 6)
        self.eq("joiner_so", 1 / 6)
        self.eq("joiner_but", 0)
        self.eq("joiner_because", 0)
        self.eq("joiner_which", 0)
        self.eq("joiner_that", 1 / 6)

    def test_person_numbers_relatives_commas(self):
        self.eq("first_person_share", 5 / 6)
        self.assertEqual(self.m["numerals"], 1)
        self.assertEqual(self.m["spelled_numbers"], 1)
        self.eq("numeral_ratio", 0.5)
        self.assertEqual(self.m["overt_that"], 1)
        self.assertEqual(self.m["zero_relatives"], 1)
        self.assertEqual(self.m["comma_before_and"], 1)


class Helpers(unittest.TestCase):
    def test_percentile_edges(self):
        self.assertIsNone(percentile([], 0.5))
        self.assertEqual(percentile([4], 0.9), 4)

    def test_empty_text(self):
        m = compute_text("```\ncode only\n```")
        self.assertEqual(m["n_sentences"], 0)
        self.assertIsNone(m["short_share"])

    def test_low_confidence_label(self):
        out = render({"n_sentences": 3}, {"n_sentences": 12}, 12)
        self.assertIn("low-confidence", out)
        self.assertIn("Low confidence", out)
        self.assertNotIn("low-confidence", render({"n_sentences": 3}, {"n_sentences": 80}, 80))


if __name__ == "__main__":
    unittest.main()
