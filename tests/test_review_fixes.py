"""Fixes from the first cross-model review: the CLI boundary, file reading, segmentation,
store integrity, eval honesty and a few precision cases. All inputs are synthetic."""

import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from helpers import FIXTURES, HERMETIC_ENV, L, L2, SANDBOX, run_pv

from plainvoice import evalx
from plainvoice.check import check_text, default_dials
from plainvoice.segment import segment
from plainvoice.voice import Store


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {"PLAINVOICE_HOME": str(self.dir / "voice")}
        self.draft = self.dir / "draft.md"
        self.draft.write_text("We moved the parser into its own module last spring.\n", encoding="utf-8")

    def tearDown(self):
        for root, dirs, _ in os.walk(self.dir):
            for d in dirs:
                os.chmod(os.path.join(root, d), stat.S_IRWXU)
        os.chmod(self.dir, stat.S_IRWXU)
        self.tmp.cleanup()

    def pv(self, *args, code=0):
        r = run_pv(*args, env=self.env, cwd=self.dir)
        self.assertEqual(r.returncode, code, "pv %s\nstdout:\n%s\nstderr:\n%s" % (" ".join(map(str, args)),
                                                                                r.stdout, r.stderr))
        return r

    def one_line_error(self, r):
        lines = [x for x in r.stderr.splitlines() if x.strip()]
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertTrue(lines[0].startswith("pv: "), r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return lines[0]

    def init(self):
        self.pv("voice", "init", "--name", "Synthetic", "--summary", "Plain.")
        return Store(self.dir / "voice")


class Hermetic(unittest.TestCase):
    def test_every_location_points_into_the_sandbox(self):
        for key, value in HERMETIC_ENV.items():
            self.assertEqual(os.environ[key], value)
            self.assertTrue(value.startswith(str(SANDBOX)), key)
        self.assertNotIn("CLAUDE_PROJECT_DIR", os.environ)
        r = run_pv("voice", "path")
        self.assertEqual(r.stdout.strip(), HERMETIC_ENV["PLAINVOICE_HOME"])


class Boundary(Base):
    def test_a_directory_passed_as_a_file(self):
        line = self.one_line_error(self.pv("check", self.dir, code=2))
        self.assertIn("is a directory", line)

    def test_a_missing_file(self):
        self.assertIn("no such file", self.one_line_error(self.pv("check", self.dir / "nope.md", code=2)))
        self.assertIn("no such file", self.one_line_error(self.pv("segment", self.dir / "nope.md", code=2)))

    def test_unknown_only_code(self):
        line = self.one_line_error(self.pv("check", self.draft, "--only", "R-,X-NOPE", code=2))
        self.assertIn("X-NOPE", line)
        self.pv("check", self.draft, "--only", "R-,L-MACHINE")

    def test_corrupt_rules_json(self):
        s = self.init()
        s.rules_file.write_text('[{"id": ', encoding="utf-8")
        for args in (("check", self.draft), ("rule", "list"), ("voice", "show")):
            with self.subTest(args=args):
                line = self.one_line_error(self.pv(*args, code=2))
                self.assertIn("rules.json", line)

    def test_corrupt_dials_json(self):
        s = self.init()
        s.dials_file.write_text("{oops", encoding="utf-8")
        for args in (("check", self.draft), ("dials", "show")):
            with self.subTest(args=args):
                self.assertIn("dials.json", self.one_line_error(self.pv(*args, code=2)))

    def test_floor_null(self):
        s = self.init()
        s.dials_file.write_text('{"schema": "plainvoice.dials.v1", "floor": null}', encoding="utf-8")
        line = self.one_line_error(self.pv("check", self.draft, code=2))
        self.assertIn("invalid", line)
        self.assertIn("floor", line)
        r = self.pv("voice", "validate", code=1)
        self.assertIn("section floor must be an object", r.stdout)

    def test_unwritable_directory(self):
        s = self.init()
        other = self.dir / "other.md"
        other.write_text("A different line for the corpus.\n", encoding="utf-8")
        os.chmod(s.corpus_dir, stat.S_IRUSR | stat.S_IXUSR)
        try:
            if os.access(s.corpus_dir, os.W_OK):
                self.skipTest("running as a user that ignores directory permissions")
            line = self.one_line_error(self.pv("corpus", "add", other, "--provenance", "own-hand",
                                               "--register", "notes", code=2))
            self.assertIn("permission denied", line)
        finally:
            os.chmod(s.corpus_dir, stat.S_IRWXU)
        self.assertEqual([e["file"] for e in s.index()], [])

    def test_check_names_an_invalid_store(self):
        s = self.init()
        s.rules_file.write_text("[{}]", encoding="utf-8")
        line = self.one_line_error(self.pv("check", self.draft, code=2))
        self.assertIn("is invalid", line)
        self.assertIn("pv voice validate", line)

    def test_exit_1_only_for_a_block(self):
        self.pv("check", FIXTURES / "bad_draft.md", code=1)
        self.pv("check", FIXTURES / "clean_draft.md", code=0)


class BytesOnDisk(Base):
    def test_crlf_and_bom_keep_excerpts_literal_and_hash_the_file(self):
        body = "# Notes\r\n\r\nIt works. It scales. It ships.\r\n\r\n" + L + "\r\n"
        raw = b"\xef\xbb\xbf" + body.encode("utf-8")
        p = self.dir / "crlf.md"
        p.write_bytes(raw)
        r = self.pv("check", p, "--json", code=1)
        data = json.loads(r.stdout)
        self.assertEqual(data["draft_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertTrue(data["findings"])
        for f in data["findings"]:
            self.assertIn(f["excerpt"].encode("utf-8"), raw)
            # Offsets count characters of the text after the BOM, CRLF included.
            self.assertIn(body[f["start"]:f["end"]], f["excerpt"])
        run3 = [f for f in data["findings"] if f["code"] == "R-RUN3"][0]
        self.assertEqual(run3["line"], 3)

    def test_unclosed_fence_warns_on_stderr(self):
        p = self.dir / "fence.md"
        p.write_text("Some text before the code.\n\n```\nprint(1)\n", encoding="utf-8")
        r = self.pv("check", p)
        self.assertIn("unclosed code fence opened on line 3", r.stderr)


class TextOutput(Base):
    def test_counts_end_the_output_and_the_voice_line_sits_above(self):
        r = self.pv("check", FIXTURES / "clean_draft.md")
        tail = r.stdout.rstrip().splitlines()[-5:]
        self.assertTrue(tail[0].startswith("voice "))
        self.assertTrue(tail[-1].endswith("units read"))


class Segmenter(unittest.TestCase):
    def texts(self, src, kind=None):
        return [u.text for u in segment(src).units if kind is None or u.kind == kind]

    def test_lowercase_names_open_a_sentence(self):
        self.assertEqual(self.texts("We pinned the lockfile. npm installs the same tree. iOS needs its own build."),
                         ["We pinned the lockfile.", "npm installs the same tree.", "iOS needs its own build."])
        self.assertEqual(self.texts("Install `ripgrep` first. ripgrep reads ignore files."),
                         ["Install `ripgrep` first.", "ripgrep reads ignore files."])
        self.assertEqual(len(self.texts("It failed. then we retried it.")), 1)

    def test_times_before_a_capital_end_a_sentence(self):
        self.assertEqual(self.texts("The job starts at 6 a.m. Nobody watches it. It ends by 7 p.m. sharp."),
                         ["The job starts at 6 a.m.", "Nobody watches it.", "It ends by 7 p.m. sharp."])

    def test_mount_and_saint_do_not_split(self):
        self.assertEqual(len(self.texts("We camped below Mt. Blanc for a week. The shop is on St. Anne Road.")), 2)

    def test_table_cells_are_units(self):
        self.assertEqual(self.texts("| Tool | Job |\n|---|---|\n| pv | Checks drafts. |\n", "table-cell"),
                         ["Tool", "Job", "pv", "Checks drafts."])

    def test_square_brackets_stay_with_their_sentence(self):
        self.assertEqual(len(self.texts("The log said [retry later. It never did.] and stopped.")), 1)

    def test_html_block_content_is_skipped(self):
        src = "<div class=\"note\">\nInside the div. Still inside.\n</div>\n\nOutside it."
        self.assertEqual(self.texts(src), ["Outside it."])
        src = "<pre>\nraw text. More raw.\n\nstill raw\n</pre>\n\nAfter."
        self.assertEqual(self.texts(src), ["After."])

    def test_unclosed_fence_is_a_warning(self):
        doc = segment("Text.\n\n```\ncode\n")
        self.assertEqual(len(doc.warnings), 1)
        self.assertEqual(segment("Text.\n\n```\ncode\n```\n").warnings, [])


class StoreIntegrity(Base):
    def test_corpus_edit_in_place_is_reported(self):
        s = self.init()
        src = self.dir / "own.md"
        src.write_text("I wrote this on a Sunday.\n", encoding="utf-8")
        self.pv("corpus", "add", src, "--provenance", "own-hand", "--register", "notes")
        entry = s.index()[0]
        self.assertEqual(entry["sha256"], hashlib.sha256(src.read_bytes()).hexdigest())
        self.assertNotIn("edited in place", self.pv("voice", "validate").stdout)
        (s.corpus_dir / entry["file"]).write_text("I rewrote this later.\n", encoding="utf-8")
        self.assertIn("edited in place", self.pv("voice", "validate").stdout)

    def test_external_command_default(self):
        self.assertEqual(default_dials()["external"]["command"], ["grok"])


class EvalHonesty(Base):
    def setUp(self):
        super().setUp()
        self.store = self.init()

    def test_import_captures_are_retrospective(self):
        self.pv("voice", "import-source", FIXTURES / "voice_source_synth")
        self.pv("teach", "add", "--text", "The cache wants a warm start.", "--label", "anim")
        rep = evalx.report(self.store)
        self.assertEqual(rep["prospective"]["(all)"]["n"], 1)
        self.assertGreater(rep["retrospective"]["(all)"]["n"], 0)
        out = evalx.render(rep)
        self.assertIn("retrospective (computed at import):", out)
        self.assertIn("caught beyond R-SHORT", out.split("2. Held-out")[0])
        self.assertIn("   no audit data yet", out)

    def test_section_3_shows_warns_before_habits(self):
        p = self.dir / "a.md"
        p.write_text("Moreover, the shed roof leaked again in March after the storm.\n", encoding="utf-8")
        self.store.corpus_add(p, "own-hand", "notes")
        out = evalx.render(evalx.report(self.store))
        self.assertRegex(out, r"warns: \d+ \([\d.]+ per 1000 words; \d+ before habits\)")

    def test_reader_document_filler_matches_the_planted_shape(self):
        long_lines = [L, L2] * 12
        p = self.dir / "own.md"
        p.write_text("\n\n".join(" ".join(long_lines[i:i + 3]) for i in range(0, 24, 3)) + "\n\n"
                     + "\n\n".join("Short one %d. Another short %d. A third one %d." % (i, i, i) for i in range(40))
                     + "\n",
                     encoding="utf-8")
        self.store.corpus_add(p, "own-hand", "notes")
        for k in range(4):
            self.store.teach_add("It broke on day %d. We fixed it the same night. Nobody noticed." % k,
                                 rewrite="It broke on day %d and we fixed it that night." % k, labels=["run"])
            self.store.teach_add("It scales on day %d." % k, labels=["button"])
        doc, key = evalx.reader_doc(self.store, seed=3)
        sh = key["shape"]
        self.assertLessEqual(abs(sh["planted_mean_sentences"] - sh["corpus_mean_sentences"]), 0.6)
        self.assertLessEqual(abs(sh["planted_mean_words"] - sh["corpus_mean_words"]), 6)
        refs = [i["ref"] for i in key["items"] if i["kind"] == "corpus"]
        self.assertEqual(len(refs), len(set(refs)))


class PrecisionCases(unittest.TestCase):
    def codes(self, text):
        return [(f["code"], f["severity"]) for f in check_text(text).findings]

    def test_the_real_cause_is_not_machine_prose(self):
        self.assertNotIn("L-MACHINE", [c for c, _ in self.codes("The real cause of the outage was a full disk.")])
        self.assertIn("L-MACHINE", [c for c, _ in self.codes("The real problem was never the disk.")])

    def test_the_short_answer_stays(self):
        self.assertIn(("L-MACHINE", "warn"), self.codes("The short answer is that we never measured it."))

    def test_a_form_that_asks_stays_a_candidate(self):
        self.assertIn(("P-ANIM", "candidate"), self.codes("The form asked for a phone number we never call."))


class CalibrationFalseAlarms(unittest.TestCase):
    """Three findings on an author's own corpus that were no defects, each beside the real case that stays."""

    def only(self, text, code):
        return [f for f in check_text(text, dials={"floor": {"colon_as_dash": "warn"}}).findings if f["code"] == code]

    def test_a_count_and_a_plural_noun_announce_a_list(self):
        self.assertEqual(self.only("The sorter considers three operations: swapping one card with another, "
                                   "adding a card or removing a card.", "F-COLON-DASH"), [])
        self.assertEqual(self.only("The script takes the following arguments: the path to the folder that "
                                   "holds the drafts or nothing at all.", "F-COLON-DASH"), [])
        self.assertEqual(len(self.only("The result was clear: nobody had read the manual before the release "
                                       "went out that week.", "F-COLON-DASH")), 1)

    def test_a_word_and_a_number_are_a_label(self):
        self.assertEqual(self.only("Step 2: lo -> hi", "F-COLON-DASH"), [])
        self.assertEqual(self.only("Figure 12: the stones on the shelf above the sink", "F-COLON-DASH"), [])

    def test_an_infinitive_after_a_dummy_it_has_no_thing_as_subject(self):
        self.assertEqual(self.only("It is important to understand how the cache works before you change the "
                                   "timeout on the gateway.", "P-ANIM"), [])
        self.assertEqual(self.only("It's really hard to know which stone a dull chisel needs first.", "P-ANIM"), [])
        self.assertEqual(len(self.only("The cache wants to understand every request that reaches it on a busy "
                                       "morning.", "P-ANIM")), 1)

    def test_a_relative_that_is_no_determiner(self):
        self.assertEqual(self.only("I do not see the point of having tests that only their author can use on a "
                                   "normal working day.", "T-ZEROREL"), [])
        self.assertEqual(len(self.only("I keep that tool we built last winter in the drawer next to the sink.",
                                       "T-ZEROREL")), 1)


if __name__ == "__main__":
    unittest.main()
