"""Second review: severity defaults, dials.severity, linear detectors and the round 3 shapes."""

import gc
import json
import tempfile
import time
import unittest
from pathlib import Path

from helpers import FILL, FIXTURES, L, L2, expand, load_cases, run_pv

from plainvoice import detect
from plainvoice.check import check_text, default_dials, default_rules
from plainvoice.detect import content_words, stem
from plainvoice.segment import segment
from plainvoice.voice import PvError, Store

# Codes that may report above candidate with shipped defaults when no voice is set. Each is a floor
# item, a literal lexicon phrase, or a threshold the spec sets through a dial.
ABOVE_CANDIDATE = {"F-DASH", "F-ATTR", "F-COMMA-AND", "F-AND-NEG", "F-BANNED", "F-SPELL", "F-NUM",
                   "L-MACHINE", "L-SIGNPOST", "R-RUN2", "R-RUN3", "C-RATHER", "C-INSTEAD", "V-RULE", "U-TOOLONG"}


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
        self.assertEqual(sev_of(check_text(run3), "R-RUN3"), ["block"])
        self.assertEqual(sev_of(check_text(run3, dials={"severity": {"R-RUN3": "candidate"}}), "R-RUN3"),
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
        res = check_text("A \u2014 B is here.", dials={"severity": {"F-DASH": "candidate"}})
        self.assertEqual(sev_of(res, "F-DASH"), ["block"])
        res = check_text("Generated with ChatGPT.", dials={"severity": {"F-ATTR": "off"}})
        self.assertEqual(sev_of(res, "F-ATTR"), ["block"])

    @staticmethod
    def _rule(origin, severity):
        return {"id": "r-contrast-" + origin, "title": "contrast", "statement": "no contrast frames",
                "kind": "ban", "severity": severity, "scope": "sentence", "detector": "C-NOTBUT",
                "origin": origin}

    def test_three_layers_author_rule_then_dial_then_default_rule(self):
        author, default = self._rule("author", "block"), self._rule("default", "warn")
        over = {"severity": {"C-NOTBUT": "candidate"}}
        # A shipped default rule alone decides.
        self.assertEqual(sev_of(check_text(self.TEXT, rules=[default]), "C-NOTBUT"), ["warn"])
        # dials.severity beats the shipped default rule.
        self.assertEqual(sev_of(check_text(self.TEXT, rules=[default], dials=over), "C-NOTBUT"), ["candidate"])
        # An author rule beats dials.severity, whichever order the rules come in.
        for rules in ([author, default], [default, author]):
            res = check_text(self.TEXT, rules=rules, dials=over)
            self.assertEqual(sev_of(res, "C-NOTBUT"), ["block"])
            self.assertEqual({f["rule_id"] for f in res.findings if f["code"] == "C-NOTBUT"}, {"r-contrast-author"})
        # off from the dial drops a code a default rule binds.
        self.assertEqual(sev_of(check_text(self.TEXT, rules=[default], dials={"severity": {"C-NOTBUT": "off"}}),
                                "C-NOTBUT"), [])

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

    def test_cli_set_beats_the_shipped_run_rule(self):
        env = {"PLAINVOICE_HOME": str(self.store.path)}
        draft = self.dir / "d.md"
        draft.write_text("It works. It scales. It ships.\n", encoding="utf-8")
        self.assertEqual(run_pv("check", draft, env=env).returncode, 1)
        r = run_pv("dials", "set", "severity.R-RUN3", "candidate", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines(), ['severity.R-RUN3 = "candidate"'])
        res = json.loads(run_pv("check", draft, "--json", env=env).stdout)
        self.assertEqual({f["severity"] for f in res["findings"] if f["code"] == "R-RUN3"}, {"candidate"})
        self.assertEqual(run_pv("check", draft, env=env).returncode, 0)

    def test_cli_set_names_the_author_rule_that_overrides_it(self):
        env = {"PLAINVOICE_HOME": str(self.store.path)}
        self.store.rule_add({"id": "r-my-runs", "title": "runs", "statement": "no three short sentences",
                             "kind": "ban", "severity": "block", "scope": "paragraph", "detector": "R-RUN3",
                             "origin": "author"})
        r = run_pv("dials", "set", "severity.R-RUN3", "candidate", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.strip().splitlines()
        self.assertEqual(len(lines), 2, r.stdout)
        self.assertIn("r-my-runs", lines[1])
        draft = self.dir / "d.md"
        draft.write_text("It works. It scales. It ships.\n", encoding="utf-8")
        self.assertEqual(run_pv("check", draft, env=env).returncode, 1)


class Speed(unittest.TestCase):
    """Every detector and the segmenter grow linearly with the text, whatever the text is made of.

    Each payload is repeated to four sizes from 12,500 to 100,000 characters. A
    detector fails when its cost per character at the largest size is more than
    RATIO times its cost per character at the smallest, or when it takes more
    than LIMIT seconds at 50,000. The smallest size is charged at least FLOOR
    seconds, so a detector measured in microseconds cannot flake. Time is the
    process's own CPU time with the garbage collector paused. Each size
    counts its best of up to five runs. The runs stop early once no detector
    fails, so a quiet machine measures once and a busy one keeps measuring.
    """

    PAYLOADS = {
        "one 20,000 character token": "x" * 20000 + " ",
        "5,000 character words": "b" * 5000 + " ",
        "190 character words": "c" * 190 + " ",
        "64 character hashes": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 ",
        "unclosed paren": "(alpha beta ",
        "unclosed quote": "\"alpha beta ",
        "unclosed bracket": "[alpha beta ",
        "escaped bracket": "\\[ ",
        "unpaired backticks": "`` a ` b ",
        "unclosed tag": "<a href ",
        "nested commas": "a, b, (c, d, e), f, ",
        "runs of capitals": "QWERTYUIOPASDFGH ",
        "initials": "A. B. C. D. ",
        "repeated not": "not ",
        "one sentence with no period": "the parser reads every line and writes ",
        "2,000 short sentences": "The build passed today. ",
        "a b,": "a b, ", "think of": "think of ", "not x but": "not x but ", "the thing we": "the thing we ",
        "x, y and": "x, y and ", "It works.": "It works. ", "brackets": "(a) [b] \"c\" ",
        "grumpy": "is grumpy about ", "errors users see": "the errors users see ",
        "spaces only": " ",
        "tabs only": "\t",
        "NBSP run": "\u00a0",
        "indent then text": " " * 8000 + "the parser reads it\n",
        "text, 8,000 spaces, text": "the parser reads" + " " * 8000 + "every line. ",
        "a: repeated": "a: ",
        "one-word sentences": "Done. ",
        "zero-width joined words": "word\u2060",
        "CJK run": "\u6f22\u5b57\u306e\u6587",
    }
    SIZES = (12500, 25000, 50000, 100000)
    LIMIT = 1.0
    RATIO = 4.0
    FLOOR = 0.01
    TRIES = 5

    @staticmethod
    def _text(p, n):
        return (p * (n // len(p) + 1))[:n]

    @staticmethod
    def _times(text, dials, rules):
        clock = time.process_time
        was_on = gc.isenabled()
        gc.disable()
        try:
            t = clock()
            doc = segment(text)
            out = {"segment": clock() - t}
            ctx = detect.Ctx(doc, dials, rules=rules)
            for codes, f in detect.FUNCS:
                t = clock()
                for _ in f(ctx):
                    pass
                out[codes[0]] = clock() - t
        finally:
            if was_on:
                gc.enable()
        return out

    def _bad(self, best):
        lo, hi = self.SIZES[0], self.SIZES[-1]
        out = []
        for k in best[lo]:
            small = max(best[lo][k], self.FLOOR) / lo
            if best[hi][k] / hi > self.RATIO * small or best[50000][k] > self.LIMIT:
                out.append(k)
        return sorted(out)

    def test_each_detector_on_each_payload_at_four_sizes(self):
        dials, rules = default_dials(), default_rules()
        for name, p in self.PAYLOADS.items():
            texts = {n: self._text(p, n) for n in self.SIZES}
            best = {n: self._times(t, dials, rules) for n, t in texts.items()}
            for _ in range(self.TRIES - 1):
                if not self._bad(best):
                    break
                for n, t in texts.items():
                    for k, v in self._times(t, dials, rules).items():
                        best[n][k] = min(best[n][k], v)
            with self.subTest(payload=name):
                bad = self._bad(best)
                self.assertEqual(bad, [], "; ".join(
                    "%s %s" % (k, ", ".join("%.3fs at %dk" % (best[n][k], n // 1000) for n in self.SIZES))
                    for k in bad))

    def test_a_token_longer_than_200_characters_is_opaque(self):
        doc = segment("We read " + "x" * 201 + " and then " + "y" * 200 + " twice.")
        self.assertEqual(doc.masked.count("x"), 0)
        self.assertEqual(doc.masked.count("y"), 200)
        self.assertEqual(len(doc.masked), len(doc.source))
        blob = "Stable, " + "q" * 300 + ", and fast"
        self.assertEqual([f for f in check_text(blob).findings if f["code"] == "L-TRIAD"], [])

    def test_the_floor_still_reads_a_long_token(self):
        word = "\u2014".join(["word"] * 60)
        res = check_text("We wrote " + word + " once.")
        self.assertEqual(len([f for f in res.findings if f["code"] == "F-DASH" and f["severity"] == "block"]), 59)
        self.assertEqual(segment("Plain " + "z" * 300 + " text.").units[0].words, 3)
        in_code = check_text("Run `" + word + "` once.")
        self.assertEqual([f for f in in_code.findings if f["code"] == "F-DASH"], [])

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


class ReviewThree(unittest.TestCase):
    def test_two_honest_contrasts_in_a_short_note_stay_candidates(self):
        for text in ("We read from disk rather than memory. The job polls rather than subscribes.",
                     "Use the flag instead of the env var. Pin the tag instead of main."):
            with self.subTest(text=text):
                res = check_text(text)
                found = {f["severity"] for f in res.findings if f["code"] in ("C-RATHER", "C-INSTEAD")}
                self.assertEqual(found, {"candidate"})

    def test_three_dense_contrasts_block(self):
        text = "Read disk rather than memory. Poll rather than subscribe. Log rather than alert."
        self.assertEqual(set(sev_of(check_text(text), "C-RATHER")), {"block"})
        text = "Use flags instead of env. Pin tags instead of main. Ship weekly instead of daily."
        self.assertEqual(set(sev_of(check_text(text), "C-INSTEAD")), {"block"})

    def test_three_sparse_contrasts_stay_candidates(self):
        # Three in about 1,900 words sit under the shipped two per 1,000.
        text = " ".join([FILL] * 2 + ["We read disk rather than memory."])
        text = " ".join([text] * 3)
        self.assertEqual(set(sev_of(check_text(text), "C-RATHER")), {"candidate"})

    def test_no_voice_applies_no_default_rule(self):
        with tempfile.TemporaryDirectory() as d:
            draft = Path(d) / "d.md"
            draft.write_text("We moved the cache to disk last week.\n\nHope this helps!\n", encoding="utf-8")
            env = {"PLAINVOICE_HOME": str(Path(d) / "absent")}
            plain = json.loads(run_pv("check", draft, "--json", env=env).stdout)
            self.assertIn("r-service-signoff", {f["rule_id"] for f in plain["findings"]})
            bare = json.loads(run_pv("check", draft, "--json", "--no-voice", env=env).stdout)
            self.assertEqual([f for f in bare["findings"] if f["rule_id"] or f["code"] == "V-RULE"], [])
            draft.write_text("It works. It scales. It ships.\n", encoding="utf-8")
            r = run_pv("check", draft, "--no-voice", env=env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("R-RUN3 block:", r.stdout)


class Round3Shapes(unittest.TestCase):
    def test_round3_probes_are_caught_on_the_intended_span(self):
        rows = _probe_rows("probes_round3.txt")
        self.assertEqual(len(rows), 21)
        for codes, anchor, text in rows:
            with self.subTest(text=text):
                a = text.index(anchor)
                b = a + len(anchor)
                found = [f for f in check_text(text).findings if f["code"] not in ("R-SHORT", "R-ONELINE")]
                self.assertTrue([f for f in found if f["code"] in codes and f["start"] < b and f["end"] > a],
                                "%s not on %r; found %s" % (codes, anchor, [(f["code"], f["excerpt"]) for f in found]))

    def test_each_shape_has_five_cases_each_way(self):
        self.assertEqual(len(SHAPES), 11)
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
