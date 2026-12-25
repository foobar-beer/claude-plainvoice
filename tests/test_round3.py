"""Second review: severity defaults, dials.severity, linear detectors and the round 3 shapes."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from helpers import FIXTURES, L, L2, expand, load_cases, run_pv

from plainvoice import detect
from plainvoice.check import check_text, default_dials, default_rules
from plainvoice.detect import content_words, stem
from plainvoice.segment import segment
from plainvoice.voice import PvError, Store

# Codes that may report above candidate with shipped defaults and no voice. Each is a floor
# item, a literal lexicon phrase, or a threshold the spec sets through a dial.
ABOVE_CANDIDATE = {"F-DASH", "F-ATTR", "F-COMMA-AND", "F-AND-NEG", "F-BANNED", "F-SPELL", "F-NUM",
                   "L-MACHINE", "L-SIGNPOST", "R-RUN2", "R-RUN3", "C-RATHER", "C-INSTEAD", "V-RULE"}


def sev_of(res, code):
    return [f["severity"] for f in res.findings if f["code"] == code]


class SeverityDefaults(unittest.TestCase):
    HONEST = [
        "Ignore the first two columns of the export, since the vendor pads them with zeros.",
        "Forget the old config path when you upgrade, because the installer moves it for you.",
        "The point is that the lock is held for the whole transaction.",
        "The key is to add a unique index before the backfill runs.",
        "We did not drop the column, because two reports still read it.",
        "In this section of the runbook, the commands assume a root shell.",
        "It isn't the network, so we checked the disk next.",
    ]

    def test_honest_shapes_report_as_candidates(self):
        for text in self.HONEST:
            with self.subTest(text=text):
                loud = [(f["code"], f["severity"]) for f in check_text(text).findings
                        if f["severity"] != "candidate"]
                self.assertEqual(loud, [])

    def test_only_floor_lexicon_and_dial_thresholds_report_above_candidate(self):
        cases = load_cases()
        for code, case in cases.items():
            if case.get("dials") or case.get("rules") is not None or case.get("voice_metrics"):
                continue  # a case that sets its own dials or rules is testing an override
            for text in case["pos"] + case["neg"]:
                for f in check_text(expand(text)).findings:
                    if f["severity"] != "candidate":
                        with self.subTest(code=code, finding=f["code"], text=text):
                            self.assertIn(f["code"], ABOVE_CANDIDATE)

    def test_r_uniform_and_one_line_paragraphs_are_candidates(self):
        uniform = " ".join(["The worker reads one batch from the queue each time."] * 5)
        self.assertEqual(set(sev_of(check_text(uniform), "R-UNIFORM")), {"candidate"})
        self.assertEqual(sev_of(check_text("A short paragraph here."), "R-ONELINE"), ["candidate"])


class SeverityOverrides(unittest.TestCase):
    TEXT = "It's not a cache, it's a database."

    def test_override_raises_and_lowers(self):
        self.assertEqual(sev_of(check_text(self.TEXT), "C-NOTBUT"), ["candidate"])
        self.assertEqual(sev_of(check_text(self.TEXT, dials={"severity": {"C-NOTBUT": "warn"}}), "C-NOTBUT"),
                         ["warn"])
        run3 = "It works. It scales. It ships."
        self.assertEqual(sev_of(check_text(run3, rules=[], dials={"severity": {"R-RUN3": "candidate"}}), "R-RUN3"),
                         ["candidate"])

    def test_off_drops_the_findings(self):
        self.assertEqual(sev_of(check_text(self.TEXT, dials={"severity": {"C-NOTBUT": "off"}}), "C-NOTBUT"), [])

    def test_override_reaches_codes_whose_detector_picks_its_own_severity(self):
        text = (L + " We chose files rather than a database. " + L2 + " The cache sits on disk rather than "
                "in memory. " + L + " We log rather than alert.")
        self.assertIn("block", sev_of(check_text(text), "C-RATHER"))
        self.assertEqual(set(sev_of(check_text(text, dials={"severity": {"C-RATHER": "warn"}}), "C-RATHER")),
                         {"warn"})

    def test_dash_and_attribution_cannot_be_lowered(self):
        res = check_text("A — B is here.", dials={"severity": {"F-DASH": "candidate"}})
        self.assertEqual(sev_of(res, "F-DASH"), ["block"])
        res = check_text("Generated with ChatGPT.", dials={"severity": {"F-ATTR": "off"}})
        self.assertEqual(sev_of(res, "F-ATTR"), ["block"])

    def test_a_bound_rule_decides_before_the_override(self):
        rule = {"id": "r-contrast", "title": "contrast", "statement": "no contrast frames", "kind": "ban",
                "severity": "block", "scope": "sentence", "detector": "C-NOTBUT"}
        res = check_text(self.TEXT, rules=[rule], dials={"severity": {"C-NOTBUT": "candidate"}})
        self.assertEqual(sev_of(res, "C-NOTBUT"), ["block"])

    def test_shipped_default_is_an_empty_map(self):
        self.assertEqual(default_dials()["severity"], {})


class SeverityDial(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "voice")
        self.store.init("Synthetic", summary="Plain.")

    def tearDown(self):
        self.tmp.cleanup()

    def test_set_validate_and_remove(self):
        self.store.dial_set("severity.L-META", "warn")
        self.assertEqual(self.store.dials()["severity"], {"L-META": "warn"})
        self.assertEqual(self.store.validate()[0], [])
        for code, value in (("F-DASH", "warn"), ("F-ATTR", "off"), ("X-NOPE", "warn"), ("L-META", "loud")):
            with self.subTest(code=code, value=value):
                with self.assertRaises(PvError):
                    self.store.dial_set("severity." + code, value)
        with self.assertRaises(PvError):
            self.store.dial_set("severity", {"L-META": "warn"})
        self.store.dial_set("severity.L-META", None)
        self.assertEqual(self.store.dials()["severity"], {})

    def test_a_hand_edited_map_is_validated(self):
        self.store.dials_file.write_text(json.dumps({"schema": "plainvoice.dials.v1",
                                                     "severity": {"F-ATTR": "candidate", "Q-X": "warn"}}),
                                         encoding="utf-8")
        errors = self.store.validate()[0]
        self.assertTrue(any("severity.F-ATTR cannot be set below block" in e for e in errors), errors)
        self.assertTrue(any("severity.Q-X names no detector code" in e for e in errors), errors)

    def test_cli_sets_it_and_check_follows(self):
        env = {"PLAINVOICE_HOME": str(self.store.path)}
        draft = self.dir / "d.md"
        draft.write_text("This tutorial describes how we shard the queue for billing.\n", encoding="utf-8")
        before = json.loads(run_pv("check", draft, "--json", env=env).stdout)
        self.assertEqual({f["severity"] for f in before["findings"] if f["code"] == "L-META"}, {"candidate"})
        r = run_pv("dials", "set", "severity.L-META", "warn", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('severity.L-META = "warn"  (voice)', run_pv("dials", "show", env=env).stdout)
        after = json.loads(run_pv("check", draft, "--json", env=env).stdout)
        self.assertEqual({f["severity"] for f in after["findings"] if f["code"] == "L-META"}, {"warn"})
        r = run_pv("dials", "set", "severity.F-DASH", "warn", env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot be set below block", r.stderr)


class Speed(unittest.TestCase):
    """Every detector stays linear, so a 50,000 character line of a repeated payload takes under 2 seconds."""

    PAYLOADS = ["a b, ", "think of ", "not x but ", "the thing we ", "x, y and ", "It works. ",
                "(a) [b] \"c\" ", "is grumpy about ", "the errors users see "]
    LIMIT = 2.0

    def test_each_detector_on_each_payload(self):
        dials = default_dials()
        for p in self.PAYLOADS:
            text = (p * (50000 // len(p) + 1))[:50000]
            t = time.perf_counter()
            doc = segment(text)
            took = time.perf_counter() - t
            self.assertLess(took, self.LIMIT, "segment on %r took %.2fs" % (p, took))
            ctx = detect.Ctx(doc, dials, rules=default_rules())
            for codes, f in detect.FUNCS:
                t = time.perf_counter()
                for _ in f(ctx):
                    pass
                took = time.perf_counter() - t
                with self.subTest(payload=p, detector=codes[0]):
                    self.assertLess(took, self.LIMIT, "%s on %r took %.2fs" % (codes[0], p, took))

    def test_the_lexicon_prefilter_changes_no_result(self):
        lex = detect.load_lexicon()
        texts = [expand(t) for case in load_cases().values() for t in case["pos"] + case["neg"]]
        with_filter = [[(f["code"], f["start"], f["end"]) for f in check_text(t).findings if f["code"] == "L-MACHINE"]
                       for t in texts]
        saved = list(lex.machine_lit)
        try:
            lex.machine_lit[:] = [""] * len(saved)
            without = [[(f["code"], f["start"], f["end"]) for f in check_text(t).findings if f["code"] == "L-MACHINE"]
                       for t in texts]
        finally:
            lex.machine_lit[:] = saved
        self.assertEqual(with_filter, without)
        self.assertTrue(any(with_filter))

    def test_required_literal(self):
        for pattern, lit in (("seamless(?:ly)?", "seamless"), ("delve|delving", ""), ("colou?r", "colo"),
                             ("a\\s+testament\\s+to", "testament"), ("game[- ]changers?", "changer")):
            with self.subTest(pattern=pattern):
                self.assertEqual(detect.required_literal(pattern), lit)


def _probe_rows(name):
    rows = []
    for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            codes, anchor, text = line.split(" | ", 2)
            rows.append((set(codes.split(",")), anchor, text))
    return rows


SHAPES = json.loads((FIXTURES / "shape_cases.json").read_text(encoding="utf-8"))["shapes"]


class Round3Shapes(unittest.TestCase):
    def test_round3_probes_are_caught_on_the_intended_span(self):
        rows = _probe_rows("probes_round3.txt")
        self.assertEqual(len(rows), 22)
        for codes, anchor, text in rows:
            with self.subTest(text=text):
                a = text.index(anchor)
                b = a + len(anchor)
                found = [f for f in check_text(text).findings if f["code"] not in ("R-SHORT", "R-ONELINE")]
                self.assertTrue([f for f in found if f["code"] in codes and f["start"] < b and f["end"] > a],
                                "%s not on %r; found %s" % (codes, anchor, [(f["code"], f["excerpt"]) for f in found]))

    def test_each_shape_has_five_cases_each_way(self):
        self.assertEqual(len(SHAPES), 12)
        for name, shape in SHAPES.items():
            with self.subTest(shape=name):
                self.assertGreaterEqual(len(shape["pos"]), 5)
                self.assertGreaterEqual(len(shape["neg"]), 5)

    def test_positives_fire_and_negatives_stay_quiet(self):
        for name, shape in SHAPES.items():
            for text in shape["pos"]:
                with self.subTest(shape=name, text=text):
                    self.assertIn(shape["code"], [f["code"] for f in check_text(text).findings])
            for text in shape["neg"]:
                with self.subTest(shape=name, text=text):
                    self.assertNotIn(shape["code"], [f["code"] for f in check_text(text).findings])

    def test_cases_share_no_content_word_with_the_probes(self):
        probe = set()
        for _, _, text in _probe_rows("probes_round3.txt"):
            probe.update(stem(w) for w in content_words(text))
        for name, shape in SHAPES.items():
            for text in shape["pos"] + shape["neg"]:
                with self.subTest(shape=name, text=text):
                    shared = {w for w in content_words(text) if stem(w) in probe} - set(shape["markers"])
                    self.assertEqual(shared, set())


class SharedHelpers(unittest.TestCase):
    def test_one_finite_verb_test_and_one_triad_finder(self):
        for gone in ("_is_finite", "_has_finite", "_verb_form", "_verbish", "find_triads", "verb_triads",
                     "anaphoric_triples"):
            self.assertFalse(hasattr(detect, gone), gone)
        self.assertEqual(detect.verb_form("shipped"), "past")
        self.assertEqual(detect.verb_form("speed"), None)
        self.assertTrue(detect.is_finite("writes", "he"))
        self.assertFalse(detect.is_finite("write", "he"))
        self.assertFalse(detect.is_finite("ship", "noun", strict=True))
        self.assertTrue(detect.finite_in(["we", "moved", "it"]))
        self.assertFalse(detect.finite_in(["the", "fast", "parser"]))

    def test_triads_reports_every_kind(self):
        text = ("The worker reads the queue, retries failures and logs the rest. Less code, fewer bugs, happier "
                "users. The tier is durable, quiet and inexpensive. It bends, it holds, it springs upright. "
                "We bought eggs, milk and bread.")
        ctx = detect.Ctx(segment(text), default_dials())
        kinds = {k for k, _, _, _ in detect.triads(ctx)}
        self.assertEqual(kinds, {"verbs", "bare", "predicate", "anaphora", "list"})


if __name__ == "__main__":
    unittest.main()
