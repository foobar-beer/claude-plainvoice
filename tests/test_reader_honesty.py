"""What a reader honestly thinks: cannot tell, weak and grounded no, the overall answer, register and analogy
findings, the cold reader who would not act, the packs that ask for all of it and the validate output order."""

import copy
import json
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import pack as PK
from plainvoice import piece as PC
from plainvoice.voice import PvError

OVERALL = "the voice reader says the draft sounds like the author"


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def voice(self):
        return self.k.artifact("voice")

    def para(self, a, para):
        return next(p for p in a["paragraphs"] if p["para"] == para)

    def corpus_ref(self, a):
        return a["paragraphs"][0]["compared_with"][0]

    def finding(self, needle, **kw):
        k = self.k
        f = {"id": "v009", "code": "VOICE-READ", "severity": "block", "line": k.line_of(needle), "excerpt": needle,
             "message": "The author would not say it this way.", "evidence": [k.dev_flag["id"]],
             "fix": needle + " today", "status": "open"}
        f.update(kw)
        return {k2: v for k2, v in f.items() if v is not None}

    def rejected(self, inst, art):
        with self.assertRaises(PC.Rejected) as cm:
            if inst == "external":
                self.k.ingest_external(art)
            else:
                PC.ingest(inst, art, str(self.k.draft))
        return cm.exception.render()

    def cond(self, name):
        return {c.name: c for c in PC.evaluate(self.k.piece).conds}[name]

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)


class Paragraphs(_Base):
    def test_only_prose_paragraphs_get_the_question(self):
        d = self.k.d()
        self.assertEqual(list(d.voice_paragraphs()), [2, 4, 6])
        self.assertEqual(list(d.paragraphs()), [1, 2, 3, 4, 5, 6])
        a = self.voice()
        a["paragraphs"].append(dict(a["paragraphs"][0], para=1))
        self.assertIn("para 1 holds no prose (a heading, caption, table or quoted block), so it gets no voice "
                      "question; leave it out", self.rejected("voice", a))
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        section = text[text.index("## Prose paragraphs of the draft"):text.index("## Draft with line numbers")]
        self.assertEqual([ln for ln in section.splitlines() if ln.startswith("- para")],
                         ["- para 2, line 3 to 4", "- para 4, line 12 to 13", "- para 6, line 18 to 19"])

    def test_cannot_tell_needs_a_why_and_no_finding(self):
        a = self.voice()
        self.para(a, 4).update(would_author_write_it="cannot tell",
                               why="The corpus has no passage about soaking, so there is nothing to compare.")
        PC.ingest("voice", a, str(self.k.draft))
        self.para(a, 4).update(why="")
        self.assertIn("why must say what the compared passages do", self.rejected("voice", a))

    def test_grounded_no_blocks(self):
        a = self.voice()
        a["findings"].append(self.finding("Hold the blade"))
        self.para(a, 6)["would_author_write_it"] = "no"
        a["overall"].update(answer="no", reasons=["The last step instructs where the author narrates."])
        PC.ingest("voice", a, str(self.k.draft))
        self.assertFalse(self.cond("zero open block findings across the readers").ok)

    def test_weak_no_is_a_low_warn_and_does_not_block(self):
        a = self.voice()
        a["findings"].append(self.finding("Hold the blade", severity="warn", confidence="low",
                                          evidence=[self.corpus_ref(a)]))
        self.para(a, 6)["would_author_write_it"] = "no"
        a["overall"].update(answer="no", reasons=["The last step instructs where the author narrates."])
        PC.ingest("voice", a, str(self.k.draft))
        self.assertTrue(self.cond("zero open block findings across the readers").ok)
        r = self.pv("findings", "--draft", self.k.draft)
        self.assertIn("    low confidence, shown without blocking", r.stdout)

    def test_weak_no_cannot_rest_on_a_rule_and_a_plain_warn_does_not_carry_it(self):
        a = self.voice()
        a["findings"].append(self.finding("Hold the blade", severity="warn", confidence="low"))
        self.para(a, 6)["would_author_write_it"] = "no"
        a["overall"].update(answer="no", reasons=["The last step instructs where the author narrates."])
        self.assertIn("no finding on lines 18 to 19 carries that no", self.rejected("voice", a))
        a["findings"][-1] = self.finding("Hold the blade", severity="warn", evidence=[self.corpus_ref(a)])
        self.assertIn("no finding on lines 18 to 19 carries that no", self.rejected("voice", a))
        a["findings"][-1] = self.finding("Hold the blade", severity="warn", confidence="low", analogy=True)
        PC.ingest("voice", a, str(self.k.draft))

    def test_low_confidence_block_is_refused(self):
        a = self.voice()
        a["findings"].append(self.finding("Hold the blade", confidence="low"))
        self.assertIn('is a block with "confidence": "low"; a weak finding is a warn', self.rejected("voice", a))
        a["findings"][-1] = self.finding("Hold the blade", confidence="sure")
        self.assertIn("confidence 'sure' must be one of high, medium, low", self.rejected("voice", a))


