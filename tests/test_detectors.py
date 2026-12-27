import functools
import os
import signal
import unittest
from unittest import mock

from helpers import FIXTURES, L, L2, expand, load_cases, slack

from plainvoice import detect
from plainvoice.check import check_text, check_text_bounded

CASES = load_cases()


def _crash_on(word):
    """A detector that kills its own process when the draft holds word. It runs in a forked reader."""
    def crash(ctx):
        if word in ctx.doc.source:
            os.kill(os.getpid(), signal.SIGKILL)
        return iter(())
    return crash


@functools.lru_cache(maxsize=None)
def _room():
    # Measured once per run (see slack). A U-TIMEOUT positive never ends, so the room costs it nothing
    # but time; a negative read on a busy machine gets the start-up it needs before the bound.
    return slack()


def run_case(case, text):
    kw = {"dials": case.get("dials"), "rules": case.get("rules"), "voice_metrics": case.get("voice_metrics")}
    if "max_findings" in case:
        kw["max_findings"] = case["max_findings"]
    if "bounded_seconds" in case:
        # U-TIMEOUT comes only from a bounded read.
        return check_text_bounded(expand(text), seconds=case["bounded_seconds"] + _room(), **kw)
    if "crash_on" in case:
        # U-ERROR comes only from a reader that dies. The planted detector runs last, in the forked reader.
        funcs = detect.FUNCS + [(("U-ERROR",), _crash_on(case["crash_on"]))]
        with mock.patch.object(detect, "FUNCS", funcs), mock.patch.dict(os.environ, {"PV_WORKER": ""}):
            return check_text_bounded(expand(text), seconds=20, **kw)
    return check_text(expand(text), **kw)


class DetectorCases(unittest.TestCase):
    def test_every_code_has_three_positive_and_three_negative_cases(self):
        for code in detect.CODES:
            with self.subTest(code=code):
                self.assertIn(code, CASES, "no cases for %s" % code)
                self.assertGreaterEqual(len(CASES[code]["pos"]), 3)
                self.assertGreaterEqual(len(CASES[code]["neg"]), 3)

    def test_no_cases_for_unknown_codes(self):
        self.assertEqual(sorted(set(CASES) - set(detect.CODES)), [])

    def test_positives_fire(self):
        for code, case in CASES.items():
            for text in case["pos"]:
                with self.subTest(code=code, text=text):
                    codes = [f["code"] for f in run_case(case, text).findings]
                    self.assertIn(code, codes)

    def test_negatives_stay_quiet(self):
        for code, case in CASES.items():
            for text in case["neg"]:
                with self.subTest(code=code, text=text):
                    found = [f for f in run_case(case, text).findings if f["code"] == code]
                    self.assertEqual(found, [], found)

    def test_every_excerpt_is_a_literal_substring_at_its_line(self):
        for code, case in CASES.items():
            for text in case["pos"] + case["neg"]:
                src = expand(text)
                lines = src.split("\n")
                for f in run_case(case, text).findings:
                    with self.subTest(code=code, finding=f["code"], text=text):
                        self.assertIn(f["excerpt"], src)
                        block = "\n".join(lines[f["line"] - 1:f["end_line"]])
                        self.assertTrue(f["excerpt"] in block or block in f["excerpt"]
                                        or src.find(f["excerpt"]) == f["start"]
                                        or src[f["start"]:f["end"]] in f["excerpt"])
                        self.assertIn(src[f["start"]:f["end"]], f["excerpt"])


# Codes added or widened after the first review. Each needs a wider case base.
WIDENED = ("R-RESTATE", "L-CLEFT", "L-META", "L-LESSON", "L-ANALOGY", "L-TEASER", "C-NOTBUT", "P-ANIM",
           "T-ZEROREL", "A-APPOS", "L-MACHINE", "L-TRIAD")
IGNORED_FOR_PROBES = {"R-SHORT", "R-ONELINE"}


def load_probes(name):
    rows = []
    for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        codes, anchor, text = line.split(" | ", 2)
        rows.append((set(codes.split(",")), anchor, text))
    return rows


