"""Item 58: whether a reader can follow each sentence. The five follow codes of the cold read, the restatement
each one carries, answers.could_not_restate, audience.does_not_know and the cold line of the gate."""

import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import pack as PK
from plainvoice import piece as PC

COLD = "cold reader would act"
OPEN = "zero open block findings across the readers"
FIRST = ("I soak the stone in water for ten minutes before the first stroke, because a dry stone glazes over and\n"
         "stops cutting the steel.")
SENTENCE = "Ten minutes is plenty."
FOLLOW = ("COLD-UNPARSEABLE", "COLD-EMPTY", "COLD-CONTEXT", "COLD-TWOMEANINGS", "COLD-NOSTEP")


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()
        self.assertIn(SENTENCE, self.k.draft.read_text(encoding="utf-8"))

    def tearDown(self):
        self.k.close()

    def follow(self, code="COLD-CONTEXT", fid="cr001", excerpt=SENTENCE, **kw):
        line = self.k.line_of(excerpt.split("\n")[0])
        f = {"id": fid, "code": code, "severity": "block", "line": line, "excerpt": excerpt,
             "message": "I could not follow this.", "evidence": [], "fix": None, "status": "open",
             "restatement": "Soaking it that long is enough."}
        f.update(kw)
        return {k: v for k, v in f.items() if v is not None}

    def cold(self, *findings, unrestated=()):
        """A cold artifact holding these findings. A reader who raises a block would not act (item 73), so with a
        block among them the answer is no and one COLD-NOACT finding, cr090, gives the reason."""
        a = self.k.artifact("coldread")
        a["findings"] = list(findings)
        a["answers"]["could_not_restate"] = list(unrestated)
        if any(isinstance(f, dict) and f.get("severity") == "block" for f in findings) \
                and not any(isinstance(f, dict) and f.get("code") == "COLD-NOACT" for f in findings):
            a["answers"].update(would_i_act="no", why="I could not follow the soak, so I would not try it.")
            a["findings"].append({"id": "cr090", "code": "COLD-NOACT", "severity": "block",
                                  "line": self.k.line_of("Hold the blade"), "excerpt": "Hold the blade",
                                  "message": "I gave up here.", "evidence": [], "fix": None, "status": "open"})
        return a

    def unrestated(self, excerpt=SENTENCE):
        return {"line": self.k.line_of(excerpt), "why": "I cannot tell plenty for what.",
                "restatement": "Ten minutes of something, but not of what."}

    def rejected(self, art):
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("coldread", art, str(self.k.draft))
        return cm.exception.render()

    def conds(self):
        return {c.name: c for c in PC.evaluate(self.k.piece).conds}