class Overall(_Base):
    def with_overall(self, **kw):
        a = self.voice()
        a["overall"].update(kw)
        return a

    def test_overall_is_required_and_checked(self):
        a = self.voice()
        a.pop("overall")
        self.assertIn('overall must be {"answer", "confidence", "reasons", "corpus_gap"}', self.rejected("voice", a))
        self.assertIn("overall.answer 'maybe' must be yes, no or cannot tell",
                      self.rejected("voice", self.with_overall(answer="maybe")))
        self.assertIn("overall.confidence 'sure' must be one of high, medium, low",
                      self.rejected("voice", self.with_overall(confidence="sure")))
        for reasons in ([], ["a", "b", "c", "d"], [""], "one reason"):
            self.assertIn("overall.reasons must hold one to 3 non-empty strings",
                          self.rejected("voice", self.with_overall(reasons=reasons)))
        self.assertIn("overall.corpus_gap must be a string", self.rejected("voice", self.with_overall(corpus_gap=None)))
        self.assertIn("overall.answer is cannot tell, so corpus_gap must say what the corpus lacks to tell",
                      self.rejected("voice", self.with_overall(answer="cannot tell", corpus_gap=" ")))

    def test_external_overall_is_required_and_checked(self):
        a = self.k.external()
        a.pop("overall")
        self.assertIn('overall must be {"answer", "confidence", "reasons", "corpus_gap"}', self.rejected("external", a))
        b = self.k.external()
        b["overall"]["answer"] = "maybe"
        self.assertIn("overall.answer 'maybe' must be yes, no or cannot tell", self.rejected("external", b))

    def test_yes_passes(self):
        c = self.cond(OVERALL)
        self.assertTrue(c.ok, c.detail)
        self.assertEqual(c.detail, "yes, confidence medium, 3 of 3 paragraphs yes, because the steps carry their "
                                   "reasons the way the sink-stone notes do.")

    def test_no_fails_with_the_reasons_and_cannot_be_waived(self):
        k = self.k
        PC.ingest("voice", self.with_overall(answer="no", confidence="high", reasons=[
            "Every paragraph passes a rule, but the author never explains a step this evenly.",
            "The author tells one story and this draft tells none."]), str(k.draft))
        c = self.cond(OVERALL)
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "no, confidence high, 3 of 3 paragraphs yes, because every paragraph passes a "
                                   "rule, but the author never "
                                   "explains a step this evenly; the author tells one story and this draft tells "
                                   "none.")
        with self.assertRaises(PvError) as cm:
            PC.waive("voice:overall", "It sounds like me to me.", str(k.draft))
        self.assertIn("Only a cannot tell can be waived", str(cm.exception))
        r = self.pv("gate", "--draft", k.draft)
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL  %s (no, confidence high" % OVERALL, r.stdout)

    def test_cannot_tell_fails_with_the_gap_until_waived(self):
        k = self.k
        gap = "The corpus holds no how-to piece, only notes."
        PC.ingest("voice", self.with_overall(answer="cannot tell", confidence="low", corpus_gap=gap), str(k.draft))
        c = self.cond(OVERALL)
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "cannot tell, confidence low, 3 of 3 paragraphs yes; corpus gap %s" % gap)
        PC.waive("voice:overall", "I know it is mine, ship it.", str(k.draft))
        res = PC.evaluate(k.piece)
        c = {x.name: x for x in res.conds}[OVERALL]
        self.assertTrue(c.ok, c.detail)
        self.assertIn('waived by the author with the words "I know it is mine, ship it."', c.detail)
        self.assertEqual([w["id"] for w in res.waivers], ["voice:overall"])
        self.assertEqual(res.failed, 0, [x.line() for x in res.conds if not x.ok])
        with self.assertRaises(PvError):
            PC.waive("voice:overall", "I know it is mine, ship it.", str(k.draft))
        self.assertFalse([i for i in res.info if "match no current finding" in i])
        PC.ingest("voice", self.with_overall(answer="cannot tell", confidence="low", corpus_gap="Another gap."),
                  str(k.draft))
        self.assertFalse(self.cond(OVERALL).ok, "a different gap is not covered by the waiver")

    def test_findings_and_audit_status_print_the_overall_line(self):
        k = self.k
        line = ("overall voice answer yes, confidence medium, 3 of 3 paragraphs yes, because the steps carry "
                "their reasons the way the "
                "sink-stone notes do.")
        self.assertEqual(self.pv("findings", "--draft", k.draft).stdout.splitlines()[0], line)
        self.assertIn(line, self.pv("audit", "status", "--draft", k.draft).stdout.splitlines())

    def test_voice_artifact_missing(self):
        (self.k.piece.audit_dir(self.k.d().sha) / "voice.json").unlink()
        self.assertEqual(self.cond(OVERALL).detail, "no confirmed voice artifact")