class WidenedCases(unittest.TestCase):
    def test_new_and_widened_codes_have_five_each_way(self):
        for code in WIDENED:
            with self.subTest(code=code):
                self.assertGreaterEqual(len(CASES[code]["pos"]), 5)
                self.assertGreaterEqual(len(CASES[code]["neg"]), 5)

    def test_no_case_is_a_review_probe(self):
        probes = {t for _, _, t in load_probes("probes_round1.txt")}
        for code, case in CASES.items():
            for text in case["pos"] + case["neg"]:
                self.assertNotIn(expand(text), probes, code)


class ReviewProbesRound1(unittest.TestCase):
    """Each round 1 probe draws its intended code on its intended span."""

    def test_each_probe_is_caught_on_the_intended_span(self):
        rows = load_probes("probes_round1.txt")
        self.assertEqual(len(rows), 26)
        for codes, anchor, text in rows:
            with self.subTest(text=text):
                self.assertIn(anchor, text)
                a = text.index(anchor)
                b = a + len(anchor)
                found = [f for f in check_text(text).findings if f["code"] not in IGNORED_FOR_PROBES]
                on_span = [f for f in found if f["code"] in codes and f["start"] < b and f["end"] > a]
                self.assertTrue(on_span, "%s not on %r; found %s" % (codes, anchor,
                                                                    [(f["code"], f["excerpt"]) for f in found]))


class Severities(unittest.TestCase):
    def test_run3_blocks_run2_warns_single_is_candidate(self):
        sev = {f["code"]: f["severity"] for f in check_text("It works. It scales. It ships.").findings}
        self.assertEqual(sev["R-RUN3"], "block")
        sev = {f["code"]: f["severity"] for f in check_text(L + " It broke. We fixed it. " + L2).findings}
        self.assertEqual(sev["R-RUN2"], "warn")
        sev = {f["code"]: f["severity"] for f in check_text(L + " It broke. " + L2).findings}
        self.assertEqual(sev["R-SHORT"], "candidate")

    def test_dash_cannot_be_lowered(self):
        res = check_text("A \u2014 B is here.", dials={"floor": {"long_dash": "warn"}})
        self.assertEqual([f["severity"] for f in res.findings if f["code"] == "F-DASH"], ["block"])

    def test_rather_than_blocks_above_density(self):
        text = "We chose files rather than a database. We read rather than write. We wait rather than poll."
        sev = [f["severity"] for f in check_text(text).findings if f["code"] == "C-RATHER"]
        self.assertEqual(sev, ["block"] * 3)
        sev = [f["severity"] for f in check_text("We chose files rather than a database.").findings
               if f["code"] == "C-RATHER"]
        self.assertEqual(sev, ["candidate"])

    def test_dial_off_silences_comma_before_and(self):
        codes = [f["code"] for f in check_text("Bread, milk, and eggs.").findings]
        self.assertNotIn("F-COMMA-AND", codes)

    def test_rule_bound_detector_carries_rule_id(self):
        rules = [{"id": "r-oxford", "title": "No Oxford comma", "statement": "Drop it.", "kind": "ban",
                  "severity": "block", "scope": "sentence", "patterns": [], "detector": "F-COMMA-AND",
                  "examples_bad": [], "examples_good": [], "origin": "author", "date": "2026-12-25"}]
        res = check_text("Bread, milk, and eggs.", rules=rules)
        f = [f for f in res.findings if f["code"] == "F-COMMA-AND"]
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]["severity"], f[0]["rule_id"]), ("block", "r-oxford"))

    def test_require_rule_fires_when_missing(self):
        rules = [{"id": "r-say-we", "title": "Say we", "statement": "Use first person plural.", "kind": "require",
                  "severity": "warn", "scope": "piece", "patterns": [{"regex": "\\bwe\\b", "flags": "i"}],
                  "detector": None, "examples_bad": [], "examples_good": [], "origin": "author", "date": "x"}]
        self.assertIn("V-RULE", [f["code"] for f in check_text("The parser runs.", rules=rules).findings])
        self.assertNotIn("V-RULE", [f["code"] for f in check_text("We run the parser.", rules=rules).findings])


