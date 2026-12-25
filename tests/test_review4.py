"""Hard bounds on blanks and unit length, the floor around masked spans and corpus upkeep (fourth review)."""

import json
import tempfile
import unittest
from pathlib import Path

from helpers import FIXTURES, HUGE, L, run_pv

from plainvoice.check import check_text
from plainvoice.segment import MAX_SPACE_RUN, MAX_UNIT, normalize, segment
from plainvoice.voice import PvError, Store

TOKEN = "q" * 300
URL = "https://example.com/" + "a" * 240
CODE = "`x`"
FENCE = "```\ncode\n```"
CONTEXTS = ("token", "url", "code", "fence")


def inside(kind, left, mid, right=None):
    """Put mid inside a long token, a long URL, a code span or a fence."""
    right = left if right is None else right
    if kind == "token":
        return "We pasted " + "q" * 150 + left + mid + right + "q" * 150 + " here."
    if kind == "url":
        return "See https://example.com/" + "a" * 120 + left + mid + right + "a" * 120 + " here."
    if kind == "code":
        return "Run `" + mid + "` here."
    return "Run this.\n\n```\n" + mid + "\n```"


def around(kind, before, after):
    """before + the context + after, joined the way the cell asks for."""
    ctx = {"token": TOKEN, "url": URL, "code": CODE}.get(kind)
    if kind == "fence":
        return (before + "\n\n" + FENCE + "\n\nEnd here." if before else "Start.\n\n" + FENCE + "\n\nIt broke" + after)
    return before + ctx + after


# Each floor code maps to the dials that turn it on at block, then the text for the trigger directly
# before the context, directly after it and inside it. Inside a long token the floor reads plain
# text, as it did before long tokens were masked. Inside a URL, a code span or a fence it reads
# nothing. A colon after a URL or a code span was never a colon dash.
FLOOR_GRID = {
    "F-DASH": ({}, "It broke \u2014 ", " \u2014 again.", ("\u2014", "a \u2014 b"),
               {"after": {}, "inside": {"token": True}}),
    "F-ATTR": ({}, "Generated with ChatGPT ", " was generated with ChatGPT.", ("\U0001F916", "\U0001F916"),
               {"after": {}, "inside": {"token": True, "url": True}}),
    "F-COMMA-AND": ({"floor": {"comma_before_and": "block"}}, "Milk, and ", ", and the tests passed.",
                    (",and,", "a, and b"), {"after": {}, "inside": {"token": True}}),
    "F-AND-NEG": ({"floor": {"and_negation": "block"}}, "It shipped and nothing broke ", " and nothing broke.",
                  ("-and-", "and never"), {"after": {}, "inside": {}}),
    "F-COLON-DASH": ({"floor": {"colon_as_dash": "block"}}, "There was one problem: the cache held ",
                     ": the cache expired.", (":", "x: the cache"),
                     {"after": {"url": False, "code": False}, "inside": {}}),
    "F-BANNED": ({"floor": {"banned_phrases": ["synergy"]}}, "The synergy of ", " synergy shows.",
                 (".synergy.", "synergy"), {"after": {}, "inside": {"token": True}}),
    "F-SPELL": ({"floor": {"spelling": "us"}, "severity": {"F-SPELL": "block"}}, "The colour of ",
                " colour changed.", (".colour.", "colour"), {"after": {}, "inside": {"token": True}}),
    "F-NUM": ({"floor": {"numerals": "words-under-ten"}, "severity": {"F-NUM": "block"}}, "We ran 3 ",
              " 3 times.", ("(3)", "3"), {"after": {}, "inside": {"token": True}}),
}


def _blocks(text, dials, code):
    return [f for f in check_text(text, dials=dials).findings if f["code"] == code and f["severity"] == "block"]


