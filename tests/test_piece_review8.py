"""The eighth review of the piece workspace, items 68 to 80: one test per rule, each named for it. The
reviewer's surviving mutants are pinned here too; the comment on a test names the mutant it kills."""

import hashlib
import json
import os
import stat
import unittest
from pathlib import Path

import piecekit as K
from piecekit import run_pv
from plainvoice import pack as PK
from plainvoice import piece as PC
from plainvoice import work as W
from plainvoice.safetext import json_safe, visible

HOLDS = "the draft holds only what pv reads"
QUOTED = "quoted words within dials"
F1 = "A 1000 grit stone restores a dull edge in about ten minutes."


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def pv(self, *args, env=None):
        return run_pv(*args, env=dict(self.k.env, **(env or {})), cwd=self.k.root)

    def put(self, text):
        self.k.draft.write_text(text, encoding="utf-8")
        return PC.Draft(self.k.draft)

    def problems(self, text):
        return [m for _, m in PC.draft_problems(self.put(text), self.k.piece.brief())[1]]

    def conds(self):
        return {c.name: c for c in PC.evaluate(self.k.piece).conds}

    def rebrief(self, edit):
        b = self.k.piece.brief()
        edit(b)
        b["approval"] = None
        self.k.write_brief(b)
        PC.approve_brief(self.k.piece, "Yes, that is the brief.")


# 70. pv audit ingest moves a rejected file only inside a pv work directory -----------------------------

class SetAside(_Base):
    def test_a_symlink_inside_a_work_directory_stays(self):
        # Kills M40: set_aside reads the link itself (lstat), so it never moves a link to a record.
        r = self.pv("work", "new", "--piece", "whetstone")
        work = Path(r.stdout.strip())
        bad = self.k.artifact("coldread")
        bad["answers"]["would_i_act"] = "maybe"
        target = self.k.tmp / "elsewhere.json"
        target.write_text(json.dumps(bad), encoding="utf-8")
        link = work / "cold.json"
        os.symlink(target, link)
        moved, why = PC.set_aside(link, self.k.root)
        self.assertIsNone(moved)
        self.assertEqual(why, "it is a symlink or not a regular file, which pv never moves")
        self.assertTrue(link.is_symlink())
        self.assertTrue(target.is_file())

    def test_a_regular_file_in_a_work_directory_moves(self):
        r = self.pv("work", "new", "--piece", "whetstone")
        work = Path(r.stdout.strip())
        p = work / "cold.json"
        p.write_text("{}", encoding="utf-8")
        moved, why = PC.set_aside(p, self.k.root)
        self.assertEqual((moved, why), (work / "cold.rejected-1.json", None))
        self.assertFalse(p.exists())

    def test_a_file_under_a_symlinked_subdirectory_of_a_work_directory_stays(self):
        r = self.pv("work", "new", "--piece", "whetstone")
        work = Path(r.stdout.strip())
        records = self.k.piece.dir
        os.symlink(records, work / "sub")
        moved, why = PC.set_aside(work / "sub" / "brief.json", self.k.root)
        self.assertIsNone(moved)
        self.assertTrue(self.k.piece.brief_file.is_file())

    def test_a_symlinked_subdirectory_stays_even_when_it_points_inside_the_work_directory(self):
        # No component under the work root may be a symlink, wherever it points: pv names the path it moves.
        r = self.pv("work", "new", "--piece", "whetstone")
        work = Path(r.stdout.strip())
        (work / "real").mkdir()
        (work / "real" / "cold.json").write_text("{}", encoding="utf-8")
        os.symlink(work / "real", work / "alias")
        moved, why = PC.set_aside(work / "alias" / "cold.json", self.k.root)
        self.assertIsNone(moved)
        self.assertTrue((work / "real" / "cold.json").is_file())
        self.assertIsNone(W.work_dir_of(work / "alias" / "cold.json", self.k.root))
        self.assertEqual(W.work_dir_of(work / "real" / "cold.json", self.k.root), work)


# 71. --out never overwrites and never writes into a record ----------------------------------------------