class RegisterAndAnalogy(_Base):
    def test_register_finding(self):
        a = self.voice()
        a["findings"].append(self.finding("Hold the blade", severity="warn", kind="register", fix=None,
                                          message="The corpus talks to a friend; this draft lectures."))
        PC.ingest("voice", a, str(self.k.draft))
        r = self.pv("findings", "--draft", self.k.draft)
        rows = [ln for ln in r.stdout.splitlines() if ln.startswith("voice:")]
        self.assertTrue(rows[0].startswith("voice:v009 warn open"), rows)
        self.assertIn("    register: the draft's register differs from the corpus, so no single fix applies",
                      r.stdout)
        b = copy.deepcopy(a)
        b["findings"][-1]["severity"] = "block"
        self.assertIn("is a register finding, which is a warn", self.rejected("voice", b))
        b = copy.deepcopy(a)
        b["findings"][-1]["fix"] = "Hold it"
        self.assertIn("is a register finding, so it carries no fix and no delete", self.rejected("voice", b))
        b = copy.deepcopy(a)
        b["findings"][-1]["kind"] = "tone"
        self.assertIn("kind 'tone' must be register or left out", self.rejected("voice", b))

    def test_analogy_finding(self):
        a = self.voice()
        a["findings"].append(self.finding("Hold the blade", analogy=True))
        self.assertIn("reasons by analogy, so it is a warn", self.rejected("voice", a))
        a["findings"][-1]["severity"] = "warn"
        PC.ingest("voice", a, str(self.k.draft))
        r = self.pv("findings", "--draft", self.k.draft)
        self.assertIn("    by analogy, confirm or reject with teach", r.stdout)
        a["findings"][-1]["analogy"] = "yes"
        self.assertIn("analogy 'yes' must be true or left out", self.rejected("voice", a))


class ColdRead(_Base):
    def cold(self, act="yes", why="Ten minutes and one stone is cheap enough to try.", objections=(), noact=False,
             n_obj=None):
        k = self.k
        a = k.artifact("coldread")
        a["answers"].update(would_i_act=act, why=why, objections=list(objections))
        line = k.line_of("Hold the blade")
        if noact:
            a["findings"].append({"id": "cr001", "code": "COLD-NOACT", "severity": "block", "line": line,
                                  "excerpt": "Hold the blade", "message": why, "evidence": [], "fix": None,
                                  "status": "open"})
        for n in range(len(objections) if n_obj is None else n_obj):
            a["findings"].append({"id": "cr%03d" % (n + 2), "code": "COLD-OBJECTION", "severity": "warn",
                                  "line": line, "excerpt": "Hold the blade", "message": "An objection.",
                                  "evidence": [], "fix": None, "status": "open"})
        return a

    def test_what_worked_is_required(self):
        a = self.cold()
        a["answers"].pop("what_worked")
        self.assertIn("answers.what_worked must be a list of strings, empty when nothing worked",
                      self.rejected("coldread", a))
        a["answers"]["what_worked"] = []
        PC.ingest("coldread", a, str(self.k.draft))

    def test_noact_and_objections(self):
        self.assertIn("answers.would_i_act is no, so exactly one COLD-NOACT block finding gives the reason (there "
                      "are 0)", self.rejected("coldread", self.cold("no", "Too fiddly.")))
        self.assertIn("answers.would_i_act is yes, so no COLD-NOACT finding belongs in the artifact",
                      self.rejected("coldread", self.cold(noact=True)))
        self.assertIn("answers.objections holds 2 objections, so the artifact holds as many COLD-OBJECTION warn "
                      "findings (it holds 1)",
                      self.rejected("coldread", self.cold(objections=["Costs money.", "Takes time."], n_obj=1)))
        a = self.cold("no", "Too fiddly.", noact=True)
        a["findings"][-1]["severity"] = "warn"
        self.assertIn("severity 'warn' must be block for COLD-NOACT", self.rejected("coldread", a))
        a = self.cold(objections=["Costs money."])
        a["findings"][-1]["severity"] = "block"
        self.assertIn("severity 'block' must be warn for COLD-OBJECTION", self.rejected("coldread", a))
        PC.ingest("coldread", self.cold("no", "Too fiddly for a weeknight.", ["Costs money."], noact=True),
                  str(self.k.draft))
        res = PC.evaluate(self.k.piece)
        c = {x.name: x for x in res.conds}["cold reader would act"]
        self.assertEqual(c.detail, 'no, "Too fiddly for a weeknight."; could not restate 0 sentences')
        self.assertIn("coldread:cr001", {x.name: x for x in res.conds}["zero open block findings across the readers"]
                      .detail)


