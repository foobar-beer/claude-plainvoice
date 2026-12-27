"""The fifth review: an overall answer that agrees with its paragraphs, the external reader's answer beside the
voice reader's, must facts that a reader cannot pad, call-outs that follow the brief, stricter brief validation
and author text that reaches a terminal or a pack only in printable form."""

import contextlib
import copy
import io
import json
import os
import re
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import cli
from plainvoice import pack as PK
from plainvoice import piece as PC
from plainvoice.safetext import PATH_SHOWN, printable
from plainvoice.voice import PvError

OVERALL = "the voice reader says the draft sounds like the author"
MUST = "every must fact carried by the draft"
AGREE = "the two voice readers agree"
STANCE = [{"id": "O1", "claim": "A pull-through sharpener ruins a good knife.",
           "quote": "those pull-through things chew the edge up", "ref": "conversation"}]


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)

    def rejected(self, inst, art):
        with self.assertRaises(PC.Rejected) as cm:
            if inst == "external":
                self.k.ingest_external(art)
            else:
                PC.ingest(inst, art, str(self.k.draft))
        return "\n".join(cm.exception.problems)

    def conds(self):
        return {c.name: c for c in PC.evaluate(self.k.piece).conds}

    def para(self, a, n):
        return next(p for p in a["paragraphs"] if p["para"] == n)

    def finding(self, needle, **kw):
        k = self.k
        f = {"id": "v009", "code": "VOICE-READ", "severity": "block", "line": k.line_of(needle), "excerpt": needle,
             "message": "The author would not say it this way.", "evidence": [k.dev_flag["id"]],
             "fix": needle + " today", "status": "open"}
        f.update(kw)
        return f

    def rebrief(self, edit, approve=True):
        b = self.k.piece.brief()
        edit(b)
        b["approval"] = None
        self.k.write_brief(b)
        if approve:
            PC.approve_brief(self.k.piece, "Yes, that is the brief.")
        return b

    def validate(self, edit):
        b = copy.deepcopy(self.k.piece.brief())
        edit(b)
        return PC.validate_brief(b, self.k.root, self.k.store)


class OverallAgreesWithParagraphs(_Base):
    def test_yes_with_a_no_paragraph_is_refused(self):
        a = self.k.artifact("voice")
        a["findings"].append(self.finding("Hold the blade"))
        self.para(a, 6).update(would_author_write_it="no", why="It instructs where the author narrates.")
        self.assertIn("overall.answer is yes, but paragraph 6 says no; a draft holding a paragraph the author would "
                      "not write is not a yes", self.rejected("voice", a))
        a["overall"]["answer"] = "no"
        PC.ingest("voice", a, str(self.k.draft))
        c = self.conds()[OVERALL]
        self.assertFalse(c.ok)
        self.assertTrue(c.detail.startswith("no, confidence medium, 2 of 3 paragraphs yes, 1 no (paragraph 6), "
                                            "because "), c.detail)

    def test_more_than_a_third_cannot_tell_is_refused(self):
        a = self.k.artifact("voice")
        for n in (2, 4):
            self.para(a, n).update(would_author_write_it="cannot tell", why="The corpus has no passage like it.")
        self.assertIn("overall.answer is yes, but 2 of 3 prose paragraphs are cannot tell, more than a third, so "
                      "the honest overall is cannot tell", self.rejected("voice", a))
        self.para(a, 2).update(would_author_write_it="yes")
        PC.ingest("voice", a, str(self.k.draft))
        c = self.conds()[OVERALL]
        self.assertTrue(c.ok, c.detail)
        self.assertEqual(c.detail, "yes, confidence medium, 2 of 3 paragraphs yes, 1 cannot tell (paragraph 4), "
                                   "because the steps carry their reasons the way the sink-stone notes do.")

    def test_low_confidence_yes_is_refused(self):
        a = self.k.artifact("voice")
        a["overall"]["confidence"] = "low"
        self.assertIn("overall.answer is yes with confidence low; a low-confidence yes is cannot tell",
                      self.rejected("voice", a))

    def test_the_external_reader_is_held_to_the_same(self):
        a = self.k.external()
        self.para(a, 4).update(would_author_write_it="cannot tell", why="No passage to compare.")
        self.para(a, 6).update(would_author_write_it="cannot tell", why="No passage to compare.")
        self.assertIn("more than a third", self.rejected("external", a))

    def test_findings_and_audit_status_show_the_paragraphs(self):
        k = self.k
        a = k.artifact("voice")
        self.para(a, 4).update(would_author_write_it="cannot tell", why="The corpus has no passage about soaking.")
        PC.ingest("voice", a, str(k.draft))
        line = ("overall voice answer yes, confidence medium, 2 of 3 paragraphs yes, 1 cannot tell (paragraph 4), "
                "because the steps carry their reasons the way the sink-stone notes do.")
        out = K.unwrap(self.pv("findings", "--draft", k.draft).stdout)
        self.assertEqual(out[:2], [line, "  paragraph 4 cannot tell - The corpus has no passage about soaking."])
        self.assertIn(line, self.pv("audit", "status", "--draft", k.draft).stdout.splitlines())