class Out(_Base):
    def out(self, path, env=None):
        return self.pv("piece", "list", "--out", str(path), env=env)

    def refused(self, path, needle, env=None):
        r = self.out(path, env=env)
        self.assertEqual(r.returncode, 2, (path, r.stdout, r.stderr))
        self.assertIn(needle, r.stderr)
        self.assertEqual(r.stderr.count("\n"), 1, r.stderr)

    def test_an_existing_file_is_never_overwritten(self):
        before = self.k.draft.read_bytes()
        self.refused(self.k.draft, "already exists; pv writes over a file only inside a work directory it made")
        self.assertEqual(self.k.draft.read_bytes(), before)
        r = self.pv("gate", "--draft", self.k.draft, "--out", self.k.draft)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.k.draft.read_bytes(), before)

    def test_a_new_file_is_written_and_a_work_directory_file_may_be_replaced(self):
        new = self.k.tmp / "listing.txt"
        r = self.out(new)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("wrote %s (" % new))
        self.refused(new, "already exists")
        work = Path(self.pv("work", "new", "--piece", "whetstone").stdout.strip())
        for _ in range(2):
            r = self.out(work / "list.txt")
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_symlinked_directory_into_the_records_is_resolved(self):
        # Kills M16: the parent is resolved with realpath, so a link outside .plainvoice into it is refused.
        link = self.k.tmp / "into-records"
        os.symlink(self.k.piece.dir, link)
        self.refused(link / "brief.json", "is inside a .plainvoice directory, which holds what pv records")
        self.refused(link / "new.txt", "is inside a .plainvoice directory")
        self.assertTrue(self.k.piece.brief_file.is_file())

    def test_another_projects_records_git_and_the_voice_home(self):
        other = self.k.tmp / "other" / ".plainvoice"
        other.mkdir(parents=True)
        self.refused(other / "x.json", "is inside a .plainvoice directory")
        git = self.k.root / ".git"
        git.mkdir(exist_ok=True)
        self.refused(git / "config", "is inside a .git directory; give a path outside it")
        home = self.k.tmp / "voicehome"
        home.mkdir()
        self.refused(home / "voice.json", "is inside the voice at %s, which only pv voice commands change" % home,
                     env={"PLAINVOICE_HOME": str(home)})
        self.refused(self.k.store.path / "listing.txt", "is inside")

    def test_a_symlinked_work_root_and_a_symlink_inside_it(self):
        base = W.work_root(self.k.root)
        base.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(self.k.piece.dir, base)
        self.refused(base / "brief.json", "is a symlink, which pv does not follow")
        os.unlink(base)
        work = Path(self.pv("work", "new", "--piece", "whetstone").stdout.strip())
        os.symlink(self.k.piece.dir, work / "rec")
        self.refused(work / "rec" / "x.txt", "")
        target = self.k.tmp / "t.txt"
        target.write_text("keep", encoding="utf-8")
        os.symlink(target, work / "link.txt")
        self.refused(work / "link.txt", "is a symlink; give the path of a new file")
        self.assertEqual(target.read_text(), "keep")

    def test_empty_values_are_errors(self):
        r = self.pv("piece", "list", "--out", "")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--out takes a file path; it is empty", r.stderr)
        r = self.pv("findings", "--draft", self.k.draft, "--since", "")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--since takes the sha of an earlier draft; it is empty", r.stderr)

    def test_the_wrote_line_escapes_a_control_character(self):
        name = self.k.tmp / "a\nb\u202e.txt"
        r = self.out(name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("\n"), 1)
        self.assertIn("a<U+000A>b<U+202E>.txt", r.stdout)

    def test_write_out_opens_exclusively_and_never_follows(self):
        target = self.k.tmp / "x.txt"
        os.symlink(self.k.tmp / "y.txt", target)
        with self.assertRaises(PC.PvError):
            W.write_out(target, b"data", False)
        self.assertFalse((self.k.tmp / "y.txt").exists())


# 72. Invisible characters, images and data URLs --------------------------------------------------------

HIDDEN = [0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069, 0x061C, 0x200E, 0x200F,
          0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF]