class Codes(_Base):
    def test_the_five_codes_are_cold_codes_and_blocks(self):
        for code in FOLLOW:
            self.assertIn(code, PC.READER_CODES["coldread"])
            self.assertIn(code, PC.FOLLOW_CODES)
        self.assertEqual(sorted(PC.FOLLOW_CODES), sorted(FOLLOW))

    def test_each_code_is_accepted_as_a_block_and_holds_the_gate(self):
        for code in FOLLOW:
            with self.subTest(code=code):
                extra = [self.unrestated()] if code == "COLD-UNPARSEABLE" else []
                PC.ingest("coldread", self.cold(self.follow(code), unrestated=extra), str(self.k.draft))
                c = self.conds()
                self.assertFalse(c[OPEN].ok)
                self.assertIn("coldread:cr001", c[OPEN].detail)

    def test_a_follow_finding_is_never_a_warn(self):
        for code in FOLLOW:
            with self.subTest(code=code):
                extra = [self.unrestated()] if code == "COLD-UNPARSEABLE" else []
                out = self.rejected(self.cold(self.follow(code, severity="warn"), unrestated=extra))
                self.assertIn("severity 'warn' must be block for %s" % code, out)

    def test_the_author_waives_a_follow_finding(self):
        k = self.k
        PC.ingest("coldread", self.cold(self.follow("COLD-TWOMEANINGS")), str(k.draft))
        self.assertFalse(self.conds()[OPEN].ok)
        r = run_pv("waive", "coldread:cr001", "--quote", "The sentence before says what the minutes are for.",
                   env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        c = self.conds()[OPEN]
        self.assertEqual(c.detail, "1 open: coldread:cr090, 1 waived by the author (coldread:cr001)")
        # The reader would not act, which no waiver of a follow finding changes.
        self.assertFalse(self.conds()[COLD].ok)


class Restatement(_Base):
    def test_restatement_is_required_on_each_follow_code(self):
        for code in FOLLOW:
            with self.subTest(code=code):
                extra = [self.unrestated()] if code == "COLD-UNPARSEABLE" else []
                f = self.follow(code)
                f.pop("restatement")
                out = self.rejected(self.cold(f, unrestated=extra))
                self.assertIn("findings[0] (cr001) restatement is missing; a %s finding carries restatement" % code,
                              out)

    def test_unparseable_may_say_what_could_not_be_resolved(self):
        f = self.follow("COLD-UNPARSEABLE")
        f.pop("restatement")
        out = self.rejected(self.cold(f, unrestated=[self.unrestated()]))
        self.assertIn("the sentence in your own words, or what you could not resolve in it", out)
        f["restatement"] = "Could not resolve plenty for what."
        PC.ingest("coldread", self.cold(f, unrestated=[self.unrestated()]), str(self.k.draft))

    def test_a_restatement_holds_at_least_three_words(self):
        out = self.rejected(self.cold(self.follow(restatement="Soak enough.")))
        self.assertIn("findings[0] (cr001) restatement holds 2 different words; a restatement is at least 3 different "
                      "words", out)
        out = self.rejected(self.cold(self.follow(restatement="a a a a a")))
        self.assertIn("restatement holds 1 different word", out)
        out = self.rejected(self.cold(self.follow(restatement="   ")))
        self.assertIn("restatement is missing", out)
        out = self.rejected(self.cold(self.follow(restatement=["Soak", "it", "enough"])))
        self.assertIn("restatement is missing", out)

    def test_the_excerpt_copied_is_no_restatement(self):
        for copied in ("  " + SENTENCE.upper() + " ", SENTENCE[:-1], '"%s"' % SENTENCE, "So ten minutes is plenty."):
            with self.subTest(copied=copied):
                out = self.rejected(self.cold(self.follow(restatement=copied)))
                self.assertIn("in order with the sentence, 60% or more, so it repeats the sentence and restates "
                              "nothing", out)
        # Under the share it is the reader's own: 2 of 5 words in order.
        PC.ingest("coldread", self.cold(self.follow(restatement="Ten soaking minutes suffice here.")),
                  str(self.k.draft))

    def test_the_share_is_counted_in_order(self):
        self.assertEqual(PC.shared_in_order(PC.word_list("plenty is minutes ten"), PC.word_list(SENTENCE)), 1)
        self.assertEqual(PC.shared_in_order(PC.word_list("ten minutes is plenty"), PC.word_list(SENTENCE)), 4)

    def test_would_i_act_yes_is_refused_beside_a_block_of_its_own(self):
        a = self.k.artifact("coldread")
        a["findings"] = [self.follow("COLD-NOSTEP")]
        out = self.rejected(a)
        self.assertIn("answers.would_i_act is yes, but cr001 is a block finding of your own; a reader stopped by a "
                      "block would not act, so answer no or resolve them in your reading", out)

    def test_an_entry_is_listed_once_and_its_restatement_is_its_own(self):
        f = self.follow("COLD-UNPARSEABLE")
        e = self.unrestated()
        out = self.rejected(self.cold(f, unrestated=[e, dict(e)]))
        self.assertIn("answers.could_not_restate[1] names line %d again; list each sentence you could not restate "
                      "once" % e["line"], out)
        out = self.rejected(self.cold(f, unrestated=[dict(e, restatement=SENTENCE)]))
        self.assertIn("answers.could_not_restate[0] restatement shares 4 of its 4 words in order with the sentence", out)

    def test_only_follow_findings_carry_a_restatement(self):
        f = self.follow("COLD-STOPPED", severity="warn")
        a = self.cold(f)
        a["answers"]["where_i_stopped_caring"] = [{"line": f["line"], "why": "Lost me here."}]
        out = self.rejected(a)
        self.assertIn("restatement belongs to the follow tests (COLD-UNPARSEABLE, COLD-EMPTY, COLD-CONTEXT, "
                      "COLD-TWOMEANINGS, COLD-NOSTEP) only; leave it out of a COLD-STOPPED finding", out)
        f.pop("restatement")
        PC.ingest("coldread", self.cold(f) | {"answers": a["answers"]}, str(self.k.draft))


class WholeSentence(_Base):
    def test_part_of_a_sentence_is_refused(self):
        for part in ("Ten minutes", "minutes is plenty.", SENTENCE[:-1], FIRST[:40]):
            with self.subTest(part=part):
                out = self.rejected(self.cold(self.follow(excerpt=part)))
                self.assertIn("is part of a sentence; a COLD-CONTEXT finding quotes the whole sentence it is about, "
                              "from its first word to its last", out)

    def test_a_sentence_over_two_lines_and_two_sentences_are_accepted(self):
        for excerpt in (FIRST, FIRST + " " + SENTENCE):
            with self.subTest(excerpt=excerpt[-30:]):
                PC.ingest("coldread", self.cold(self.follow(excerpt=excerpt)), str(self.k.draft))

    def test_a_whole_sentence_is_whole_units(self):
        d = self.k.d()
        self.assertTrue(PC.quotes_whole_units(d, d.text.index(SENTENCE), SENTENCE))
        self.assertFalse(PC.quotes_whole_units(d, d.text.index(SENTENCE), SENTENCE[:-1]))
        self.assertFalse(PC.quotes_whole_units(d, d.text.index(SENTENCE) + 4, SENTENCE[4:]))


class CouldNotRestate(_Base):
    def test_the_list_is_required_and_may_be_empty(self):
        a = self.cold()
        a["answers"].pop("could_not_restate")
        self.assertIn('answers.could_not_restate must be a list of {"line", "why", "restatement"}, empty when you '
                      'could restate every sentence', self.rejected(a))
        a["answers"]["could_not_restate"] = "none"
        self.assertIn("answers.could_not_restate must be a list", self.rejected(a))
        PC.ingest("coldread", self.cold(), str(self.k.draft))

    def test_every_entry_has_a_finding_on_its_line(self):
        line = self.k.line_of(SENTENCE)
        out = self.rejected(self.cold(unrestated=[self.unrestated()]))
        self.assertIn("answers.could_not_restate[0] names line %d, so a COLD-UNPARSEABLE finding must sit on line %d"
                      % (line, line), out)
        # A finding of another follow code on that line is not the one the entry needs.
        out = self.rejected(self.cold(self.follow("COLD-EMPTY"), unrestated=[self.unrestated()]))
        self.assertIn("so a COLD-UNPARSEABLE finding must sit on line %d" % line, out)

    def test_a_refused_finding_is_reported_once(self):
        # A COLD-UNPARSEABLE finding without its restatement is refused for that. Its entry still pairs with it.
        f = self.follow("COLD-UNPARSEABLE")
        f.pop("restatement")
        out = self.rejected(self.cold(f, unrestated=[self.unrestated()]))
        self.assertIn("restatement is missing", out)
        self.assertNotIn("so a COLD-UNPARSEABLE finding must sit on line", out)

    def test_every_unparseable_finding_has_an_entry(self):
        line = self.k.line_of(SENTENCE)
        out = self.rejected(self.cold(self.follow("COLD-UNPARSEABLE")))
        self.assertIn("findings[0] (cr001) is a COLD-UNPARSEABLE finding on line %d, so answers.could_not_restate "
                      "names line %d"
                      % (line, line), out)

    def test_an_entry_gives_a_line_a_reason_and_a_restatement(self):
        f = self.follow("COLD-UNPARSEABLE")
        for edit, needle in ((dict(line=0), "answers.could_not_restate[0] line 0 must be a line of the draft"),
                             (dict(line=True), "answers.could_not_restate[0] line True must be a line of the draft"),
                             (dict(why=""), "answers.could_not_restate[0] why must say what stopped you restating"),
                             (dict(restatement="No."), "answers.could_not_restate[0] restatement holds 1 different word"),
                             (dict(restatement=None), "answers.could_not_restate[0] restatement is missing")):
            with self.subTest(edit=edit):
                e = dict(self.unrestated(), **edit)
                e = {k: v for k, v in e.items() if v is not None}
                self.assertIn(needle, self.rejected(self.cold(f, unrestated=[e])))
        self.assertIn('answers.could_not_restate[0] must be {"line", "why", "restatement"}',
                      self.rejected(self.cold(f, unrestated=["line 5"])))


class Fuzz(_Base):
    def test_every_field_of_a_follow_finding_and_an_entry_takes_a_wrong_value(self):
        # Null, a number, a string, a list and a dict in each field: refused with a line, never an exception.
        wrong = (None, 7, "x", [], {}, True, "  ", ["a", 1])
        base = self.cold(self.follow("COLD-UNPARSEABLE"), unrestated=[self.unrestated()])
        PC.ingest("coldread", base, str(self.k.draft))
        targets = [("findings", 0, key) for key in base["findings"][0]] + \
                  [("answers", "could_not_restate", 0, key) for key in base["answers"]["could_not_restate"][0]] + \
                  [("answers", "could_not_restate", 0), ("answers", "could_not_restate"), ("findings", 0),
                   ("findings",)]
        import copy
        n = 0
        for path in targets:
            for w in wrong:
                a = copy.deepcopy(base)
                node = a
                for p in path[:-1]:
                    node = node[p]
                if node[path[-1]] == w:
                    continue
                node[path[-1]] = w
                with self.subTest(path=path, value=w):
                    n += 1
                    try:
                        PC.ingest("coldread", a, str(self.k.draft))
                    except PC.Rejected as r:
                        self.assertTrue(r.render().strip())
        self.assertGreater(n, 80)


class GateLine(_Base):
    def test_the_cold_line_counts_the_sentences_not_restated(self):
        c = self.conds()[COLD]
        self.assertTrue(c.ok)
        self.assertEqual(c.line(), "PASS  cold reader would act (yes; could not restate 0 sentences)")
        PC.ingest("coldread", self.cold(self.follow("COLD-UNPARSEABLE"), unrestated=[self.unrestated()]),
                  str(self.k.draft))
        self.assertEqual(self.conds()[COLD].line(), 'FAIL  cold reader would act (no, "I could not follow the soak, '
                                                    'so I would not try it."; could not restate 1 sentence)')

    def test_the_cold_line_when_the_reader_would_not_act(self):
        a = self.cold({"id": "cr001", "code": "COLD-NOACT", "severity": "block", "line": self.k.line_of(SENTENCE),
                       "excerpt": "Ten minutes", "message": "Too fiddly.", "evidence": [], "fix": None,
                       "status": "open"})
        a["answers"].update(would_i_act="no", why="Too fiddly for a weeknight.")
        PC.ingest("coldread", a, str(self.k.draft))
        self.assertEqual(self.conds()[COLD].line(),
                         'FAIL  cold reader would act (no, "Too fiddly for a weeknight."; could not restate 0 '
                         'sentences)')


class Audience(_Base):
    LEAVE_OUT = object()

    def rebrief(self, value):
        import copy
        if not hasattr(self, "base"):
            self.base = self.k.piece.brief()
        b = copy.deepcopy(self.base)
        if value is self.LEAVE_OUT:
            b["audience"].pop("does_not_know", None)
        else:
            b["audience"]["does_not_know"] = value
        b["approval"] = None
        self.k.write_brief(b)

    def validate(self):
        return run_pv("brief", "validate", "--piece", self.k.piece.slug, env=self.k.env, cwd=self.k.root)

    def test_does_not_know_is_optional(self):
        self.rebrief(self.LEAVE_OUT)
        r = self.validate()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("does_not_know", PK.reader_pack("cold", str(self.k.draft), self.k.piece, self.k.store))

    def test_bad_values_are_refused(self):
        for value, needle in (("CI", "audience.does_not_know must be a list of non-empty strings, or left out"),
                              (False, "audience.does_not_know must be a list of non-empty strings, or left out"),
                              (None, "audience.does_not_know must be a list of non-empty strings, or left out"),
                              ([""], "audience.does_not_know must be a list of non-empty strings, or left out"),
                              (["what a runner is\nor a token"], "audience.does_not_know[0] holds a control or "
                                                                 "invisible character (U+000A)"),
                              (["x" * 201], "audience.does_not_know[0] holds 201 characters; each entry is a short "
                                            "line of at most 200")):
            with self.subTest(value=value):
                self.rebrief(value)
                r = self.validate()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(needle, r.stdout + r.stderr)

    def test_rendered_beside_knows_in_the_writer_and_cold_packs(self):
        self.rebrief(["what an execution server is", "where a CI secret comes from"])
        PC.approve_brief(self.k.piece, "Yes, that is the brief.")
        writer = PK.writer_pack(self.k.piece, self.k.store)
        self.assertIn("- Knows: ", writer)
        knows = writer.split("- Knows: ", 1)[1].split("\n")
        self.assertEqual(knows[1:4], ["- Does not know:", "  - what an execution server is",
                                      "  - where a CI secret comes from"])
        cold = PK.reader_pack("cold", str(self.k.draft), self.k.piece, self.k.store)
        knows = cold.split("knows: ", 1)[1].split("\n")
        self.assertEqual(knows[1:4], ["does_not_know:", "  - what an execution server is",
                                      "  - where a CI secret comes from"])


class ColdPack(_Base):
    def test_the_pack_states_the_five_tests_in_two_lines(self):
        text = PK.reader_pack("cold", str(self.k.draft), self.k.piece, self.k.store)
        block = text.split("## Following each sentence\n\n", 1)[1].split("\n\n", 1)[0].split("\n")
        self.assertEqual(block, list(PK.FOLLOW_TESTS))
        self.assertEqual(len(block), 2)
        for code in FOLLOW:
            self.assertEqual(sum(code in line for line in block), 1, code)
        self.assertIn("could_not_restate", text)
        self.assertIn("A follow finding (`COLD-UNPARSEABLE`, `COLD-EMPTY`, `COLD-CONTEXT`, `COLD-TWOMEANINGS`, "
                      "`COLD-NOSTEP`) quotes the whole sentence it is about as its `excerpt` and carries "
                      "`restatement`", text)
        self.assertIn("Finding `severity` is `block` for `COLD-NOACT` and the follow tests", text)

    def test_the_shape_in_the_pack_shows_the_new_fields(self):
        text = PK.reader_pack("cold", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn('"code": "COLD-UNPARSEABLE"', text)
        self.assertIn('"restatement": "<the sentence in your own words, or what you could not resolve in it>"', text)
        self.assertIn('"could_not_restate": [', text)


if __name__ == "__main__":
    unittest.main()