class FloorAroundMaskedSpans(unittest.TestCase):
    def test_every_floor_code_in_every_cell(self):
        for code, (dials, before, after, (tok_mid, other_mid), exceptions) in FLOOR_GRID.items():
            for kind in CONTEXTS:
                cells = {
                    "before": around(kind, before, ""),
                    "after": around(kind, "", after),
                    "inside": inside(kind, "", tok_mid if kind in ("token", "url") else other_mid, ""),
                }
                for pos, text in cells.items():
                    want = True if pos != "inside" else False
                    want = exceptions.get(pos, {}).get(kind, want)
                    with self.subTest(code=code, cell=pos, context=kind):
                        got = bool(_blocks(text, dials, code))
                        self.assertEqual(got, want, text[:80] + " ... " + text[-60:])

    def test_the_reported_cases_from_the_review(self):
        on = {"floor": {"comma_before_and": "block", "colon_as_dash": "block"}}
        for text, code in (("We pasted " + TOKEN + ", and the tests passed.", "F-COMMA-AND"),
                           ("We pasted " + TOKEN + ": the tests passed.", "F-COLON-DASH"),
                           ("See " + URL + ", and the tests passed.", "F-COMMA-AND")):
            with self.subTest(code=code, text=text[-40:]):
                self.assertTrue(_blocks(text, on, code))

    def test_the_mask_covers_the_token_and_not_its_punctuation(self):
        doc = segment("He said (" + TOKEN + "), then left.")
        a = doc.source.index("q")
        self.assertEqual(doc.masked[a - 1], "(")
        self.assertEqual(doc.masked[a + 300:a + 303], "), ")
        self.assertEqual(doc.floor[a:a + 300], TOKEN)

    def test_a_long_token_ending_in_a_period_ends_its_sentence(self):
        doc = segment("We pasted " + TOKEN + ". Then the build passed.")
        self.assertEqual(len(doc.units), 2)
        self.assertTrue(doc.units[0].text.endswith(TOKEN + "."))
        self.assertEqual(doc.units[1].text, "Then the build passed.")


class ColonList(unittest.TestCase):
    ON = {"floor": {"colon_as_dash": "block"}}

    def _blocked(self, text):
        return bool(_blocks(text, self.ON, "F-COLON-DASH"))

    def test_a_long_list_after_a_colon_is_read_on_the_whole_unit(self):
        items = ", ".join(["the %s cache" % w for w in ("first", "second", "third", "fourth", "fifth")] * 12)
        text = "We kept three: " + items + " and the last one."
        self.assertGreater(len(items), 400)
        self.assertFalse(self._blocked(text))

    def test_a_clause_after_a_colon_still_blocks_however_far_in(self):
        lead = "The parser reads every line and writes it out " * 12
        self.assertTrue(self._blocked(lead + "and then: the cache expired."))
        self.assertFalse(self._blocked(lead + "and keeps these: red, green, blue and gray."))

    def test_list_words_before_the_colon(self):
        for intro in ("as follows", "such as", "the steps", "for example", "e.g"):
            with self.subTest(intro=intro):
                self.assertFalse(self._blocked("We use it " + intro + ": the cache, the queue and the log."))
        self.assertTrue(self._blocked("We use it as a rule: the cache always wins."))