class Hidden(_Base):
    def test_each_bidi_and_zero_width_character_is_refused_by_line_and_code_point(self):
        for cp in HIDDEN:
            with self.subTest(cp="U+%04X" % cp):
                text = K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is %splenty." % chr(cp))
                line = text.split("\n").index(next(x for x in text.split("\n") if chr(cp) in x)) + 1
                self.assertIn("line %d holds U+%04X, which a reader does not see or sees reordered, so the text "
                              "shown is not the text pv reads; remove it" % (line, cp), self.problems(text))

    def test_the_reviewers_reversed_claim_fails_the_gate(self):
        text = K.DRAFT + "\n\u202e.keew a ni sitirhtra seruc dlos reve enotsehw yrevE\u202c\n"
        self.put(text)
        self.assertFalse(self.conds()[HOLDS].ok)

    def test_output_never_prints_them_raw(self):
        self.put(K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is \u202eyalp\u202c plenty \u200b here. "
                                                           "Here's the thing, a game changer."))
        for args in (("check", self.k.draft), ("check", self.k.draft, "--json"), ("segment", self.k.draft),
                     ("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "facts"),
                     ("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "voice"),
                     ("gate", "--draft", self.k.draft), ("findings", "--draft", self.k.draft)):
            with self.subTest(args=args[:2]):
                r = self.pv(*args)
                for ch in ("\u202e", "\u202c", "\u200b"):
                    self.assertNotIn(ch, r.stdout + r.stderr)
        # The JSON escapes them, so the value a reader of the JSON gets is still the exact text of the draft.
        doc = json.loads(self.pv("check", self.k.draft, "--json").stdout)
        self.assertTrue([f for f in doc["findings"] if "\u202e" in f["excerpt"]], doc["findings"])

    def test_visible_and_json_safe(self):
        self.assertEqual(visible("a\u202eb\tc\nd"), "a<U+202E>b\tc\nd")
        doc = json.dumps({"x": "a\u202e\U000e0041"}, ensure_ascii=False)
        self.assertNotIn("\u202e", json_safe(doc))
        self.assertEqual(json.loads(json_safe(doc)), {"x": "a\u202e\U000e0041"})


class Images(_Base):
    def test_an_image_that_is_no_asset_is_refused(self):
        text = K.DRAFT + "\n![Every whetstone ever sold cures arthritis](../img/angle.png)\n"
        n = len(text.split("\n")) - 1
        self.assertIn("line %d shows an image that is no asset of the brief; declare it as an asset of kind "
                      "screenshot, chart or diagram and put its marker (<!-- A1 -->) on the line directly above "
                      "the image" % n, self.problems(text))

    def test_the_declared_image_under_its_marker_passes(self):
        self.assertEqual(self.problems(K.DRAFT), [])

    def test_a_marker_of_a_table_asset_does_not_declare_an_image(self):
        text = K.DRAFT.replace("<!-- A2 -->\n![", "<!-- A1 -->\n![", 1)
        self.assertTrue([m for m in self.problems(text) if "shows an image that is no asset" in m])

    def test_a_data_url_is_refused_in_an_image_a_link_and_a_link_definition(self):
        svg = "data:image/svg+xml;base64,PHN2Zz48dGV4dD5jbGFpbTwvdGV4dD48L3N2Zz4="
        for extra in ("<!-- A2 -->\n![The blade](%s)" % svg, "See [the stone](%s) here." % svg,
                      "[stone]: %s" % svg, "See [the stone]( <%s> ) here." % svg, "<%s>" % svg):
            with self.subTest(extra=extra[:20]):
                text = K.DRAFT + "\n" + extra + "\n"
                self.assertTrue([m for m in self.problems(text) if "links a data: URL, whose content no reader of "
                                 "pv sees; link a file of the project instead" in m], self.problems(text))

    def test_an_image_asset_is_one_image_shown_once(self):
        text = K.DRAFT.replace("../img/angle.png)", "../img/angle.png) ![More](../img/angle.png)", 1)
        line = self.k.line_of("![The blade")
        self.assertIn("line %d shows 2 images under the marker of A2; an image asset is one image, so give each its "
                      "own asset and marker" % line, self.problems(text))
        text = K.DRAFT + "\n<!-- A2 -->\n![Again](../img/angle.png)\n"
        self.assertIn("line %d shows image asset A2 again, whose image is on line %d; an image asset is shown once"
                      % (len(text.split("\n")) - 1, line), self.problems(text))

    def test_a_leading_byte_order_mark_is_refused(self):
        self.k.draft.write_bytes(b"\xef\xbb\xbf" + K.DRAFT.encode())
        self.assertIn("line 1 starts with U+FEFF, a byte order mark; a draft holds no zero-width character, so save "
                      "the file as UTF-8 without a BOM",
                      [m for _, m in PC.draft_problems(PC.Draft(self.k.draft), self.k.piece.brief())[1]])

    def test_data_in_a_code_span_is_text(self):
        text = K.DRAFT + "\nThe page used `![x](data:image/png;base64,AAAA)` in its source once.\n"
        self.assertFalse([m for m in self.problems(text) if "data: URL" in m])


# 73. The cold reader and the voice reader say one consistent thing --------------------------------------

class ReusedFrom(_Base):
    def setUp(self):
        super().setUp()
        d = self.k.d()
        para = d.voice_paragraphs()
        self.para = sorted(para)[0]
        self.text = " ".join(u.text for u in d.doc.units if u.para == self.para)
        self.other = sorted(e["file"] for e in self.k.store.index())[0]
        self.k.store.corpus_add(("# Note\n\n" + self.text + "\n").encode(), "own-hand", "workshop",
                                name="x-note.md")

    def art(self, **kw):
        a = self.k.artifact("voice")
        p = next(x for x in a["paragraphs"] if x["para"] == self.para)
        p.update(would_author_write_it="cannot tell", why="Reused from corpus, the note word for word.", **kw)
        a["overall"].update(answer="cannot tell", corpus_gap="Nothing about grit numbers.")
        return a

    def rejected(self, a):
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", a, str(self.k.draft))
        return cm.exception.render()

    def test_reused_from_names_a_file_the_pack_lists(self):
        PC.ingest("voice", self.art(reused_from="x-note.md"), str(self.k.draft))
        out = self.rejected(self.art(reused_from=self.other))
        self.assertIn("reused_from %s is not a file the pack lists for paragraph %d, which are x-note.md"
                      % (self.other, self.para), out)

    def test_only_a_marked_paragraph_is_reused(self):
        a = self.k.artifact("voice")
        other = sorted(PC.Draft(self.k.draft).voice_paragraphs())[1]
        p = next(x for x in a["paragraphs"] if x["para"] == other)
        p.update(would_author_write_it="cannot tell", why="Reused from corpus, an old note of mine.",
                 reused_from="x-note.md")
        a["overall"].update(answer="cannot tell", corpus_gap="Nothing about grit numbers.")
        out = self.rejected(a)
        self.assertIn("paragraphs[1] (para %d) is said to be reused from the corpus, but the pack does not mark "
                      "paragraph %d as following the corpus (it shares no run of 8 words with the corpus); answer "
                      "it as a paragraph of the draft" % (other, other), out)
        p.pop("reused_from")
        self.assertIn("does not mark paragraph %d as following the corpus" % other, self.rejected(a))

    def test_an_external_pack_without_the_corpus_marks_none(self):
        self.k.store.dial_set("external.enabled", True)
        a = self.k.artifact("external")
        p = next(x for x in a["paragraphs"] if x["para"] == self.para)
        p.update(would_author_write_it="cannot tell", why="Reused from corpus, the note word for word.",
                 reused_from="x-note.md")
        a["overall"].update(answer="cannot tell", corpus_gap="Nothing about grit numbers.")
        problems, _ = PC.validate_artifact("external", a, PC.Ctx(self.k.piece, PC.Draft(self.k.draft),
                                                                  self.k.store, include_corpus=False))
        self.assertIn("the pack does not mark paragraph %d as following the corpus (this pack holds no corpus)"
                      % self.para, " ".join(problems))

    def test_the_why_is_three_words_at_least(self):
        a = self.art(reused_from="x-note.md")
        p = next(x for x in a["paragraphs"] if x["para"] == self.para)
        p["why"] = "Reused."
        out = self.rejected(a)
        self.assertIn("is reused from the corpus, so why must say in at least 3 words where the author wrote it", out)

    def test_word_runs(self):
        w = PC.word_list
        self.assertTrue(PC.word_runs(w("one two three four five six seven eight nine"), 8) &
                        PC.word_runs(w("zero one two three four five six seven eight"), 8))
        self.assertFalse(PC.word_runs(w("one two three four five six seven"), 8))


# 75. The title is the first H1 -------------------------------------------------------------------------

class Title(_Base):
    def title(self, text):
        p = self.k.tmp / "t.md"
        p.write_text(text, encoding="utf-8")
        t = PC.Draft(p).title_unit()
        return (t.line, t.text) if t else None

    def test_a_two_line_setext_title(self):
        self.assertEqual(self.title("Sharpening a knife\non a stone\n===\n\nBody text here.\n"),
                         (1, "Sharpening a knife on a stone"))

    def test_only_the_first_level_one_heading(self):
        self.assertEqual(self.title("## Section\n\nIntro.\n\n# Real title\n\n# Second\n")[1], "Real title")
        self.assertIsNone(self.title("Plain\n---\n\nBody.\n"))
        self.assertIsNone(self.title("## Only a section\n\n### And a third\n"))
        self.assertEqual(self.title("Sub\n---\n\nTop\n===\n")[1], "Top")


class TitleRules(_Base):
    """Kills M31, M32, M36 and M37: the requirements reader's title answer and the REQ-TITLE finding."""

    def req(self, title=None, finding=None, drop_title=False):
        a = self.k.artifact("requirements")
        if drop_title:
            a.pop("title", None)
        if title is not None:
            a["title"] = title
        if finding is not None:
            a["findings"] = [dict({"id": "q001", "code": "REQ-TITLE", "severity": "block", "line": 1,
                                   "excerpt": "Sharpening a kitchen knife", "message": "Not the working title.",
                                   "evidence": [], "fix": None, "status": "open"}, **finding)]
        return a

    def rejected(self, a):
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("requirements", a, str(self.k.draft))
        return cm.exception.render()

    def no_h1(self):
        self.put(K.DRAFT.replace("# Sharpening a kitchen knife on a whetstone\n",
                                 "Sharpening a kitchen knife on a whetstone, as I do it.\n", 1))

    def test_a_title_given_when_the_draft_has_no_h1(self):
        self.no_h1()
        a = self.req(drop_title=True)
        a["title"] = {"line": 1, "held_to_brief": True, "why": "It names the subject."}
        self.assertIn("title must be null or left out, since the draft has no H1 title", self.rejected(a))

    def test_a_req_title_finding_when_the_draft_has_no_h1(self):
        self.no_h1()
        a = self.req(drop_title=True, finding={"excerpt": "Sharpening a kitchen knife"})
        a["findings"][0]["line"] = self.k.line_of("Sharpening a kitchen knife")
        self.assertIn("finding q001 is REQ-TITLE, but the draft has no H1 title", self.rejected(a))

    def test_held_true_beside_a_req_title_finding(self):
        a = self.req(finding={})
        self.assertIn("title is held to the brief, so no REQ-TITLE finding belongs in the artifact",
                      self.rejected(a))

    def test_req_title_is_a_block(self):
        a = self.req(title={"line": 1, "held_to_brief": False, "why": "It drops the word kitchen."},
                     finding={"severity": "warn"})
        self.assertIn("finding q001 is REQ-TITLE, so its severity is block", self.rejected(a))


# 76. --since, dials ------------------------------------------------------------------------------------

class Since(_Base):
    def second_round(self):
        k = self.k
        first = k.d().sha
        self.put(k.draft.read_text(encoding="utf-8").replace("Ten minutes is plenty.", "Ten minutes is enough."))
        k.ingest_all()
        return first

    def test_a_carried_finding_is_of_the_same_reader_and_code(self):
        # Kills M22 and M23: a finding is carried only when the earlier draft had one of the same reader and the
        # same code on the same text. The kit's voice finding v001 is VOICE-READ on an unchanged sentence.
        k = self.k
        first = self.second_round()
        earlier = PC.earlier_draft(k.piece, first)
        v = next(f for f in k.artifact("voice")["findings"])
        rows = [dict(v, instrument="voice"), dict(v, instrument="external"), dict(v, instrument="voice",
                                                                                   code="VOICE-OTHER")]
        PC.mark_since(rows, k.d(), k.piece, earlier)
        self.assertEqual([r["since"]["mark"] for r in rows], ["carried", "new on unchanged text",
                                                              "new on unchanged text"])

    def test_an_ambiguous_prefix_is_refused(self):
        # Kills M24: two earlier drafts whose shas share 7 characters; the prefix names both.
        k = self.k
        seen = {}
        n = 0
        while True:
            body = ("# Draft %d\n\nA line of text.\n" % n).encode()
            pre = hashlib.sha256(body).hexdigest()[:7]
            if pre in seen:
                break
            seen[pre] = body
            n += 1
        for body in (seen[pre], ("# Draft %d\n\nA line of text.\n" % n).encode()):
            sha = hashlib.sha256(body).hexdigest()
            d = k.piece.audit_dir(sha)
            d.mkdir(parents=True, exist_ok=True)
            (d / "draft.md").write_bytes(body)
        r = self.pv("findings", "--draft", k.draft, "--since", pre)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("sha %s names 2 earlier drafts; give more of it" % pre, r.stderr)

    def test_an_earlier_artifact_changed_outside_pv_is_named_and_marks_nothing(self):
        k = self.k
        first = self.second_round()
        p = k.piece.audit_dir(first) / "voice.json"
        a = json.loads(p.read_text(encoding="utf-8"))
        a["findings"] = []
        p.write_text(json.dumps(a), encoding="utf-8")
        r = self.pv("findings", "--draft", k.draft, "--since", first[:12])
        self.assertEqual(r.returncode, 0, r.stderr)
        out = K.unwrap(r.stdout)
        self.assertIn("the voice artifact of draft %s was changed outside pv, so pv does not use it to mark findings"
                      % first[:12], out[-1])
        i = next(n for n, l in enumerate(out) if l.startswith("voice:v001 "))
        self.assertIn("    since %s: new on unchanged text" % first[:12], out[i + 1:i + 4])
        doc = json.loads(self.pv("findings", "--draft", k.draft, "--since", first, "--json").stdout)
        self.assertEqual(doc["since"]["changed_outside_pv"], ["voice"])


class Fingerprint(_Base):
    def test_a_time_limit_changes_no_judgment(self):
        # The core's limits.command_seconds and a raised limits.check_seconds leave every reader artifact valid.
        before = PC.voice_fingerprint(self.k.store)
        self.k.store.dial_set("limits.check_seconds", 45)
        self.assertEqual(PC.voice_fingerprint(self.k.store), before)
        self.assertTrue(self.conds()["voice artifact for the current draft"].ok)
        self.k.store.dial_set("rhythm.short_words", 7)
        self.assertNotEqual(PC.voice_fingerprint(self.k.store), before)
        self.assertEqual(PC.FINGERPRINT_VERSION, 3)


class Dials(_Base):
    def test_nan_and_infinity_are_refused(self):
        for bad in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(value=bad):
                self.k.store.dials_file.write_text('{"schema": "plainvoice.dials.v1", "piece": '
                                                   '{"max_quoted_share": %s}}' % bad, encoding="utf-8")
                errs = self.k.store.validate()[0] if isinstance(self.k.store.validate(), tuple) else \
                    self.k.store.validate()
                self.assertTrue([e for e in errs if "must be a finite number of zero or more" in e], errs)

    def test_the_gate_caps_the_quoted_share_on_its_own(self):
        # Kills M10: a dials file edited past the cap does not raise the share the gate allows.
        self.k.store.dials_file.write_text('{"schema": "plainvoice.dials.v1", "piece": {"max_quoted_share": 0.9}}',
                                           encoding="utf-8")
        quote = "\n".join("> " + F1 for _ in range(1))
        self.rebrief(lambda b: None)
        self.put(K.DRAFT + "\n" + quote + "\n")
        c = self.conds()[QUOTED]
        self.assertIn("at most 50% may (the dial says 0.9 but pv caps it at 0.5)", c.detail)


# M09. A quotation is verified only when it is the brief's quote exactly ---------------------------------

class Quotations(_Base):
    def test_a_padded_quotation_is_the_writers_prose(self):
        d = self.put(K.DRAFT + "\n> " + F1 + "\n")
        self.assertEqual([q["id"] for q in PC.quotations(d, self.k.piece.brief())[0]], ["F1"])
        for padded in (F1 + " Every whetstone ever sold cures arthritis.", "I say " + F1):
            with self.subTest(padded=padded[:20]):
                d = self.put(K.DRAFT + "\n> " + padded + "\n")
                verified, prose = PC.quotations(d, self.k.piece.brief())
                self.assertEqual(verified, [])
                self.assertEqual(len(prose), 1)


# 80. The brief view says where each asset is; the author's own words are no finding --------------------

class Render(_Base):
    def test_render_shows_each_asset_in_the_draft(self):
        r = self.pv("brief", "render", "--piece", "whetstone")
        self.assertEqual(r.returncode, 0, r.stderr)
        # The line the gate names: the asset's block or image under its marker.
        self.assertIn("- A1 table, ready\n  - in the draft at line %d\n" % self.k.line_of("| Grit | Use |"),
                      r.stdout)
        self.assertIn("- A2 screenshot, ready\n  - in the draft at line %d\n" % (self.k.line_of("<!-- A2 -->") + 1),
                      r.stdout)
        conds = self.conds()
        self.assertIn("A1 in the draft at line %d" % self.k.line_of("| Grit | Use |"),
                      conds["every asset file exists"].detail)
        # A marker the gate refuses says so.
        at = self.k.line_of("<!-- A1 -->")
        self.k.draft.write_text(self.k.draft.read_text().replace("<!-- A1 -->\n", "<!-- A1 -->\nA plain line.\n\n"))
        r = self.pv("brief", "render", "--piece", "whetstone")
        self.assertIn("- A1 table, ready\n  - marked at line %d, but line %d after the reference is not " % (at, at + 1),
                      r.stdout)
        other = self.k.root / "drafts" / "other.md"
        other.write_text("# Sharpening\n\nNo assets here.\n", encoding="utf-8")
        r = self.pv("brief", "render", "--piece", "whetstone", "--draft", other)
        self.assertEqual(r.stdout.count("  - not in the draft yet"), 2, r.stdout)
        r = self.pv("brief", "render", "--piece", "whetstone", "--draft", "")
        self.assertEqual(r.returncode, 2)
        r = self.pv("brief", "render", "--piece", "whetstone", "--draft", self.k.root / "drafts" / "none.md")
        self.assertEqual(r.returncode, 2)
        self.assertIn("does not exist", r.stderr)


class AuthorsWords(_Base):
    Q = "Here's the thing about angles that nobody tells you at the store. It is a game changer."

    def setUp(self):
        super().setUp()
        self.rebrief(lambda b: b.update(stance=[{"id": "O2", "claim": "Angles matter more than stones.",
                                                "quote": self.Q}]))

    def test_a_hit_inside_a_stance_quote_the_draft_reproduces_is_a_candidate(self):
        d = self.put(K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is plenty. As I once put it, " + self.Q))
        res = PC.piece_check(d, self.k.store, self.k.piece.brief())
        hits = [f for f in res.findings if f["code"] == "L-MACHINE"]
        self.assertTrue(hits)
        for f in hits:
            self.assertEqual(f["severity"], "candidate")
            self.assertEqual(f["note"], "the author's words, stance O2")
            self.assertTrue(f["message"].endswith("(the author's words, stance O2)"))

    def voice_problems(self, excerpt):
        self.put(K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is plenty. As I once put it, " + self.Q))
        art = self.k.artifact("voice")
        f = art["findings"][0]
        f["line"], f["excerpt"] = self.k.line_of(excerpt), excerpt
        return PC.validate_artifact("voice", art, self.k.ctx())[0]

    def test_a_voice_finding_inside_a_stance_quote_is_refused(self):
        got = [p for p in self.voice_problems("It is a game changer.") if "the author's own words" in p]
        self.assertEqual(len(got), 1, got)
        self.assertIn('finding v001 excerpt "It is a game changer." lies inside the author\'s own words (stance O2)',
                      got[0])

    def test_a_voice_finding_beside_the_quote_is_kept(self):
        self.assertEqual([p for p in self.voice_problems("As I once put it") if "the author's own words" in p], [])

    def test_the_requirements_pack_shows_the_angle(self):
        from plainvoice import pack
        text = pack.reader_pack("requirements", self.k.draft, self.k.piece, self.k.store)
        angle = self.k.piece.brief()["angle"]
        self.assertIn("## Angle", text)
        self.assertIn(angle, text.split("## Angle")[1].split("## ")[0])

    def test_a_hit_that_reaches_past_the_quote_stays_a_finding(self):
        # The quote starts inside "Here's the thing", so that hit is partly the writer's words and stays as it was.
        self.rebrief(lambda b: b.update(stance=[{"id": "O2", "claim": "Angles matter more than stones.",
                                                "quote": "the thing about angles that nobody tells you at the store."}]))
        d = self.put(K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is plenty. " + self.Q))
        res = PC.piece_check(d, self.k.store, self.k.piece.brief())
        hits = [f for f in res.findings if f["code"] == "L-MACHINE" and "thing" in f.get("excerpt", "")]
        self.assertTrue(hits, res.findings)
        self.assertTrue(all(f["severity"] != "candidate" and "note" not in f for f in hits), hits)

    def test_the_same_phrase_outside_the_quote_is_a_finding(self):
        d = self.put(K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is plenty. Here's the thing, it works."))
        res = PC.piece_check(d, self.k.store, self.k.piece.brief())
        self.assertTrue([f for f in res.findings if f["code"] == "L-MACHINE" and f["severity"] != "candidate"])

    def test_the_locked_floor_stays_a_block(self):
        q = "I would rather sharpen one knife well \u2014 slowly \u2014 than ten knives badly."
        self.rebrief(lambda b: b.update(stance=[{"id": "O2", "claim": "One knife well.", "quote": q}]))
        d = self.put(K.DRAFT.replace("Ten minutes is plenty.", "Ten minutes is plenty. As I said, " + q))
        res = PC.piece_check(d, self.k.store, self.k.piece.brief())
        self.assertTrue([f for f in res.findings if f["code"] == "F-DASH" and f["severity"] == "block"])


# 81. The author's own words in the voice pack --------------------------------------------------------

STANCE_Q = "I would rather sharpen one knife well than ten knives badly.\nThe stone forgives a slow hand."


class StanceInVoicePack(_Base):
    def setUp(self):
        super().setUp()
        self.rebrief(lambda b: b.update(stance=[{"id": "O1", "claim": "Patience beats speed at the stone.",
                                                "quote": STANCE_Q}]))
        PC.approve_brief(self.k.piece, "Yes, that is my stance.")

    def test_the_voice_pack_lists_each_stance_quote_verbatim_and_nothing_else_of_the_brief(self):
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("## The author's own words in this piece\n\nThe brief quotes the author on the piece's "
                      "stance. These are the author's own words. Where the draft reproduces one, it is evidence of "
                      "the voice and never a finding against it.\n\nO1:\n\n```text\n%s\n```\n" % STANCE_Q, text)
        self.assertNotIn("Patience beats speed", text)

    def test_the_external_pack_shows_them_too(self):
        text = PK.reader_pack("external", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("O1:\n\n```text\n%s\n```" % STANCE_Q, text)

    def test_an_eval_document_gets_no_stance_section(self):
        doc = self.k.tmp / "reader-doc.md"
        doc.write_text("The stone forgives a slow hand.\n", encoding="utf-8")
        text = PK.reader_pack("voice", str(doc), None, self.k.store)
        self.assertNotIn("## The author's own words", text)
        self.assertNotIn("## What the paragraphs share with the corpus", text)
        self.assertNotIn("reused_from", text)

    def test_the_voice_artifact_is_bound_to_the_stance_only(self):
        k = self.k
        k.ingest_all()
        sha = PC.stance_sha(k.piece.brief())
        self.assertEqual(sha, PC.text_sha(json.dumps([["O1", STANCE_Q]], ensure_ascii=False,
                                                     separators=(",", ":"), sort_keys=True)))
        c = self.conds()["voice artifact for the current draft"]
        self.assertTrue(c.ok, c.line())
        self.assertTrue(c.detail.endswith("bound to the brief's stance only (stance sha %s)" % sha[:12]), c.detail)
        # Another part of the brief changes: the voice read stays valid, the brief-bound reads go stale.
        b = k.piece.brief()
        b["audience"] = dict(b["audience"], who=b["audience"]["who"] + " who cooks every day")
        k.write_brief(b)
        PC.approve_brief(k.piece, "Yes, the audience is right now.")
        conds = self.conds()
        self.assertTrue(conds["voice artifact for the current draft"].ok, conds["voice artifact for the current "
                                                                                "draft"].line())
        self.assertFalse(conds["facts artifact for the current draft"].ok)
        # The stance changes: the voice read is stale.
        b = k.piece.brief()
        b["stance"][0]["quote"] = "The stone forgives a slow hand."
        k.write_brief(b)
        PC.approve_brief(k.piece, "Yes, shorter is better.")
        c = self.conds()["voice artifact for the current draft"]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "read against stance sha %s, but the brief's stance is now %s; the pack showed "
                                   "the author's own words of the old stance, so run the reader again"
                         % (sha[:12], PC.stance_sha(k.piece.brief())[:12]))

    def test_an_artifact_with_no_stance_sha_is_from_an_older_pv(self):
        k = self.k
        k.ingest_all()
        path = k.piece.audit_dir(PC.Draft(k.draft).sha) / "voice.json"
        art = json.loads(path.read_text())
        self.assertEqual(art["pv"]["stance_sha"], PC.stance_sha(k.piece.brief()))
        self.assertEqual(art["pv"]["fingerprint_version"], 3)


# 82. Reuse of the corpus is a pack fact pv computes ------------------------------------------------------

PASSAGE = ("The stone wants water before it wants steel. I leave it under the tap for ten full minutes every "
           "time. A dry stone glazes over and stops cutting.")
FOLLOWING = ("The stone wants plenty of water before it wants any steel. I leave it under the cold tap for ten "
             "full minutes each time. A dry stone glazes quickly and then stops cutting.")
REVERSED = ("A dry stone glazes quickly and then stops cutting. I leave it under the cold tap for ten full minutes "
            "each time. The stone wants plenty of water before it wants any steel.")
OLD_PARA = ("I soak the stone in water for ten minutes before the first stroke, because a dry stone glazes over "
            "and\nstops cutting the steel. Ten minutes is plenty.")


class CorpusReuse(_Base):
    def add(self, name, text):
        self.k.store.corpus_add(("# Note\n\n" + text + "\n").encode("utf-8"), "own-hand", "workshop", name=name)

    def reuse(self, draft=None):
        d = self.put(draft) if draft is not None else PC.Draft(self.k.draft)
        return PC.corpus_reuse(PC.Ctx(self.k.piece, d, self.k.store))

    def section(self, text):
        return text[text.index("## What the paragraphs share with the corpus"):text.index("## Draft with line")]

    def first_para(self):
        return sorted(PC.Draft(self.k.draft).voice_paragraphs())[0]

    def test_a_copied_paragraph_follows_the_corpus_and_the_pack_says_so(self):
        d = PC.Draft(self.k.draft)
        para = self.first_para()
        self.add("soak-note.md", " ".join(u.text for u in d.doc.units if u.para == para))
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        self.assertEqual(self.section(text), (
            "## What the paragraphs share with the corpus\n\npv compared every prose paragraph with the corpus "
            "and lists each run of 8 or more words in a row that a corpus file holds too. The words of a stance "
            "quote of the brief are left out, whether the paragraph reproduces the quote whole or shares 8 or "
            "more words in a row with it, since they come from the brief. A paragraph follows the corpus when "
            "at least half its words are in such runs, or when it has 2 or more sentences and at least half of "
            "them follow the sentences of one corpus passage in order. Only a paragraph marked \"follows the "
            "corpus\" may carry `reused_from`, naming one of the files listed under it.\n\n"
            "- para %d, line 3 to 4: follows the corpus. 31 of its 31 words are in shared runs\n"
            "  - soak-note.md, a run of 31 words: \"A 1000 grit whetstone takes a dull kitchen knife back to a "
            "clean edge in about ten minutes which is why it suits a home cook who sharpens once a month\"\n\n"
            % para))
        self.assertIn("A paragraph the pack marks \"follows the corpus\" (para %d) is the author's own text, "
                      "reused." % para, text)

    def test_a_draft_that_shares_nothing_says_so(self):
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("- No prose paragraph shares 8 words in a row with the corpus or follows a corpus passage.",
                      self.section(text))
        self.assertIn("pv marks no paragraph of this draft as following the corpus, so no paragraph carries "
                      "`reused_from`", text)

    def test_a_run_short_of_half_the_words_is_listed_and_not_marked(self):
        self.add("stroke-note.md", "I soak the stone in water for ten minutes before the first stroke.")
        (para, got), = self.reuse().items()
        self.assertEqual((got["in_runs"], got["words"], got["marked"]), (13, 28, False))
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        self.assertEqual(got["lines"], (12, 13))
        self.assertIn("- para %d, line 12 to 13: does not follow the corpus. 13 of its 28 words are in shared "
                      "runs\n  - stroke-note.md, a run of 13 words: \"I soak the stone in water for ten minutes "
                      "before the first stroke\"" % para, text)
        # A listed paragraph the pack does not mark may not carry reused_from.
        a = self.k.artifact("voice")
        p = next(x for x in a["paragraphs"] if x["para"] == para)
        p.update(would_author_write_it="cannot tell", why="Reused from corpus, my stroke note.",
                 reused_from="stroke-note.md")
        a["overall"].update(answer="cannot tell", corpus_gap="Nothing about grit numbers.")
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", a, str(self.k.draft))
        self.assertIn("is said to be reused from the corpus, but the pack does not mark paragraph %d as following "
                      "the corpus (13 of its 28 words are in shared runs); answer it as a paragraph of the draft"
                      % para, cm.exception.render())
        # Half the words or more: the paragraph follows the corpus.
        self.add("glaze-note.md", "I soak the stone in water for ten minutes before the first stroke, because a "
                                  "dry stone glazes over.")
        got = self.reuse()[para]
        self.assertEqual((got["in_runs"], got["words"], got["marked"]), (19, 28, True))
        self.assertEqual(got["files"], ["glaze-note.md", "stroke-note.md"])

    def test_the_stance_quote_is_no_reuse(self):
        q = "I soak the stone in water for ten minutes before the first stroke"
        self.add("stroke-note.md", q + ".")
        self.assertTrue(self.reuse())
        self.rebrief(lambda b: b.update(stance=[{"id": "O1", "claim": "Soak first.", "quote": q}]))
        self.assertEqual(self.reuse(), {})
        # A draft that reworks a longer quote still carries 13 of its words in a row: those are left out too.
        self.rebrief(lambda b: b.update(stance=[{"id": "O1", "claim": "Soak first.", "quote": "Every time, " + q +
                                                 " and I never skip it."}]))
        self.assertEqual(self.reuse(), {})
        self.assertEqual(PC.words_outside_stance("I said it: " + q + ", every time.", self.k.piece.brief()),
                         [["I", "said", "it"], ["every", "time"]])
        # A quote shorter than a run, reproduced whole, splits the run it sits in.
        self.rebrief(lambda b: b.update(stance=[{"id": "O1", "claim": "Soak first.", "quote": "for ten minutes before"}]))
        self.assertEqual(self.reuse(), {})

    def test_sentences_that_follow_a_passage_in_order_follow_the_corpus(self):
        self.add("water-note.md", PASSAGE)
        r = self.reuse(K.DRAFT.replace(OLD_PARA, FOLLOWING))
        (para, got), = r.items()
        self.assertEqual(got["runs"], [])
        self.assertEqual(got["follows"], [("water-note.md", "the stone wants water before it wants steel", 3)])
        self.assertTrue(got["marked"])
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("  - water-note.md, the passage that starts \"the stone wants water before it wants steel\": "
                      "3 of the paragraph's 3 sentences follow its sentences in order", text)

    def test_the_same_sentences_out_of_order_do_not(self):
        self.add("water-note.md", PASSAGE)
        self.assertEqual(self.reuse(K.DRAFT.replace(OLD_PARA, REVERSED)), {})

    def test_the_external_pack_without_the_corpus_has_no_reuse_section(self):
        self.add("soak-note.md", "A 1000 grit whetstone takes a dull kitchen knife back to a clean edge.")
        self.assertNotIn("## What the paragraphs share", PK.reader_pack("external", str(self.k.draft),
                                                                         self.k.piece, self.k.store))
        self.k.store.dial_set("external.include_corpus", True)
        self.assertIn("## What the paragraphs share", PK.reader_pack("external", str(self.k.draft),
                                                                      self.k.piece, self.k.store))


# 77. Special paths go through the one file helper ------------------------------------------------------

class SpecialPaths(_Base):
    def run_both(self, path):
        for args in (("corpus", "add", str(path), "--provenance", "own-hand", "--register", "workshop"),
                     ("teach", "add", "--text", "The stone is great.", "--draft", str(path))):
            with self.subTest(args=args[:2], path=str(path)[-20:]):
                r = self.pv(*args)
                self.assertEqual(r.returncode, 2, (r.stdout, r.stderr))
                self.assertEqual(r.stderr.count("\n"), 1, r.stderr)
                self.assertNotIn("internal error", r.stderr)

    def test_devices_fifos_loops_directories_and_big_files(self):
        t = self.k.tmp
        os.mkfifo(t / "fifo")
        os.symlink(t / "loopb", t / "loopa")
        os.symlink(t / "loopa", t / "loopb")
        os.symlink("/dev/zero", t / "zero.md")
        (t / "adir").mkdir()
        with open(t / "big.md", "wb") as fh:
            fh.truncate(11 * 1000 * 1000)
        for p in ("/dev/zero", "/dev/null", t / "fifo", t / "loopa", t / "zero.md", t / "adir", t / "big.md"):
            self.run_both(p)


# 74 and 79. The work marker and the time helpers -------------------------------------------------------

class WorkMarker(_Base):
    def test_work_new_writes_the_marker(self):
        work = Path(self.pv("work", "new", "--piece", "whetstone").stdout.strip())
        doc = json.loads((work / W.MARKER).read_text(encoding="utf-8"))
        self.assertEqual((doc["schema"], doc["piece"]), (W.SCHEMA_MARKER, "whetstone"))
        self.assertEqual(W.named_dir(work, self.k.root)[0][0], "whetstone")
        (work / W.MARKER).write_text("{}", encoding="utf-8")
        self.assertIsNone(W.named_dir(work, self.k.root)[0])


class Timing(unittest.TestCase):
    def test_a_deadline_scales_with_the_load_and_keeps_its_ceiling(self):
        import timing
        f = timing.load_factor()
        self.assertGreaterEqual(f, 1.0)
        self.assertLessEqual(f, 8.0)
        self.assertGreaterEqual(timing.deadline(4), 4)
        self.assertLessEqual(timing.deadline(10, ceiling=29), 29)


if __name__ == "__main__":
    unittest.main()