class Packs(_Base):
    def test_voice_pack_says_what_yes_means_and_shows_the_shapes(self):
        k = self.k
        text = PK.reader_pack("voice", str(k.draft), k.piece, k.store)
        self.assertIn("## How to answer", text)
        self.assertIn("`yes` means this reads like the author wrote it. It never means only that no rule rejects it.",
                      text)
        shape = json.loads(text[text.rindex("```json\n") + 8:text.rindex("\n```")])
        self.assertEqual(shape["overall"], {"answer": "yes|no|cannot tell", "confidence": "high|medium|low",
                                            "reasons": ["<one to three reasons, in your words>"],
                                            "corpus_gap": "<what the corpus lacks to tell, empty when it was enough>"})
        kinds = {f["id"]: f for f in shape["findings"]}
        self.assertEqual(kinds["v003"]["kind"], "register")
        self.assertNotIn("fix", kinds["v003"])
        self.assertEqual((kinds["v004"]["analogy"], kinds["v004"]["confidence"], kinds["v004"]["severity"]),
                         (True, "low", "warn"))
        self.assertEqual(shape["paragraphs"][0]["para"], 2)
        self.assertIn("`overall` is required.", text)
        ext = PK.reader_pack("external", str(k.draft), k.piece, k.store)
        self.assertIn("`overall` is required.", ext)

    def test_cold_pack_plain_copy_and_shape(self):
        k = self.k
        text = PK.reader_pack("cold", str(k.draft), k.piece, k.store)
        plain = text[text.index("## The draft\n"):text.index("## The draft with line numbers")]
        self.assertNotIn("<!--", plain)
        self.assertNotIn("A1", plain)
        self.assertIn("| Grit | Use |", plain)
        numbered = text[text.index("## The draft with line numbers"):]
        self.assertIn("<!-- A1 -->", numbered, "the numbered copy keeps every line for citing")
        shape = json.loads(text[text.rindex("```json\n") + 8:text.rindex("\n```")])
        self.assertEqual([f["code"] for f in shape["findings"]],
                         ["COLD-STOPPED", "COLD-NOACT", "COLD-OBJECTION", "COLD-UNPARSEABLE"])
        self.assertEqual(shape["findings"][1]["severity"], "block")
        self.assertIn("what_worked", shape["answers"])

    def test_plain_copy(self):
        self.assertEqual(PK.plain_copy("a\n<!-- A1 -->\nb <!-- x --> c\n<!-- two\nlines -->\nd\n"), "a\nb  c\nd\n")


class ValidateOrder(_Base):
    def test_approval_line_comes_first(self):
        r = self.pv("brief", "validate", "--piece", "whetstone")
        self.assertTrue(r.stdout.splitlines()[0].startswith("approval: approved "), r.stdout)
        b = self.k.piece.brief()
        b["goal"] = ""
        self.k.write_brief(b)
        r = self.pv("brief", "validate", "--piece", "whetstone")
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], "approval: does not count, the brief changed after it was approved")
        self.assertEqual(lines[1], "error: goal must be a non-empty string")


if __name__ == "__main__":
    unittest.main()