class ExternalOverall(_Base):
    def setUp(self):
        super().setUp()
        self.k.store.dial_set("external.enabled", True)

    def ext(self, **overall):
        a = self.k.external()
        a["overall"].update(overall)
        if overall.get("answer") == "no":
            a["findings"].append(dict(self.finding("Hold the blade"), id="x009"))
            self.para(a, 6)["would_author_write_it"] = "no"
        self.k.ingest_external(a)
        return a

    def test_gate_line_prints_the_answer(self):
        self.ext(confidence="high")
        c = self.conds()["external reader ok"]
        self.assertTrue(c.ok, c.detail)
        self.assertTrue(c.detail.startswith("ok, answer yes, confidence high, 3 of 3 paragraphs yes; "), c.detail)
        c = self.conds()[AGREE]
        self.assertEqual((c.ok, c.detail), (True, "voice yes, external yes"))

    def test_disagreement_fails_until_the_author_waives_it(self):
        k = self.k
        self.ext(answer="no", confidence="high", reasons=["The steps read like a manual."])
        c = self.conds()[AGREE]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "voice yes with confidence medium, external no with confidence high; settle it "
                                   "in the draft or run pv waive external:disagree")
        r = self.pv("gate", "--draft", k.draft)
        self.assertIn("FAIL  the two voice readers agree (voice yes with confidence medium, external no", r.stdout)
        r = self.pv("waive", "external:disagree", "--quote", "I read it and it is mine.", "--draft", k.draft)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = PC.evaluate(k.piece)
        c = {x.name: x for x in res.conds}[AGREE]
        self.assertTrue(c.ok, c.detail)
        self.assertEqual('waived by the author: voice yes, external no, with the words "I read it and it is mine."',
                         c.detail)
        self.assertIn("external:disagree", [w["id"] for w in res.waivers])
        with self.assertRaises(PvError):
            PC.waive("external:disagree", "I read it and it is mine.", str(k.draft))
        # A new external answer is a new disagreement, so the old waiver no longer covers it.
        self.ext(answer="no", confidence="medium", reasons=["Another reason."])
        self.assertFalse(self.conds()[AGREE].ok)

    def test_nothing_to_waive_when_they_agree(self):
        self.ext()
        with self.assertRaises(PvError) as cm:
            PC.waive("external:disagree", "I read it and it is mine.", str(self.k.draft))
        self.assertIn("do not differ on this draft (voice yes, external yes)", str(cm.exception))

    def test_overall_is_required(self):
        a = self.k.external()
        a.pop("overall")
        self.assertIn('overall must be {"answer", "confidence", "reasons", "corpus_gap"}', self.rejected("external", a))

    def test_not_required_changes_nothing(self):
        self.k.store.dial_set("external.enabled", False)
        self.assertNotIn(AGREE, self.conds())