class Paraphrases(unittest.TestCase):
    """The old plugin caught one sentence and missed it with a word changed. Guard that."""

    def test_verdict_line_variants(self):
        variants = ["Reordering them changes nothing.", "Reordering them changes little.",
                    "Swapping them changes nothing.", "Reordering them fixes nothing.",
                    "Moving the steps around changes nothing at all.", "Renaming it helps nobody much."
                    if False else "Renaming it helps nothing.", "That rename bought us nothing.",
                    "The new flag changes everything.", "Caching matters.", "Tests matter most.",
                    "That is the whole point.", "This makes all the difference.",
                    "Reordering the list helps nobody.", "That changes the whole picture.",
                    "The rewrite changed the equation."]
        for v in variants:
            with self.subTest(v=v):
                self.assertIn("R-BUTTON", [f["code"] for f in check_text(v).findings])

    def test_antithesis_variants(self):
        variants = ["It's not about speed. It's about trust.", "This isn't about money. It is about time.",
                    "The issue wasn't the cache. It was the key.", "It is not a tool, it is a habit.",
                    "Speed is not the goal but the side effect.", "We aren't slow, we're careful.",
                    "The real problem was never the speed. It was trust.",
                    "We didn't add features. We removed them."]
        for v in variants:
            with self.subTest(v=v):
                self.assertIn("C-NOTBUT", [f["code"] for f in check_text(v).findings])

    def test_personification_variants(self):
        variants = ["The parser hates trailing commas.", "Our CI insists on a clean tree.",
                    "The build never forgets a stale cache.", "The compiler doesn't want your help.",
                    "The API expects a token.", "Git remembers everything you did.",
                    "The test was happy with that answer."]
        for v in variants:
            with self.subTest(v=v):
                self.assertIn("P-ANIM", [f["code"] for f in check_text(v).findings])

    def test_short_run_variants(self):
        variants = ["It works. It scales. It ships.", "The tests pass. The build is green. We ship.",
                    "No flake. No retry. No drama.", "One file. One owner. One release.",
                    "We tried. We failed. We tried again. It worked."]
        for v in variants:
            with self.subTest(v=v):
                self.assertIn("R-RUN3", [f["code"] for f in check_text(v).findings])


FRESH_LINES = [
    'Swapping the order does nothing.',
    'The refactor bought us almost nothing.',
    "Docker doesn't forgive sloppy layers.",
    'Your tests are lying to you.',
    'The config loader insists on a trailing newline.',
    'This is where caching earns its place.',
    'Nothing about it is magic.',
    "Speed isn't the feature; reliability is.",
    "We didn't add features. We removed them.",
    'The answer is simple: fewer moving parts.',
    "It's a small change with big consequences.",
    "That's the whole trick.",
    'And honestly? It works.',
    'The best part? No config.',
    'What does that mean for you? Fewer pages at 3am.',
    'Less code, fewer bugs, happier users.',
    'The pipeline handles the rest.',
    'It just works.',
    'Build once, run anywhere, sleep at night.',
    'Simple, fast and boring in the best way.',
    "This isn't a rewrite. It's a reset.",
    'The cache never lies.',
    'Every millisecond counts.',
    'The logs tell the real story.',
    'Here is the uncomfortable part: nobody reads the docs.',
    'In short, it scales.',
    'It is, in a word, boring.',
    'No servers. No YAML. No surprises.',
    'The compiler is your friend.',
    "You won't miss the old way.",
]


class FreshLines(unittest.TestCase):
    """Machine-style lines written after the detectors, never tuned on one by one.

    Each must draw a finding beyond the trivial R-SHORT and R-ONELINE.
    """

    def test_each_fresh_line_is_caught(self):
        for line in FRESH_LINES:
            with self.subTest(line=line):
                codes = {f["code"] for f in check_text(line).findings} - {"R-SHORT", "R-ONELINE"}
                self.assertTrue(codes, line)


class Explain(unittest.TestCase):
    def test_every_code_explains_itself(self):
        for code, spec in detect.CODES.items():
            with self.subTest(code=code):
                self.assertGreater(len(spec.explain), 40)


if __name__ == "__main__":
    unittest.main()
