"""The time bound on every read, the slow patterns from the fifth review, U-TOOLONG and line-end sentences."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from helpers import FILL, FIXTURES, HUGE, L, expand, load_cases, run_pv, slack

from plainvoice import check as C
from plainvoice import cli, detect
from plainvoice import segment as S
from plainvoice.check import check_text, check_text_bounded, default_rules
from plainvoice.voice import Store, validate_dials

# A rule pattern that backtracks exponentially on a run of a's that does not end the text.
SLOW_RULE = {"id": "r-slow", "title": "Slow", "statement": "Cut it.", "kind": "ban", "severity": "warn",
             "scope": "sentence", "origin": "author", "patterns": [{"regex": "(a+)+$", "flags": ""}]}
STUCK = "Third " + "a" * 40 + "b line."


def _rules(*extra):
    return default_rules() + list(extra)


class Bounded(unittest.TestCase):
    def test_a_read_that_finishes_is_the_same_as_check_text(self):
        texts = [expand(t) for c in load_cases().values() for t in c["pos"][:2] + c["neg"][:1]]
        texts += [(FIXTURES / "clean_draft.md").read_text(encoding="utf-8")]
        for text in texts[::3]:
            with self.subTest(text=text[:50]):
                a, b = check_text(text), check_text_bounded(text, seconds=60)
                self.assertFalse(b.timed_out)
                self.assertEqual(a.findings, b.findings)
                self.assertEqual(a.to_json(), b.to_json())
                self.assertEqual(len(a.hits), len(b.hits))

    def test_a_read_that_runs_out_of_time_is_one_block_at_its_line(self):
        text = "It broke \u2014 badly.\n\nSecond paragraph here.\n\n" + STUCK + "\n"
        room = slack()
        started = time.monotonic()
        res = check_text_bounded(text, seconds=2, rules=_rules(SLOW_RULE))
        took = time.monotonic() - started
        self.assertLess(took, 4 + room)
        self.assertTrue(res.timed_out)
        self.assertIsNone(res.doc)
        self.assertEqual(res.exit_code, 1)
        stop = [f for f in res.findings if f["code"] == "U-TIMEOUT"]
        self.assertEqual(len(stop), 1)
        f = stop[0]
        self.assertEqual((f["severity"], f["line"]), ("block", 5))
        self.assertEqual(f["message"], "pv could not read this draft in 2 seconds; the last unit it started "
                                       "was at line 5")
        self.assertEqual(f["fix_hint"], "break that line up or fence it")
        self.assertEqual(text[f["start"]:f["end"]], f["excerpt"])
        self.assertTrue(f["excerpt"].startswith("Third aaa"))
        # The detectors that finished before the slow rule keep their findings.
        self.assertIn("F-DASH", {x["code"] for x in res.findings})
        self.assertEqual([x["id"] for x in res.findings], ["c%03d" % n for n in range(1, len(res.findings) + 1)])
        self.assertEqual(res.units_read, 3)
        self.assertEqual(res.to_json()["units"], 3)
        self.assertIn("3 units read", res.render())

    def test_the_seconds_come_from_the_dials(self):
        self.assertEqual(C.check_seconds(None), 20)
        self.assertEqual(C.check_seconds({"limits": {"check_seconds": 7}}), 7)
        self.assertEqual(C.check_seconds({"limits": {"check_seconds": 500}}), 120)
        self.assertEqual(C.check_seconds({"limits": {"check_seconds": "x"}}), 20)
        room = slack()
        started = time.monotonic()
        res = check_text_bounded("Fine.\n\n" + STUCK, dials={"limits": {"check_seconds": 2}},
                                 rules=_rules(SLOW_RULE))
        self.assertTrue(res.timed_out)
        self.assertLess(time.monotonic() - started, 4 + room)

    def test_the_dial_is_validated(self):
        for bad in (1, 121, "20", True, None):
            errs, _ = validate_dials(C.deep_merge(C.default_dials(), {"limits": {"check_seconds": bad}}))
            self.assertIn("dial limits.check_seconds must be a number from 2 to 120", errs)
        for good in (2, 20, 120, 7.5):
            errs, _ = validate_dials(C.deep_merge(C.default_dials(), {"limits": {"check_seconds": good}}))
            self.assertEqual(errs, [])

    def test_an_error_in_the_child_reaches_the_caller(self):
        with self.assertRaises(TypeError):
            check_text_bounded("A line.", seconds=10, lines=("a", "b"))

    def test_the_line_filter_applies_to_the_findings_kept_at_a_timeout(self):
        text = "It broke \u2014 badly.\n\nAnd it broke \u2014 again.\n\n" + STUCK
        res = check_text_bounded(text, seconds=2, rules=_rules(SLOW_RULE), lines=(3, 5))
        self.assertEqual(sorted({f["line"] for f in res.findings if f["code"] == "F-DASH"}), [3])

    def test_the_cli_turns_the_bound_on_and_restores_it(self):
        self.assertFalse(C.DEFAULT_BOUNDED)
        with tempfile.TemporaryDirectory() as tmp:
            draft = Path(tmp) / "d.md"
            draft.write_text("Fine words here.\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main(["check", str(draft), "--no-voice", "--json"])
        self.assertEqual(json.loads(out.getvalue())["counts"]["block"], 0)
        self.assertFalse(C.DEFAULT_BOUNDED)


class BoundedCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {"PLAINVOICE_HOME": str(self.dir / "voice")}
        self.pv("voice", "init", "--name", "Synthetic", "--summary", "Plain.")
        self.pv("rule", "add", "--id", "r-slow", "--title", "Slow", "--statement", "Cut it.", "--kind", "ban",
                "--severity", "warn", "--scope", "sentence", "--flags", "", "--pattern", "(a+)+$")
        self.pv("dials", "set", "limits.check_seconds", "2")

    def tearDown(self):
        self.tmp.cleanup()

    def pv(self, *args, code=0):
        r = run_pv(*args, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r

    def test_pv_check_stops_at_the_limit_and_fails(self):
        draft = self.dir / "d.md"
        draft.write_text("Plain words open the draft.\n\n" + STUCK + "\n", encoding="utf-8")
        room = slack()
        started = time.monotonic()
        r = self.pv("check", draft, code=1)
        self.assertLess(time.monotonic() - started, 6 + room)
        self.assertIn('L3 U-TIMEOUT block: "' + STUCK + '" - pv could not read this draft in 2 seconds; '
                      'the last unit it started was at line 3', r.stdout)
        self.assertIn("    fix: break that line up or fence it", r.stdout)
        js = json.loads(self.pv("check", draft, "--json", code=1).stdout)
        self.assertEqual([f["code"] for f in js["findings"] if f["severity"] == "block"], ["U-TIMEOUT"])

    def test_a_draft_that_reads_in_time_is_unchanged(self):
        draft = self.dir / "d.md"
        draft.write_text(FILL + "\n", encoding="utf-8")
        r = self.pv("check", draft, "--json")
        self.assertEqual(json.loads(r.stdout)["counts"]["block"], 0)

    def test_dials_reject_a_limit_out_of_range(self):
        r = self.pv("dials", "set", "limits.check_seconds", "500", code=2)
        self.assertIn("limits.check_seconds must be a number from 2 to 120", r.stderr)


class SlowInputs(unittest.TestCase):
    """The inputs the fifth review found, each well under a second now."""

    CASES = [
        ("RE_HTML_LINE", S.RE_HTML_LINE, "<b x/>" * 5000 + "<b"),
        ("RE_FOOTREF", S.RE_FOOTREF, ("[^x" * 34000)[:100000]),
        ("RE_AUTOLINK", S.RE_AUTOLINK, "<https:x" * 12500),
        ("co-authored-by", detect.RE_ATTR[0], "co-authored-by: bob " * 5000),
        ("RE_LINK", S.RE_LINK, ("[](" * 16667)[:50000]),
    ]

    def _cpu(self, fn):
        best = 9.0
        for _ in range(3):
            t = time.process_time()
            fn()
            best = min(best, time.process_time() - t)
        return best

    def test_each_pattern(self):
        for name, rx, text in self.CASES:
            with self.subTest(pattern=name):
                self.assertLess(self._cpu(lambda: list(rx.finditer(text))), 0.5)

    def test_many_hits_on_one_line_outside_any_unit(self):
        text = "<!-- " + "co-authored-by: claude " * 3000 + " -->"
        took = self._cpu(lambda: check_text(text))
        res = check_text(text)
        self.assertEqual(len([f for f in res.findings if f["code"] == "F-ATTR"]), 3000)
        self.assertLess(took, 2.0)
        for f in res.findings[:50]:
            self.assertIn(f["excerpt"], text)
            self.assertLessEqual(len(f["excerpt"]), 140)

    def test_html_lines_still_read_as_html(self):
        for line in ("<div class=\"a/b\">", "<br/>", "<img src=x />", "<a href=\"x/y\"><b>", "</div>  <p>"):
            with self.subTest(line=line):
                self.assertIsNotNone(S.RE_HTML_LINE.match(line))
        for line in ("<b>bold</b> text", "a <br/>", "<b x/", "<3 you"):
            with self.subTest(line=line):
                self.assertIsNone(S.RE_HTML_LINE.match(line))

    def test_links_and_footnotes_mask_as_before(self):
        # A link title is text a reader sees, so it stays (test_review7.Segmenter covers it).
        doc = S.segment("See [the docs](https://x.org/a \"Title\") and [b]( <https://u.org> ) and a note[^1].")
        self.assertEqual(" ".join(doc.masked.split()), "See the docs \"Title\" and b and a note .")
        self.assertIn(S.URL_CH, S.segment("Mail <https://example.com/x> now.").masked)


class TooLongSeverity(unittest.TestCase):
    def _toolong(self, text, rules=None):
        res = check_text(text, rules=rules)
        return res, [f for f in res.findings if f["code"] == "U-TOOLONG"]

    def test_glued_prose_blocks(self):
        # A paragraph that opens in lowercase ends a sentence at '. then' (see segment._sentence_spans), so
        # this one opens with a capital.
        glued = "The " + " ".join(["parser reads every line, writes it out. then it stops"] * 400)
        res, found = self._toolong(glued)
        self.assertEqual([f["severity"] for f in found], ["block"])
        self.assertIn("of prose run together as one unit", found[0]["message"])
        self.assertEqual(res.exit_code, 1)

    def test_data_warns(self):
        for data in (HUGE, "x1,y2;" * 4000, "9f86d081 " * 2500):
            with self.subTest(data=data[:20]):
                _, found = self._toolong(data)
                self.assertEqual([f["severity"] for f in found], ["warn"])

    def test_an_author_ban_rule_still_reads_a_long_unit(self):
        ban = {"id": "r-no-leverage", "title": "No leverage", "statement": "Say use.", "kind": "ban",
               "severity": "block", "scope": "sentence", "origin": "author",
               "patterns": [{"regex": "\\bleverage\\b", "flags": "i"}]}
        words = ["the parser reads every line and writes"] * 800
        # Matches at the start, across the first window edges and at the very end.
        for k in (0, 47, 48, 49, 400, 799):
            words[k] += " leverage"
        text = " ".join(words) + "."
        self.assertGreater(len(text), S.MAX_UNIT)
        res = check_text(text, rules=_rules(ban))
        hits = sorted(f["start"] for f in res.findings if f.get("rule_id") == "r-no-leverage")
        want = sorted(i for i in range(len(text)) if text.startswith("leverage", i))
        self.assertEqual(hits, want)
        self.assertTrue(all(text[f["start"]:f["end"]] == "leverage" for f in res.findings
                            if f.get("rule_id") == "r-no-leverage"))

    def test_shipped_rules_and_prefer_rules_stay_out_of_it(self):
        base = {"title": "T", "statement": "S.", "severity": "warn", "scope": "sentence",
                "patterns": [{"regex": "\\breads\\b", "flags": "i"}]}
        rules = [dict(base, id="r-default-ban", kind="ban", origin="default"),
                 dict(base, id="r-prefer", kind="prefer", origin="author")]
        res = check_text(HUGE, rules=rules)
        self.assertEqual([f for f in res.findings if f["code"] == "V-RULE"], [])

    def test_the_window_scan_finds_each_match_once(self):
        text = ("ab " * 3000) + "x"
        rx = detect.re.compile(r"ab")
        got = list(detect._windowed(rx, text, 0, len(text)))
        self.assertEqual(got, [(i, i + 2) for i in range(0, 9000, 3)])


class LineEndSentences(unittest.TestCase):
    def test_a_period_at_the_end_of_a_line_ends_the_sentence(self):
        doc = S.segment("The build passed on the first try.\nthen the deploy went out.\nwhy did it work?\nno one knows")
        self.assertEqual([u.text for u in doc.units], ["The build passed on the first try.",
                                                         "then the deploy went out.", "why did it work?",
                                                         "no one knows"])

    def test_a_long_paragraph_of_lowercase_lines_is_many_units(self):
        para = "\n".join(["the parser reads every line and writes it out to the log."] * 2000)
        doc = S.segment(para)
        self.assertEqual(len(doc.units), 2000)
        self.assertEqual([f for f in check_text(para).findings if f["code"] == "U-TOOLONG"], [])

    def test_abbreviations_inside_a_line_still_hold(self):
        doc = S.segment("We use tools e.g. grep and sed.\nThat is all.")
        self.assertEqual(len(doc.units), 2)


class CorpusNotes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "voice")
        self.store.init("Synthetic", summary="Plain.")
        self.env = {"PLAINVOICE_HOME": str(self.store.path)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_file_is_singular(self):
        f = Path(self.tmp.name) / "one.md"
        f.write_text(L + "\n", encoding="utf-8")
        self.store.corpus_add(f, "own-hand", "general")
        self.assertIn("1 file, 0 of them the own side of a pair", run_pv("corpus", "list", env=self.env).stdout)

    def test_removing_the_own_side_of_a_pair_says_the_pair_stays(self):
        self.store.import_source(FIXTURES / "voice_source_synth")
        linked = next(e for e in self.store.index() if e.get("from_pair"))
        r = run_pv("corpus", "remove", linked["file"], env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: it was the own side of pair %s, which stays in pairs.jsonl" % linked["from_pair"],
                      r.stdout)
        self.assertIn(linked["from_pair"], [p["id"] for p in self.store.pairs()])
        plain = next(e for e in self.store.index() if not e.get("from_pair"))
        r = run_pv("corpus", "remove", plain["file"], env=self.env)
        self.assertNotIn("note:", r.stdout)


if __name__ == "__main__":
    unittest.main()