class Blanks(unittest.TestCase):
    def test_a_long_run_inside_a_line_reads_as_one_space(self):
        text = "Start of it" + " " * 8000 + "and the end."
        norm, _ = normalize(text)
        self.assertEqual(norm, "Start of it and the end.")
        res = check_text(text, dials={"floor": {"comma_before_and": "block"}})
        doc = res.doc
        self.assertEqual(doc.original, text)
        self.assertEqual(doc.to_orig(doc.source.index("and")), text.index("and"))

    def test_an_indent_keeps_its_first_run(self):
        norm, _ = normalize(" " * 5000 + "code here\nplain")
        self.assertEqual(norm, " " * MAX_SPACE_RUN + "code here\nplain")
        self.assertEqual([u.text for u in segment(" " * 5000 + "x = 1\n\nPlain words here.").units],
                         ["Plain words here."])

    def test_excerpts_and_offsets_are_the_file_s_own(self):
        for gap in (" " * 9000, "\t" * 9000, "\u00a0" * 9000):
            text = "It was late," + gap + "and the build \u2014 failed."
            for f in check_text(text, dials={"floor": {"comma_before_and": "block"}}).findings:
                with self.subTest(gap=repr(gap[0]), code=f["code"]):
                    self.assertIn(f["excerpt"], text)
                    self.assertEqual(text[f["start"]:f["end"]] in f["excerpt"], True)
            dash = [f for f in check_text(text).findings if f["code"] == "F-DASH"]
            self.assertEqual(text[dash[0]["start"]:dash[0]["end"]], "\u2014")

    def test_short_runs_are_left_alone(self):
        text = "Two  spaces and" + " " * MAX_SPACE_RUN + "two hundred."
        self.assertEqual(normalize(text)[0], text)


class ZeroWidth(unittest.TestCase):
    def test_joiners_inside_a_word_are_dropped(self):
        for zw in ("\u00ad", "\u2060", "\u200d", "\u200c", "\ufeff"):
            text = "We leverage a ro" + zw + "bust pipeline."
            with self.subTest(zw=hex(ord(zw))):
                found = [f for f in check_text(text).findings if f["code"] == "L-MACHINE"]
                self.assertTrue(found)
                self.assertTrue(all(f["excerpt"] in text for f in found))

    def test_a_zero_width_space_is_a_word_break(self):
        words = "\u200b".join(["the", "cache", "wants", "a", "warm", "start"] * 20)
        text = "In short " + words + "."
        self.assertEqual(normalize(text)[0], text.replace("\u200b", " "))
        self.assertTrue([f for f in check_text(text).findings if f["code"] == "P-ANIM"])
        self.assertNotIn("\ue000", segment(text).masked)


class Cjk(unittest.TestCase):
    def test_a_cjk_run_is_never_one_long_token(self):
        text = "We wrote " + "\u6f22\u5b57\u306e\u6587" * 100 + " here."
        doc = segment(text)
        self.assertNotIn("\ue000", doc.masked)
        self.assertEqual(doc.units[0].words, 3 + 400)

    def test_mixed_latin_and_cjk_split_at_each_character(self):
        doc = segment("abc\u6f22def \u5b57")
        self.assertEqual(doc.units[0].words, 4)


class TooLong(unittest.TestCase):
    def test_one_finding_and_the_floor_still_reads_it(self):
        text = "{} \u2014 {}".format(HUGE[:-1], HUGE)
        res = check_text(text)
        codes = sorted({f["code"] for f in res.findings})
        self.assertEqual(codes, ["F-DASH", "U-TOOLONG"])
        long_one = [f for f in res.findings if f["code"] == "U-TOOLONG"]
        self.assertEqual(len(long_one), 1)
        self.assertEqual(long_one[0]["severity"], "warn")
        self.assertIn("%d characters" % len(text), long_one[0]["message"])
        self.assertLess(len(long_one[0]["excerpt"]), 200)

    def test_prose_detectors_skip_it_and_read_the_rest(self):
        text = "It works. It scales. It ships.\n\n" + HUGE + "\n\nWe leverage a robust pipeline."
        codes = {f["code"] for f in check_text(text).findings}
        self.assertTrue({"R-RUN3", "L-MACHINE", "U-TOOLONG"} <= codes)
        self.assertGreater(len(HUGE), MAX_UNIT)