class MustFacts(_Base):
    def test_a_unit_cites_at_most_three_ids(self):
        k = self.k
        art = k.artifact("facts")
        # map[0] is the draft's title, which names no facts, so the first sentence.
        art["map"][1]["facts"] = ["F1", "F2", "F3", "F4"]
        self.assertIn("map[1] (unit %d) cites 4 ids, more than 3. A sentence that states four facts is a list; "
                      "split it or cite what it states" % art["map"][1]["unit"], self.rejected("facts", art))
        art["map"][1]["facts"] = ["F1", "F2", "F3"]
        PC.ingest("facts", art, str(k.draft))

    def drop_f3(self, art):
        for e in art["map"]:
            if e["facts"] == ["F3"]:
                e["facts"] = ["F1"]
        return art

    def missing(self, **kw):
        k = self.k
        f = {"id": "fx009", "code": "FACT-MISSING", "severity": "block", "line": k.line_of("Hold the blade"),
             "excerpt": "Hold the blade", "message": "The draft never gives the angle.", "evidence": ["F3"],
             "fix": None, "status": "open"}
        f.update(kw)
        return f

    def test_fact_missing_fails_the_must_condition(self):
        k = self.k
        art = self.drop_f3(k.artifact("facts"))
        art["findings"].append(self.missing())
        PC.ingest("facts", art, str(k.draft))
        c = self.conds()[MUST]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "F3 not carried by any supported unit; the facts reader reports F3 missing "
                                   "(facts:fx009)")

    def test_fact_missing_shape(self):
        k = self.k
        for kw, msg in (({"severity": "warn"}, "is FACT-MISSING, so its severity is block"),
                        ({"evidence": ["F1", "F3"]}, "is FACT-MISSING, so its evidence is exactly one id, the must "
                                                     "fact the draft leaves out (it holds 2 ids)"),
                        ({"evidence": ["F3", "Q1"]}, "is FACT-MISSING, so its evidence is exactly one id, the must "
                                                     "fact the draft leaves out (it holds 2 ids)"),
                        ({"evidence": ["F3", "F3"]}, "is FACT-MISSING, so its evidence is exactly one id, the must "
                                                     "fact the draft leaves out (it holds 2 ids)"),
                        ({"evidence": ["Q1"]}, "is FACT-MISSING, so its one evidence id must be a must fact of the "
                                               "brief; 'Q1' is not one")):
            art = self.drop_f3(k.artifact("facts"))
            art["findings"].append(self.missing(**kw))
            self.assertIn("finding fx009 " + msg, self.rejected("facts", art), kw)
        art = k.artifact("facts")
        art["findings"].append(self.missing())
        self.assertIn("finding fx009 reports F3 missing, but a supported unit of the map states it",
                      self.rejected("facts", art))
        art = self.drop_f3(k.artifact("facts"))
        art["findings"] += [self.missing(), self.missing(id="fx010")]
        self.assertIn("finding fx010 reports F3 missing a second time", self.rejected("facts", art))

    def test_a_may_fact_is_never_reported_missing(self):
        self.rebrief(lambda b: b["facts"][2].update(weight="may"))
        art = self.drop_f3(self.k.artifact("facts"))
        art["findings"].append(self.missing())
        self.assertIn("its one evidence id must be a must fact of the brief; 'F3' is not one", self.rejected("facts", art))

    def test_a_connective_unit_carries_no_fact(self):
        k = self.k
        art = k.artifact("facts")
        for e in art["map"]:
            if e["facts"] == ["F3"]:
                e.update({"class": "connective", "why": "A bridge."})
        k.store.dial_set("facts.connective_max_share", 0.25)
        k.store.dial_set("facts.connective_max_run", 2)
        PC.ingest("facts", art, str(k.draft))
        c = self.conds()[MUST]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "F3 not carried by any supported unit")

    def test_pack_says_what_support_means(self):
        text = PK.reader_pack("facts", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("A unit is supported by a fact only when the unit itself asserts what the fact's claim says. "
                      "Cite nothing the unit merely touches", text)
        self.assertIn("A must fact that no unit states is reported, never papered over. Raise one `FACT-MISSING` "
                      "finding", text)
        self.assertIn("`FACT-MISSING`", text.split("Finding `code` is one of ")[1].split("\n")[0])


class CallOuts(_Base):
    SHORT = staticmethod(lambda b: b.update(length={"min": 50, "max": 80}))
    LINE = "4 must facts in at most 80 words leaves 20 words per fact; mark some may or raise the length"
    PARA = ("nothing of the author's own to say, the draft will read as a paraphrase of its sources (person is "
            "first, with no fact of source type author and no stance item)")

    def test_approve_writer_pack_and_gate_say_it(self):
        k = self.k
        self.rebrief(self.SHORT, approve=False)
        r = self.pv("brief", "approve", "--piece", "whetstone", "--quote", "Yes, keep it that short.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[1], "NOTE " + self.LINE)
        r = self.pv("brief", "approve", "--piece", "whetstone")
        self.assertNotEqual(r.returncode, 0, "approval never goes without the author's words")
        self.assertEqual(self.pv("pack", "writer", "--piece", "whetstone").stdout.splitlines()[1], "NOTE " + self.LINE)
        self.assertIn(self.LINE, PC.evaluate(k.piece).info)
        self.assertIn("INFO  " + self.LINE, self.pv("gate", "--draft", k.draft).stdout)

    def test_paraphrase_follows_the_brief(self):
        def own_nothing(b):
            b["facts"][1]["source"].update(type="doc", ref="docs/whetstone-notes.md",
                                           quote="A 1000 grit stone restores a dull edge in about ten minutes.")
        self.rebrief(own_nothing, approve=False)
        r = self.pv("brief", "approve", "--piece", "whetstone", "--quote", "Yes, that is the brief.")
        self.assertEqual(r.stdout.splitlines()[1], "NOTE " + self.PARA)
        self.assertIn(self.PARA, PC.evaluate(self.k.piece).info)
        self.rebrief(lambda b: b.update(stance=STANCE))
        self.assertNotIn(self.PARA, PC.evaluate(self.k.piece).info)

    def test_no_note_when_nothing_applies(self):
        self.assertEqual(PC.brief_callouts(self.k.piece.brief()), [])
        self.assertFalse(self.pv("pack", "writer", "--piece", "whetstone").stdout.splitlines()[1].startswith("NOTE"))


class BriefValidation(_Base):
    def test_derived_from_needs_three_words(self):
        errs, _ = self.validate(lambda b: b["requirements"][0].update(origin="derived", **{"from": "show angle"}))
        self.assertIn("requirement Q1 from must hold at least 3 different words of the author's own, like any quote",
                      errs)
        errs, _ = self.validate(lambda b: b["requirements"][0].update(origin="derived",
                                                                      **{"from": "show the angle"}))
        self.assertEqual(errs, [])

    def test_all_may_warns(self):
        _, warns = self.validate(lambda b: [f.update(weight="may") for f in b["facts"]])
        self.assertIn("no fact is required, so the gate checks none; make the facts the piece cannot do without must",
                      warns)

    def test_weight_on_stance_and_origin_on_a_fact(self):
        errs, _ = self.validate(lambda b: b.update(stance=[dict(STANCE[0], weight="may")]))
        self.assertIn("stance O1 carries weight, but a stance item is the author's own and the writer always uses "
                      "it; remove weight", errs)
        errs, _ = self.validate(lambda b: b["facts"][0].update(origin="author"))
        self.assertIn("fact F1 carries origin, but a fact says where it comes from in source; remove origin", errs)

    def test_may_fact_in_or_out_of_the_outline_is_silent(self):
        _, warns = self.validate(lambda b: b["facts"][3].update(weight="may"))
        self.assertEqual(warns, [])
        _, warns = self.validate(lambda b: (b["facts"][3].update(weight="may"), b["outline"][0]["facts"].remove("F4")))
        self.assertEqual(warns, [])
        _, warns = self.validate(lambda b: b["outline"][0]["facts"].remove("F4"))
        self.assertEqual(warns, ["fact F4 is in no outline section"])

    def test_priority_is_exactly_three_strings(self):
        for bad in (["voice", "facts", "voice", "length"], ["voice", "facts"], ["voice", "facts", 3],
                    ["voice", "facts", ["length"]], "voice", 3, {"voice": 1}):
            errs, _ = self.validate(lambda b: b.update(priority=bad))
            self.assertTrue([e for e in errs if e.startswith("priority must list voice, facts, length once each")],
                            (bad, errs))
            self.assertEqual(PC.priority({"priority": bad}), list(PC.DEFAULT_PRIORITY))

    def test_hidden_characters_are_refused_by_field(self):
        errs, _ = self.validate(lambda b: b["facts"][1].update(claim="The author soaks\nthe stone."))
        self.assertTrue([e for e in errs if e.startswith("facts[1].claim holds a control or invisible character "
                                                         "(U+000A)") and e.endswith(". The field is one line; only "
                                                         "facts.source.quote, stance.quote, assets.shows, "
                                                         "assets.capture, assets.content, assets.source.quote may "
                                                         "span lines")], errs)
        for ch in ("\x1b", "\x85", "\u2028", "\u2029", "\u202e", "\u2066", "\U000e0041", "\u200b"):
            errs, _ = self.validate(lambda b: b["facts"][1]["source"].update(quote="I soak it" + ch + " first."))
            self.assertTrue([e for e in errs if e.startswith("facts[1].source.quote holds a control or invisible "
                                                             "character (U+%04X)" % ord(ch))], (ch, errs))
        errs, _ = self.validate(lambda b: b["audience"]["insulted_by"].append("x\x07y"))
        self.assertIn("audience.insulted_by[1] holds a control or invisible character (U+0007), which the brief view "
                      "would hide; remove it", errs)


class Printable(unittest.TestCase):
    def test_new_blank_characters(self):
        for cp in (0x2061, 0x2062, 0x2063, 0x2064, 0x180E, 0xFFF9, 0xFFFA, 0xFFFB, 0x034F, 0x115F, 0x1160, 0x3164,
                   0xFFA0, 0xFE00, 0xFE0F, 0xE0100, 0xE01EF):
            self.assertEqual(printable("a" + chr(cp) + "b"), "a b", hex(cp))
        self.assertEqual(printable("a\U000e01f0b"), "a\U000e01f0b")

    def test_an_echoed_path_is_cut(self):
        k = K.Kit()
        try:
            long = "drafts/" + "x" * (PATH_SHOWN + 400) + ".md"
            r = run_pv("piece", "find", long, env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 2)
            self.assertIn("no piece owns drafts/xxx", r.stderr)
            shown = r.stderr.split("no piece owns ")[1].strip()
            self.assertLessEqual(len(shown), PATH_SHOWN)
            self.assertTrue(shown.endswith(" ..."), shown)
        finally:
            k.close()


class PackFences(_Base):
    def test_author_text_of_the_voice_is_fenced(self):
        text = PK.writer_pack(self.k.piece, self.k.store)
        blocks = fenced_spans(text)
        v = self.k.store.voice() or {}
        texts = [v.get("summary")] + [r.get("statement") for r in self.k.store.rules()] + [
            r.get("title") for r in self.k.store.rules()]
        texts += [i.get("why") for i in self.k.store.items() if i["_kind"] == "pair"]
        texts += [i.get("comment") for i in self.k.store.items() if i["_kind"] == "flag"]
        for t in filter(None, texts):
            for m in re.finditer(re.escape(t), text):
                self.assertTrue(any(a <= m.start() < b for a, b in blocks), t)
        self.assertNotIn("\nWhy: ", text)
        self.assertNotIn("\nComment: ", text)

    def test_a_pair_own_side_appears_once(self):
        # The own side of a teach pair is also corpus, marked from_pair in the index. A pack shows it as the pair.
        k = self.k
        own = next(i for i in k.store.items() if i["_kind"] == "pair" and i.get("own", "").startswith("Soak it"))
        norm = lambda t: " ".join(t.split())
        before = norm(PK.writer_pack(k.piece, k.store)).count(norm(own["own"]))
        index = json.loads(k.store.index_file.read_text(encoding="utf-8"))
        for e in index:
            if e["file"] == "pair-soak.own.md":
                e["from_pair"] = own["id"]
        k.store.index_file.write_text(json.dumps(index), encoding="utf-8")
        for text in (PK.writer_pack(k.piece, k.store), PK.reader_pack("voice", str(k.draft), k.piece, k.store)):
            self.assertEqual(norm(text).count(norm(own["own"])), 1)
            self.assertNotIn("### corpus:pair-soak.own.md", text)
        self.assertEqual(before, 2)
        # A core that has Store.corpus_for_packs decides for itself.
        k.store.corpus_for_packs = lambda: [e for e in k.store.eligible_corpus() if e["file"] == "sink-stones.md"]
        text = PK.writer_pack(k.piece, k.store)
        self.assertEqual(re.findall(r"^### corpus:(\S+)", text, re.M), ["sink-stones.md"])

    def test_requirements_evidence_names_stance(self):
        text = PK.reader_pack("requirements", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("Any id in it is a requirement (Q), fact (F), stance (O) or asset (A) id of the brief.", text)

    def test_banner_has_one_period(self):
        line = PK.writer_pack(self.k.piece, self.k.store).splitlines()[0]
        self.assertNotIn("..", line)
        self.assertNotIn('."', line)


class SurvivingMutants(_Base):
    def test_weak_no_needs_corpus_evidence_alone(self):
        a = self.k.artifact("voice")
        a["findings"].append(self.finding("Hold the blade", severity="warn", confidence="low",
                                          evidence=[a["paragraphs"][0]["compared_with"][0], self.k.dev_flag["id"]]))
        self.para(a, 6)["would_author_write_it"] = "no"
        a["overall"]["answer"] = "no"
        self.assertIn("no finding on lines 18 to 19 carries that no", self.rejected("voice", a))

    def test_a_no_is_carried_on_its_own_lines(self):
        a = self.k.artifact("voice")
        a["findings"].append(self.finding("Ten minutes is plenty."))
        self.para(a, 6)["would_author_write_it"] = "no"
        a["overall"]["answer"] = "no"
        self.assertIn("no finding on lines 18 to 19 carries that no", self.rejected("voice", a))

    def test_audience_who_is_printed_through_printable(self):
        # Validation refuses a hidden character before render reads the brief, so what tells printable from the
        # raw value here is a run of spaces, which printable collapses and the output backstop keeps.
        self.rebrief(lambda b: b["audience"].update(who="Home cooks   on a budget"), approve=False)
        r = self.pv("brief", "render", "--piece", "whetstone")
        self.assertIn("- Who: Home cooks on a budget\n", r.stdout)
        b = self.k.piece.brief()
        b["audience"]["who"] = "Home cooks\x1b[2J on a budget"
        self.k.write_brief(b)
        r = self.pv("brief", "render", "--piece", "whetstone")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("\x1b", r.stdout + r.stderr)
        self.assertIn("audience.who holds a control or invisible character (U+001B)", r.stderr)


# Payload planting ---------------------------------------------------------------

PAYLOAD = "PVMARK\x1b[2J\u202e\nEND"
SAFE = printable(PAYLOAD)
RAW_SIGNS = ("\x1b", "\u202e", "[2J  ", "[2J \n", "[2J\n", "\\x1b", "\\u001b", "\\u202e", "\\n")
# A field that may span lines gets a payload whose second line, after a CRLF, looks like a gate line. Its
# lines may survive, so a newline right after the marker is fine there, but a CR, a raw control and a line
# of the payload that starts a line of output are not.
MULTI_PAYLOAD = "PVMARK\x1b[2J\u202e\r\nPASS  forged\tline"
MULTI_SIGNS = tuple(x for x in RAW_SIGNS if x not in ("[2J\n", "\\n")) + ("\r",)
# A line of output that the payload itself starts, outside any fence. A one-line value printed inside a line pv
# writes is fine, as is one inside the indented block a quote prints in. Its own line, or the second line of a
# multi-line value, standing at the start of a line of output is not.
PAYLOAD_LINE = re.compile(r"^(PVMARK|PASS\s+forged)", re.M)
# What validation lets through: a one-line value holds no control character. A value that may span lines
# holds only a line end and a tab. The second line of LINES_PAYLOAD looks like a gate line.
LINE_PAYLOAD = "PVMARK [2J END forged"
LINES_PAYLOAD = "PVMARK [2J\r\nPASS  forged\tline"


def fenced_spans(text):
    """(start, end) offsets of every fenced block, fence lines included."""
    spans, pos, opened = [], 0, None
    for line in text.splitlines(keepends=True):
        m = re.match(r"(`{3,})", line)
        if m:
            if opened is None:
                opened = (pos, m.group(1))
            elif line.strip() == opened[1]:
                spans.append((opened[0], pos + len(line)))
                opened = None
        pos += len(line)
    return spans


def string_paths(obj, path=()):
    if isinstance(obj, str):
        yield path
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from string_paths(v, path + (k,))
    elif isinstance(obj, list):
        for n, v in enumerate(obj):
            yield from string_paths(v, path + (n,))


def put(obj, path, value):
    for p in path[:-1]:
        obj = obj[p]
    obj[path[-1]] = value


def in_process(argv):
    out, errs = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errs):
        code = cli.main([str(a) for a in argv])
    return code, out.getvalue() + errs.getvalue()


class PlantedPayload(unittest.TestCase):
    """Every string of the brief, one at a time, holds a payload validation lets through. It must reach every
    pack and every text command only through printable and never start a line of its own. In a pack it sits inside
    a fenced block. A payload with a hidden character never gets that far: test_piece_review6 shows every command
    refuses the brief."""

    def test_every_brief_field_reaches_output_only_through_printable(self):
        self.assertEqual(SAFE, "PVMARK [2J END")
        k = K.Kit()
        try:
            k.ingest_all()
            k.store.dial_set("external.enabled", True)
            base = k.piece.brief()
            base["stance"] = copy.deepcopy(STANCE)
            base["requirements"][0].update(origin="derived", **{"from": "people need the grit named"})
            base["facts"][3]["weight"] = "may"
            d = str(k.draft)
            packs = [["pack", "writer", "--piece", "whetstone"]] + [
                ["pack", "reader", "--piece", "whetstone", "--draft", d, "--for", f] for f in PK.FORS]
            texts = [["brief", "render", "--piece", "whetstone"], ["brief", "show", "--piece", "whetstone"],
                     ["brief", "validate", "--piece", "whetstone"], ["gate", "--draft", d],
                     ["findings", "--draft", d], ["audit", "status", "--draft", d],
                     ["piece", "length", "--piece", "whetstone"], ["piece", "list"],
                     ["brief", "approve", "--piece", "whetstone", "--quote", "Yes, that is the brief."]]
            paths = list(string_paths(base))
            self.assertGreater(len(paths), 50)
            paths = K.sample("a planted payload in every brief field", paths, 12)
            failures, reached = [], {}
            for path in paths:
                b = copy.deepcopy(base)
                field = ".".join(str(p) for p in path)
                multi = re.sub(r"\.\d+", "", field) in PC.MULTILINE_FIELDS
                put(b, path, LINES_PAYLOAD if multi else LINE_PAYLOAD)
                b["approval"] = None
                for argv in packs + texts:
                    k.write_brief(b)
                    code, out = in_process(argv)
                    if "internal error" in out or "Traceback" in out:
                        failures.append("%s: %s crashed: %s" % (field, " ".join(argv[:3]), out[-200:]))
                    if "\r" in out:
                        failures.append("%s: %s prints a CR" % (field, " ".join(argv[:3])))
                    spans = fenced_spans(out)
                    for m in PAYLOAD_LINE.finditer(out):
                        if not any(a <= m.start() < e for a, e in spans):
                            failures.append("%s: %s starts a line with the payload: %s" % (
                                field, " ".join(argv[:3]), out[m.start():out.find("\n", m.start())][:80]))
                    if "PVMARK" in out:
                        reached.setdefault(argv[1] if argv[0] == "pack" else argv[0], set()).add(field)
                    if argv in packs and code == 0:
                        for m in re.finditer("PVMARK|forged", out):
                            if not any(a <= m.start() < e for a, e in spans):
                                line = out[out.rfind("\n", 0, m.start()) + 1:out.find("\n", m.start())]
                                failures.append("%s: %s prints it outside a fence: %s" % (
                                    field, " ".join(argv[:5]), line[:120]))
            self.assertEqual(failures, [], "\n".join(sorted(set(failures))[:40]))
            # The check is only as good as what the payload reached. Most fields reach the writer pack, a reader
            # pack and the brief commands. The gate names only a few, such as ids.
            for where in ("writer", "reader", "brief"):
                self.assertGreater(len(reached.get(where, ())), len(paths) // 2, (where, len(reached.get(where, ()))))
        finally:
            k.close()


# Fuzz ----------------------------------------------------------------------------

WRONG = (None, 7, [1], {"x": 1})
# Fields where null is a legal value, so null is no wrong type for them.
NULL_OK = {("approval",), ("fix",), ("referenced_at",), ("person",)}
# Fields an instrument may leave out, so null stands for absent there.
NULL_OK_FOR = {"external": {("dispositions",)}}


def key_paths(obj, path=()):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path + (k,), v
            yield from key_paths(v, path + (k,))
    elif isinstance(obj, list):
        for n, v in enumerate(obj):
            yield path + (n,), v
            yield from key_paths(v, path + (n,))


def names(path):
    return [str(p) for p in path if isinstance(p, str)]


def distinct(bad):
    """One line per field shape, with list positions folded, so a report names each kind of failure once."""
    out = []
    for b in bad:
        key = re.sub(r"\.\d+", ".N", b.split(" (")[0].split(": ")[0])
        if key not in [re.sub(r"\.\d+", ".N", x.split(" (")[0].split(": ")[0]) for x in out]:
            out.append(b)
    return out


class Fuzz(unittest.TestCase):
    """Each field of a valid brief and of each valid artifact, replaced with null, a number, a list and a dict.
    Validation answers with a message naming the field, never with an exception."""

    def wrong_values(self, path, value, inst=None):
        for w in WRONG:
            if type(w) is type(value) or (w is None and (path[-1:] in NULL_OK
                                                         or path[-1:] in NULL_OK_FOR.get(inst, ()))):
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool) and isinstance(w, int):
                continue
            yield w

    def test_brief(self):
        k = K.Kit()
        try:
            base = k.piece.brief()
            base["stance"] = copy.deepcopy(STANCE)
            bad = []
            for path, value in list(key_paths(base)):
                for w in self.wrong_values(path, value):
                    b = copy.deepcopy(base)
                    put(b, path, w)
                    try:
                        errs, _ = PC.validate_brief(b, k.root, k.store)
                    except Exception as e:  # noqa: BLE001
                        bad.append("%s=%r raised %s: %s" % (".".join(map(str, path)), w, type(e).__name__, e))
                        continue
                    if not [e for e in errs if any(n in e for n in names(path))]:
                        bad.append("%s=%r: no error names it (%s)" % (".".join(map(str, path)), w, errs[:2]))
            self.assertEqual(distinct(bad), [], "\n".join(distinct(bad)))
        finally:
            k.close()

    def test_artifacts(self):
        k = K.Kit()
        try:
            k.ingest_all()
            ctx = PC.Ctx(k.piece, k.d(), k.store)
            bad = []
            for inst in ("voice", "facts", "requirements", "coldread", "external"):
                base = k.external() if inst == "external" else k.artifact(inst)
                problems, _ = PC.validate_artifact(inst, base, ctx)
                self.assertEqual(problems, [], inst)
                for path, value in list(key_paths(base)):
                    for w in self.wrong_values(path, value, inst):
                        a = copy.deepcopy(base)
                        put(a, path, w)
                        try:
                            problems, _ = PC.validate_artifact(inst, a, ctx)
                        except Exception as e:  # noqa: BLE001
                            bad.append("%s %s=%r raised %s: %s" % (inst, ".".join(map(str, path)), w,
                                                                    type(e).__name__, e))
                            continue
                        if not [p for p in problems if any(n in p for n in names(path))]:
                            bad.append("%s %s=%r: no problem names it (%s)" % (inst, ".".join(map(str, path)), w,
                                                                               problems[:2]))
            self.assertEqual(distinct(bad), [], "\n".join(distinct(bad)))
        finally:
            k.close()

    def test_check_artifact(self):
        # pv stores its own fresh run of pv check, so a field it does not compare is dropped, never kept.
        k = K.Kit()
        try:
            k.ingest_all()
            base = k.check_json()
            fresh = json.loads((k.piece.audit_dir(k.d().sha) / "check.json").read_text(encoding="utf-8"))
            bad = []
            for path, value in list(key_paths(base)):
                for w in self.wrong_values(path, value):
                    a = copy.deepcopy(base)
                    put(a, path, w)
                    field = ".".join(map(str, path))
                    try:
                        PC.ingest("check", a, str(k.draft))
                    except PC.Rejected as e:
                        if path[0] in ("schema", "draft_sha256", "findings") and \
                                not [p for p in e.problems if any(n in p for n in names(path))]:
                            bad.append("check %s=%r: no problem names it (%s)" % (field, w, e.problems[:1]))
                        continue
                    except Exception as e:  # noqa: BLE001
                        bad.append("check %s=%r raised %s: %s" % (field, w, type(e).__name__, e))
                        continue
                    stored = json.loads((k.piece.audit_dir(k.d().sha) / "check.json").read_text(encoding="utf-8"))
                    if {x: stored[x] for x in ("findings", "counts")} != {x: fresh[x] for x in ("findings", "counts")}:
                        bad.append("check %s=%r was stored as given" % (field, w))
            self.assertEqual(distinct(bad), [], "\n".join(distinct(bad)))
        finally:
            k.close()

    def test_cli_exit_codes(self):
        k = K.Kit()
        try:
            k.ingest_all()
            b = k.piece.brief()
            good = copy.deepcopy(b)
            b["audience"]["knows"] = 7
            b["approval"] = None
            k.write_brief(b)
            r = run_pv("brief", "validate", "--piece", "whetstone", env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("audience.knows", r.stdout)
            # Every other command refuses the brief with the same errors and exit 1.
            r = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("pv: error: audience.knows must be a non-empty string", r.stderr)
            k.write_brief(good)
            art = k.artifact("facts")
            art["map"][0]["facts"] = {"F1": True}
            p = k.tmp / "facts.json"
            p.write_text(json.dumps(art), encoding="utf-8")
            r = run_pv("audit", "ingest", "facts", p, "--draft", k.draft, env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("facts must be a list", r.stdout)
            self.assertNotIn("internal error", r.stdout + r.stderr)
        finally:
            k.close()


if __name__ == "__main__":
    unittest.main()