class CorpusUpkeep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "voice")
        self.store.init("Synthetic", summary="Plain.")
        self.env = {"PLAINVOICE_HOME": str(self.store.path)}

    def tearDown(self):
        self.tmp.cleanup()

    def _import(self):
        return self.store.import_source(FIXTURES / "voice_source_synth")

    def test_a_pair_own_side_is_corpus_once_and_names_its_pair(self):
        self._import()
        pairs = {p["id"]: p for p in self.store.pairs()}
        linked = [e for e in self.store.index() if e.get("from_pair")]
        self.assertTrue(linked)
        for e in linked:
            own = (self.store.corpus_dir / e["file"]).read_text(encoding="utf-8")
            self.assertEqual(pairs[e["from_pair"]]["own"], own)
        packs = self.store.corpus_for_packs()
        self.assertFalse(any(e.get("from_pair") for e in packs))
        self.assertEqual(len(packs) + len(linked), len(self.store.eligible_corpus()))
        # The own side still counts for metrics and habits.
        self.assertEqual(len(self.store.corpus_texts()), len(self.store.eligible_corpus()))
        self.assertEqual(self.store.validate()[0], [])

    def test_an_older_import_gets_the_link_on_the_next_run(self):
        self._import()
        idx = self.store.index()
        for e in idx:
            e.pop("from_pair", None)
        self.store.index_file.write_text(json.dumps(idx), encoding="utf-8")
        report = self._import()
        self.assertEqual(report["corpus"] + report["pairs"], 0)
        self.assertTrue(any(e.get("from_pair") for e in self.store.index()))

    def test_text_already_in_the_corpus_is_linked_and_not_added_twice(self):
        own = (FIXTURES / "voice_source_synth" / "pairs").glob("*.own.md")
        first = sorted(own)[0]
        self.store.corpus_add(first, "own-hand", "general")
        self._import()
        same = [e for e in self.store.index()
                if (self.store.corpus_dir / e["file"]).read_bytes() == first.read_bytes()]
        self.assertEqual(len(same), 1)
        self.assertTrue(same[0].get("from_pair"))

    def test_remove_moves_the_file_and_never_deletes_it(self):
        self._import()
        name = self.store.index()[0]["file"]
        data = (self.store.corpus_dir / name).read_bytes()
        moved = self.store.corpus_remove(name)
        self.assertEqual(moved, "corpus/removed/" + name)
        self.assertEqual((self.store.path / moved).read_bytes(), data)
        self.assertFalse((self.store.corpus_dir / name).exists())
        self.assertNotIn(name, [e["file"] for e in self.store.index()])
        self.assertEqual(self.store.validate()[0], [])
        # The same name again goes beside the first copy.
        (self.store.corpus_dir / "again.md").write_bytes(data)
        self.store.corpus_add(self.store.corpus_dir / "again.md", "own-hand", "general", name=name)
        (self.store.corpus_dir / "again.md").unlink()
        moved2 = self.store.corpus_remove(name)
        self.assertNotEqual(moved2, moved)
        self.assertTrue((self.store.path / moved).is_file() and (self.store.path / moved2).is_file())
        with self.assertRaises(PvError):
            self.store.corpus_remove("nothing-here.md")
        with self.assertRaises(PvError):
            self.store.corpus_remove("../voice.json")

    def test_cli_list_and_remove(self):
        self._import()
        r = run_pv("corpus", "list", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("own side of pair p0001", r.stdout)
        listed = json.loads(run_pv("corpus", "list", "--json", env=self.env).stdout)
        self.assertEqual([e["file"] for e in listed["files"]], [e["file"] for e in self.store.index()])
        name = listed["files"][0]["file"]
        r = run_pv("corpus", "remove", name, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("corpus/removed/" + name, r.stdout)
        self.assertTrue((self.store.corpus_dir / "removed" / name).is_file())
        r = run_pv("corpus", "remove", name, env=self.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not in the corpus index", r.stderr)
        self.assertEqual(run_pv("voice", "validate", env=self.env).returncode, 0)


class Smoke(unittest.TestCase):
    def test_plain_text_maps_to_itself(self):
        doc = segment(L)
        self.assertFalse(doc.normalized)
        self.assertEqual(doc.to_orig(5), 5)


if __name__ == "__main__":
    unittest.main()
