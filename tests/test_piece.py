"""Piece workspace: brief, approval, ingest rejections, gate conditions, waivers and capture."""

import json
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import piece as PC
from plainvoice.voice import PvError


def first_line(kit, needle):
    return kit.line_of(needle)


# Each case breaks one thing in an otherwise valid artifact. The fragment must
# appear in the rejection, so the message names the field and what was expected.

def _f(art, **kw):
    art["findings"][0].update(kw)
    return art


def _dup_finding(k, a):
    a["findings"].append(dict(a["findings"][0]))
    return a


def _block_on(k, a, needle, code="VOICE-READ", evidence=None, severity="block"):
    line = k.line_of(needle)
    a["findings"].append({"id": "v009", "code": code, "severity": severity, "line": line, "excerpt": needle,
                          "message": "m", "evidence": evidence or [k.dev_flag["id"]], "fix": needle + " fixed",
                          "status": "open"})
    return a


def _defect(k, a, severity):
    """The first candidate marked defect, with a finding of the given severity on its text."""
    c = k.ctx().candidates()[0]
    a["dispositions"][0].update(verdict="defect", evidence=[k.dev_flag["id"]])
    return _block_on(k, a, c["excerpt"], code=c["code"], severity=severity)


def _para_no_with(k, a, severity):
    """The paragraph holding "Hold the blade" answered no, with one finding of the given severity in it."""
    d = k.d()
    line = k.line_of("Hold the blade")
    para = next(p for p, (lo, hi) in d.paragraphs().items() if lo <= line <= hi)
    n = next(i for i, p in enumerate(a["paragraphs"]) if p["para"] == para)
    a["paragraphs"][n]["would_author_write_it"] = "no"
    return _block_on(k, a, "Hold the blade", severity=severity)


def _para(a, n=0, **kw):
    a["paragraphs"][n].update(kw)
    return a


def _map(a, n=0, **kw):
    a["map"][n].update(kw)
    return a


def _unit_number(k, kind):
    return next(u.n for u in k.d().doc.units if u.kind == kind)


def _fact_finding(k, a, cls, code):
    u = k.d().map_units()[0]
    a["map"][0]["class"] = cls
    a["map"][0]["facts"] = []
    return a


def _cold_stop(k, a, with_finding):
    line = k.line_of("Hold the blade")
    a["answers"]["where_i_stopped_caring"] = [{"line": line, "why": "Too many strokes."}]
    if with_finding:
        a["findings"].append({"id": "cr001", "code": "COLD-STOPPED", "severity": "warn", "line": line,
                              "excerpt": "Hold the blade", "message": "m", "evidence": [], "fix": None,
                              "status": "open"})
    return a


def _req(a, n=0, **kw):
    a["requirements"][n].update(kw)
    return a


def _asset(a, n=0, **kw):
    a["assets"][n].update(kw)
    return a


REJECTIONS = [
    # name, instrument, mutate(kit, artifact) -> artifact, expected fragment
    ("not_an_object", "voice", lambda k, a: [a], "must be a JSON object"),
    ("schema", "voice", lambda k, a: dict(a, schema="plainvoice.audit.v0"), "schema 'plainvoice.audit.v0' must be"),
    ("instrument_mismatch", "facts", lambda k, a: dict(a, instrument="voice"), "instrument 'voice' must be facts"),
    ("sha_malformed", "voice", lambda k, a: dict(a, draft_sha256="abc"), "must be the 64 hex characters"),
    ("sha_stale", "voice", lambda k, a: dict(a, draft_sha256="0" * 64), "belongs to another version of the draft"),
    ("reader_missing", "voice", lambda k, a: dict(a, reader="opus"), 'reader must be {"kind": "agent"'),
    ("reader_kind", "voice", lambda k, a: dict(a, reader={"kind": "external", "model": "m"}),
     "reader.kind 'external' must be agent or tool"),
    ("reader_kind_external", "external", lambda k, a: dict(a, reader={"kind": "agent", "model": "m"}),
     "reader.kind 'agent' must be external"),
    ("reader_model", "voice", lambda k, a: dict(a, reader={"kind": "agent", "model": ""}), "reader.model must name"),
    ("findings_not_list", "voice", lambda k, a: dict(a, findings={}), "findings must be a list"),
    ("finding_not_object", "voice", lambda k, a: dict(a, findings=["v001"]), "findings[0] must be an object"),
    ("finding_id_prefix", "voice", lambda k, a: _f(a, id="q001"), "id 'q001' must be v followed by digits"),
    ("finding_id_prefix_facts", "facts", lambda k, a: dict(a, findings=[{
        "id": "f001", "code": "FACT-FILLER", "severity": "block", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": ["F1"], "fix": None, "status": "open"}]), "id 'f001' must be fx followed"),
    ("finding_id_duplicate", "voice", _dup_finding, "id v001 is used twice"),
    ("finding_code_voice", "voice", lambda k, a: _f(a, code="FACT-FILLER"),
     "code 'FACT-FILLER' is not accepted for voice (expected VOICE-READ or a pv check code)"),
    ("finding_code_facts", "facts", lambda k, a: dict(a, findings=[{
        "id": "fx001", "code": "VOICE-READ", "severity": "block", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": ["F1"], "fix": None, "status": "open"}]),
     "code 'VOICE-READ' is not accepted for facts (expected FACT-UNSUPPORTED"),
    ("finding_severity", "voice", lambda k, a: _f(a, severity="candidate"), "severity 'candidate' must be block or warn"),
    ("finding_severity_coldread", "coldread", lambda k, a: dict(a, findings=[{
        "id": "cr001", "code": "COLD-DOUBT", "severity": "block", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": [], "fix": None, "status": "open"}]), "severity 'block' must be warn"),
    ("finding_line_type", "voice", lambda k, a: _f(a, line="12"), "line '12' must be a line number"),
    ("finding_line_zero", "voice", lambda k, a: _f(a, line=0), "line 0 must be a line number of 1 or more"),
    ("finding_line_past_end", "voice", lambda k, a: _f(a, line=999), "line 999 is past the end of the draft"),
    ("finding_excerpt_empty", "voice", lambda k, a: _f(a, excerpt="  "), "excerpt must be the text copied"),
    ("finding_excerpt_wrong_line", "voice", lambda k, a: _f(a, line=1),
     'excerpt "I soak the stone in water" is not on line 1. It starts on line'),
    ("finding_excerpt_whitespace", "voice", lambda k, a: _f(a, excerpt="I soak  the stone in water"),
     "only with whitespace or line breaks changed"),
    ("finding_excerpt_absent", "voice", lambda k, a: _f(a, excerpt="I never soak the stone"), "is not in the draft"),
    ("finding_message", "voice", lambda k, a: _f(a, message=""), "message must say what is wrong"),
    ("finding_evidence_type", "voice", lambda k, a: _f(a, evidence="p0002"), "evidence must be a list of id strings"),
    ("finding_evidence_empty_voice", "voice", lambda k, a: _f(a, evidence=[]),
     "evidence is empty; every voice finding cites at least one rule, pair, flag or corpus line"),
    ("finding_evidence_empty_facts", "facts", lambda k, a: dict(a, findings=[{
        "id": "fx001", "code": "FACT-OVERSTATED", "severity": "block", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": [], "fix": None, "status": "open"}]),
     "evidence is empty; every facts finding cites at least one fact, stance, requirement or asset id"),
    ("finding_evidence_empty_external", "external", lambda k, a: _f(a, evidence=[]),
     "evidence is empty; every external finding cites"),
    ("evidence_unknown_rule", "voice", lambda k, a: _f(a, evidence=["r-made-up"]),
     "evidence r-made-up is not a rule in the voice store"),
    ("evidence_unknown_pair", "voice", lambda k, a: _f(a, evidence=["p0099"]), "evidence p0099 is not a pair"),
    ("evidence_unknown_flag", "voice", lambda k, a: _f(a, evidence=["f0099"]), "evidence f0099 is not a flag"),
    ("evidence_bad_form", "voice", lambda k, a: _f(a, evidence=["F1"]),
     "evidence F1 is not a rule id (r-...), pair id (p0001), flag id (f0001) or corpus:<file>#<quoted words>"),
    ("evidence_corpus_file", "voice", lambda k, a: _f(a, evidence=["corpus:nope.md#I keep"]),
     "names corpus file nope.md, which is not a confirmed corpus file"),
    ("evidence_corpus_quote", "voice", lambda k, a: _f(a, evidence=["corpus:sink-stones.md#I keep three stones"]),
     "which is not in corpus file sink-stones.md"),
    ("evidence_corpus_no_hash", "voice", lambda k, a: _f(a, evidence=["corpus:sink-stones.md"]),
     "must be corpus:<file>#<words quoted from that file>"),
    ("evidence_brief_unknown", "facts", lambda k, a: dict(a, findings=[{
        "id": "fx001", "code": "FACT-OVERSTATED", "severity": "warn", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": ["F9"], "fix": None, "status": "open"}]),
     "evidence F9 is not a fact, stance, requirement or asset id of the brief"),
    ("evidence_brief_unknown_requirements", "requirements", lambda k, a: dict(a, findings=[{
        "id": "q001", "code": "REQ-AVOID", "severity": "block", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": ["Q7"], "fix": None, "status": "open"}]),
     "evidence Q7 is not a fact, stance, requirement or asset id of the brief"),
    ("fix_missing_voice", "voice", lambda k, a: _f(a, fix=None), "fix must hold the full replacement text"),
    ("fix_empty_without_delete", "voice", lambda k, a: _f(a, fix=""),
     'or the finding carries "delete": true with fix "" when the sentence should go'),
    ("delete_with_fix_text", "voice", lambda k, a: _f(a, delete=True),
     'has "delete": true, so fix must be the empty string ""'),
    ("delete_not_boolean", "voice", lambda k, a: _f(a, delete="yes", fix=""), "delete 'yes' must be true or left out"),
    ("delete_with_fix_text_external", "external", lambda k, a: _f(a, delete=True),
     'has "delete": true, so fix must be the empty string ""'),
    ("fix_type_facts", "facts", lambda k, a: dict(a, findings=[{
        "id": "fx001", "code": "FACT-OVERSTATED", "severity": "warn", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": ["F1"], "fix": 3, "status": "open"}]), "fix must be null or the replacement"),
    ("fix_unchanged", "voice", lambda k, a: _f(a, fix="I soak the stone in water"), "fix is the excerpt unchanged"),
    ("status_waived", "voice", lambda k, a: _f(a, status="waived"), "status 'waived' must be open; only pv waive"),
    # Voice dispositions.
    ("dispositions_not_list", "voice", lambda k, a: dict(a, dispositions={}), "dispositions must be a list"),
    ("disposition_not_object", "voice", lambda k, a: dict(a, dispositions=["c001"]), "dispositions[0] must be an object"),
    ("disposition_unknown", "voice", lambda k, a: dict(a, dispositions=a["dispositions"] + [
        {"candidate": "c077", "verdict": "ok", "why": "w", "evidence": []}]),
     "candidate 'c077' is not a candidate in pv check of this draft (candidates are c001"),
    ("disposition_twice", "voice", lambda k, a: dict(a, dispositions=a["dispositions"] * 2),
     "candidate c001 is dispositioned twice"),
    ("disposition_verdict", "voice", lambda k, a: dict(a, dispositions=[dict(a["dispositions"][0], verdict="fine")]),
     "verdict 'fine' must be defect or ok"),
    ("disposition_why", "voice", lambda k, a: dict(a, dispositions=[dict(a["dispositions"][0], why="")]),
     "why must give the reason for the verdict"),
    ("disposition_evidence_type", "voice",
     lambda k, a: dict(a, dispositions=[dict(a["dispositions"][0], evidence="p0002")]),
     "evidence must be a list of ids (it may be empty)"),
    ("disposition_evidence_unknown", "voice",
     lambda k, a: dict(a, dispositions=[dict(a["dispositions"][0], evidence=["p0042"])]),
     "dispositions[0] (c001) evidence p0042 is not a pair"),
    ("disposition_defect_without_finding", "voice",
     lambda k, a: dict(a, dispositions=[dict(a["dispositions"][0], verdict="defect")]),
     "says defect, but no block finding covers the candidate's text on line"),
    ("disposition_defect_with_warn_only", "voice", lambda k, a: _defect(k, a, "warn"),
     "says defect, but no block finding covers the candidate's text on line"),
    ("dispositions_missing", "voice", lambda k, a: dict(a, dispositions=[]), "dispositions is missing c001"),
    # Voice paragraphs.
    ("paragraphs_not_list", "voice", lambda k, a: dict(a, paragraphs=None), "paragraphs must be a list"),
    ("paragraph_not_object", "voice", lambda k, a: dict(a, paragraphs=[3] + a["paragraphs"][1:]),
     "paragraphs[0] must be an object"),
    ("paragraph_index", "voice", lambda k, a: _para(a, 0, para=99), "para 99 is not a prose paragraph of this draft"),
    ("paragraph_twice", "voice", lambda k, a: dict(a, paragraphs=a["paragraphs"] + [a["paragraphs"][0]]),
     "(para 2) is listed twice"),
    ("paragraph_read", "voice", lambda k, a: _para(a, 0, read=False), "read must be true"),
    ("paragraph_verdict", "voice", lambda k, a: _para(a, 0, would_author_write_it="maybe"),
     "would_author_write_it 'maybe' must be yes, no or cannot tell"),
    ("paragraph_why", "voice", lambda k, a: _para(a, 0, why=""), "why must say what the compared passages do"),
    ("paragraph_compared_type", "voice", lambda k, a: _para(a, 0, compared_with="corpus:x"),
     "compared_with must be a list of corpus:<file>#<first words of the passage>"),
    ("paragraph_compared_prefix", "voice", lambda k, a: _para(a, 0, compared_with=["sink-stones.md#I keep"]),
     "must start with corpus:"),
    ("paragraph_compared_file", "voice",
     lambda k, a: _para(a, 0, compared_with=["corpus:ghost.md#I keep", a["paragraphs"][0]["compared_with"][1]]),
     "names corpus file ghost.md, which is not a confirmed corpus file"),
    ("paragraph_compared_same_passage", "voice",
     lambda k, a: _para(a, 0, compared_with=["corpus:sink-stones.md#I keep two stones",
                                             "corpus:sink-stones.md#a coarse one for the knives"]),
     "compared_with names 1 distinct passage; the corpus has"),
    ("paragraph_no_without_finding", "voice", lambda k, a: _para(a, 0, would_author_write_it="no"),
     "says the author would not write it, but no finding on lines 3 to 4 carries that no"),
    ("paragraph_no_with_warn_only", "voice", lambda k, a: _para_no_with(k, a, "warn"),
     "says the author would not write it, but no finding on lines"),
    ("paragraphs_missing", "voice", lambda k, a: dict(a, paragraphs=a["paragraphs"][1:]), "paragraphs is missing para 2"),
    # Facts map.
    ("map_not_list", "facts", lambda k, a: dict(a, map={}), "map must be a list"),
    ("map_not_object", "facts", lambda k, a: dict(a, map=[1] + a["map"][1:]), "map[0] must be an object"),
    ("map_unit_unknown", "facts", lambda k, a: _map(a, 0, unit=500), "unit 500 is not a unit number of this draft"),
    # Unit 1 is the seven-word heading of the kit draft: a heading is mapped and this one is too long to be a label.
    ("map_heading_too_long_for_structure", "facts",
     lambda k, a: _map(a, 0, **{"class": "structure", "facts": [], "why": "page title"}),
     "is structure, but a label of more than 6 words states something, map it as a unit"),
    ("map_unit_twice", "facts", lambda k, a: dict(a, map=a["map"] + [a["map"][0]]), "is mapped twice"),
    ("map_text_sha", "facts", lambda k, a: _map(a, 0, text_sha="ab" * 32), "text_sha abababababab does not match"),
    ("map_class", "facts", lambda k, a: _map(a, 0, **{"class": "true"}), "class 'true' must be one of supported"),
    ("map_facts_type", "facts", lambda k, a: _map(a, 0, facts="F1"), "facts must be a list of fact or stance ids"),
    ("map_fact_unknown", "facts", lambda k, a: _map(a, 0, facts=["F8"]), "names 'F8', which is neither a fact nor a stance item of the brief"),
    ("map_supported_empty", "facts", lambda k, a: _map(a, 1, facts=[]),
     "is supported, so facts must name the fact or stance ids"),
    ("map_connective_why", "facts", lambda k, a: _map(a, 0, **{"class": "connective"}),
     "is connective, so why must say why"),
    ("map_bad_class_without_finding", "facts", lambda k, a: _fact_finding(k, a, "filler", "FACT-FILLER"),
     "is classed filler, but no FACT-FILLER finding sits on line"),
    ("map_missing_unit", "facts", lambda k, a: dict(a, map=a["map"][1:]), "map is missing unit 1"),
    # Requirements.
    ("requirements_not_list", "requirements", lambda k, a: dict(a, requirements=None), "requirements must be a list"),
    ("requirement_not_object", "requirements", lambda k, a: dict(a, requirements=["Q1"]),
     "requirements[0] must be an object"),
    ("requirement_unknown", "requirements", lambda k, a: _req(a, 0, id="Q9"),
     "id 'Q9' is not a requirement of the brief (the brief has Q1, Q2)"),
    ("requirement_twice", "requirements", lambda k, a: dict(a, requirements=a["requirements"] + [a["requirements"][0]]),
     "(Q1) is listed twice"),
    ("requirement_met_type", "requirements", lambda k, a: _req(a, 0, met="yes"), "met must be true or false"),
    ("requirement_where_type", "requirements", lambda k, a: _req(a, 0, where="3"), "where must be a list of line"),
    ("requirement_where_range", "requirements", lambda k, a: _req(a, 0, where=[400]), "where names line 400, outside"),
    ("requirement_met_without_where", "requirements", lambda k, a: _req(a, 0, where=[]),
     "is met, so where must list the lines"),
    ("requirement_why", "requirements", lambda k, a: _req(a, 0, why=""), "why must give one sentence of reason"),
    ("requirement_unmet_without_finding", "requirements", lambda k, a: _req(a, 1, met=False),
     "(Q2) is not met, so a REQ-UNMET finding must cite Q2"),
    ("requirement_missing", "requirements", lambda k, a: dict(a, requirements=a["requirements"][:1]),
     "requirements is missing Q2"),
    ("assets_not_list", "requirements", lambda k, a: dict(a, assets="A1"), "assets must be a list"),
    ("asset_not_object", "requirements", lambda k, a: dict(a, assets=["A1"] + a["assets"][1:]),
     "assets[0] must be an object"),
    ("asset_unknown", "requirements", lambda k, a: _asset(a, 0, id="A7"), "id 'A7' is not an asset of the brief"),
    ("asset_twice", "requirements", lambda k, a: dict(a, assets=a["assets"] + [a["assets"][0]]), "(A1) is listed twice"),
    ("asset_referenced_at", "requirements", lambda k, a: _asset(a, 0, referenced_at=0),
     "referenced_at 0 must be a line of the draft or null"),
    ("asset_file_exists_type", "requirements", lambda k, a: _asset(a, 0, file_exists="yes"),
     "file_exists must be true or false"),
    ("asset_null_without_finding", "requirements", lambda k, a: _asset(a, 1, referenced_at=None),
     "(A2) has no reference, so a REQ-ASSET finding must cite A2"),
    ("asset_missing", "requirements", lambda k, a: dict(a, assets=a["assets"][:1]), "assets is missing A2"),
    # Cold read.
    ("cold_profile", "coldread", lambda k, a: dict(a, reader_profile=""), "reader_profile must say"),
    ("cold_answers_type", "coldread", lambda k, a: dict(a, answers=[]), "answers must be an object"),
    ("cold_about", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], what_is_it_about="")),
     "answers.what_is_it_about must be a non-empty string"),
    ("cold_learned_type", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], what_i_learned="soak")),
     "answers.what_i_learned must be a list of strings"),
    ("cold_stopped_type", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], where_i_stopped_caring={})),
     'answers.where_i_stopped_caring must be a list of {"line", "why"}'),
    ("cold_stopped_line", "coldread",
     lambda k, a: dict(a, answers=dict(a["answers"], what_i_did_not_believe=[{"line": 300, "why": "w"}])),
     "answers.what_i_did_not_believe[0] line 300 must be a line of the draft"),
    ("cold_stopped_why", "coldread",
     lambda k, a: dict(a, answers=dict(a["answers"], where_i_stopped_caring=[{"line": 1, "why": ""}])),
     "answers.where_i_stopped_caring[0] why must give the reason"),
    ("cold_stopped_without_finding", "coldread", lambda k, a: _cold_stop(k, a, False),
     "so a COLD-STOPPED finding must sit on line"),
    ("cold_stopped_entry_not_object", "coldread",
     lambda k, a: dict(a, answers=dict(a["answers"], where_i_stopped_caring=["line 3"])),
     'answers.where_i_stopped_caring[0] must be {"line", "why"}'),
    ("cold_would_act", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], would_i_act="probably")),
     "answers.would_i_act 'probably' must be yes or no"),
    ("cold_why", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], why="")),
     "answers.why must give the reason for would_i_act"),
    # External.
    ("external_status", "external", lambda k, a: dict(a, status="great"), "status 'great' must be one of ok"),
    ("external_detail_type", "external", lambda k, a: dict(a, detail=5), "detail must be a string"),
    ("external_detail", "external", lambda k, a: dict(a, status="inconclusive", findings=[], detail=""),
     "detail must say why the status is inconclusive"),
    ("external_findings_when_not_ok", "external", lambda k, a: dict(a, status="unavailable", detail="d"),
     "findings must be empty when the status is unavailable"),
    ("external_corpus_without_corpus", "external",
     lambda k, a: _f(a, evidence=["corpus:sink-stones.md#I keep two stones"]),
     "cites the corpus, which this pack did not hold"),
]


class _IngestBase(unittest.TestCase):

    def setUp(self):
        self.k = K.Kit()

    def tearDown(self):
        self.k.close()

    def assertRejected(self, inst, art, fragment):
        k = self.k
        log_before = k.piece.log_file.read_text(encoding="utf-8")
        with self.assertRaises(PC.Rejected) as cm:
            if inst == "external":
                k.ingest_external(art)
            else:
                PC.ingest(inst, art, str(k.draft))
        text = cm.exception.render()
        self.assertIn(fragment, text)
        self.assertTrue(text.startswith("rejected %s artifact" % inst))
        self.assertIn("nothing was stored", text)
        self.assertFalse((k.piece.audit_dir(k.d().sha) / ("%s.json" % inst)).exists())
        self.assertEqual(log_before, k.piece.log_file.read_text(encoding="utf-8"))
        return text


class IngestRejections(_IngestBase):
    """One test per rejection path. Each asserts the message and that nothing was stored."""


def _make(name, inst, mutate, fragment):
    def test(self):
        art = mutate(self.k, self.k.artifact(inst))
        self.assertRejected(inst, art, fragment)
    test.__name__ = "test_reject_%s" % name
    test.__doc__ = "%s ingest rejects: %s" % (inst, fragment)
    return test


for _case in REJECTIONS:
    setattr(IngestRejections, "test_reject_%s" % _case[0], _make(*_case))


class IngestRejectionsSpecial(_IngestBase):
    """Rejection paths that need the files on disk changed."""

    def test_reject_file_not_json(self):
        bad = self.k.tmp / "voice.json"
        bad.write_text("{not json", encoding="utf-8")
        r = run_pv("audit", "ingest", "voice", bad, "--draft", self.k.draft, env=self.k.env, cwd=self.k.root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("the file is not valid JSON", r.stdout)
        self.assertIn("nothing was stored", r.stdout)

    def test_reject_draft_missing(self):
        art = self.k.artifact("voice")
        self.k.draft.unlink()
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", art, str(self.k.draft))
        self.assertIn("does not exist", cm.exception.render())

    def test_reject_no_brief_for_facts(self):
        art = self.k.artifact("facts")
        self.k.piece.brief_file.unlink()
        self.assertRejected("facts", art, "has no brief, so facts ids cannot be checked")

    def test_reject_no_voice(self):
        import os
        art = self.k.artifact("voice")
        os.environ["PLAINVOICE_HOME"] = str(self.k.tmp / "empty-voice")
        self.assertRejected("voice", art, "no plainvoice 2 voice resolves")

    def test_reject_disposition_of_non_candidate(self):
        self.k.store.rule_add({"id": "r-burr", "title": "Burr", "statement": "Explain the burr.", "kind": "prefer",
                               "severity": "warn", "scope": "sentence",
                               "patterns": [{"regex": r"\bburr\b", "flags": "i", "note": ""}]})
        warn_id = next(f["id"] for f in self.k.ctx().check.findings if f["severity"] == "warn")
        art = self.k.artifact("voice")
        art["dispositions"].append({"candidate": warn_id, "verdict": "ok", "why": "w", "evidence": []})
        self.assertRejected("voice", art, "candidate %s is a warn finding in pv check, not a candidate" % warn_id)

    def test_reject_check_schema(self):
        cj = dict(self.k.check_json(), schema="plainvoice.audit.v1")
        self.assertRejected("check", cj, "must be plainvoice.check.v1, the output of pv check --json")

    def test_reject_check_sha(self):
        cj = dict(self.k.check_json(), draft_sha256="1" * 64)
        self.assertRejected("check", cj, "is not the current draft's")

    def test_reject_check_findings_differ(self):
        cj = self.k.check_json()
        cj["findings"] = []
        self.assertRejected("check", cj, "the findings differ from a fresh pv check")

    def test_reject_check_not_object(self):
        self.assertRejected("check", [], "the artifact must be the JSON object pv check --json prints")

    def test_reject_facts_excerpt_on_multiline_unit_first_line_ok(self):
        # A unit that wraps over two lines is quoted from its first line and ingest accepts that.
        k = self.k
        art = k.artifact("facts")
        u = next(u for u in k.d().map_units() if u.end_line > u.line)
        e = next(e for e in art["map"] if e["unit"] == u.n)
        e.update({"class": "unsupported", "facts": []})
        first = k.d().lines[u.line - 1]
        art["findings"] = [{"id": "fx001", "code": "FACT-UNSUPPORTED", "severity": "block", "line": u.line,
                            "excerpt": first[first.index(u.text[:12]):], "message": "m", "evidence": ["F1"],
                            "fix": None, "status": "open"}]
        PC.ingest("facts", art, str(k.draft))
        self.assertTrue((k.piece.audit_dir(k.d().sha) / "facts.json").exists())


class Acceptance(unittest.TestCase):
    """Valid artifacts the reader agents are told to write are accepted."""

    def setUp(self):
        self.k = K.Kit()

    def tearDown(self):
        self.k.close()

    def test_all_four_and_check_accepted(self):
        self.k.ingest_all()
        adir = self.k.piece.audit_dir(self.k.d().sha)
        for inst in ("check",) + PC.READERS:
            self.assertTrue((adir / ("%s.json" % inst)).is_file(), inst)
        self.assertTrue((adir / "draft.md").is_file())
        events = [json.loads(x)["event"] for x in self.k.piece.log_file.read_text().splitlines()]
        self.assertEqual(events.count("ingest"), 5)

    def test_defect_disposition_with_covering_finding(self):
        k = self.k
        art = k.artifact("voice")
        c = k.ctx().candidates()[0]
        art["dispositions"][0]["verdict"] = "defect"
        art["dispositions"][0]["evidence"] = [k.dev_flag["id"]]
        _block_on(k, art, "Ten minutes is plenty.", code=c["code"])
        PC.ingest("voice", art, str(k.draft))

    def test_requirement_finding_on_heading_with_empty_evidence(self):
        k = self.k
        art = k.artifact("requirements")
        art["findings"] = [{"id": "q001", "code": "REQ-INSULT", "severity": "block", "line": 1,
                            "excerpt": "# Sharpening a kitchen knife on a whetstone", "message": "m",
                            "evidence": [], "fix": None, "status": "open"}]
        PC.ingest("requirements", art, str(k.draft))

    def test_file_exists_is_recomputed(self):
        k = self.k
        art = k.artifact("requirements")
        art["assets"][1]["file_exists"] = False
        PC.ingest("requirements", art, str(k.draft))
        stored = json.loads((k.piece.audit_dir(k.d().sha) / "requirements.json").read_text())
        a2 = next(a for a in stored["pv"]["computed"] if a["id"] == "A2")
        self.assertIs(a2["file_exists"], True)
        self.assertIs(a2["reader_file_exists"], False)
        self.assertIs(next(a for a in stored["assets"] if a["id"] == "A2")["file_exists"], False)

    def test_crlf_draft_with_bom_round_trips(self):
        import hashlib
        k = self.k
        k.draft.write_bytes(b"\xef\xbb\xbf" + K.DRAFT.replace("\n", "\r\n").encode("utf-8"))
        k.ingest_all()
        stored = json.loads((k.piece.audit_dir(k.d().sha) / "check.json").read_text())
        self.assertEqual(stored["draft_sha256"], hashlib.sha256(k.draft.read_bytes()).hexdigest())
        self.assertNotIn("\r", PC.Draft(k.draft).numbered())
        # A byte order mark is U+FEFF, a zero-width character, which a piece draft may not hold (item 72): the
        # gate fails on that alone and passes the same draft saved without it.
        conds = PC.gate(k.piece)[0]
        self.assertEqual([c.line() for c in conds if not c.ok],
                         ["FAIL  the draft holds only what pv reads (line 1 starts with U+FEFF, a byte order mark; a "
                          "draft holds no zero-width character, so save the file as UTF-8 without a BOM)"])
        k.draft.write_bytes(K.DRAFT.replace("\n", "\r\n").encode("utf-8"))
        k.ingest_all()
        conds = PC.gate(k.piece)[0]
        self.assertTrue(all(c.ok for c in conds), [c.line() for c in conds if not c.ok])

    def test_delete_finding_accepted_and_shown(self):
        k = self.k
        art = k.artifact("voice")
        art["findings"][0].update(fix="", delete=True)
        PC.ingest("voice", art, str(k.draft))
        rows = PC.collect_findings(k.piece, k.d())[0]
        self.assertEqual(next(r for r in rows if r["id"] == "voice:v001")["repair"], "delete")
        r = run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertIn("    fix: delete the sentence", r.stdout)

    def test_replace_finding_shown_as_replacement(self):
        k = self.k
        k.ingest_all()
        r = run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertIn("    fix (replace with): I soak the stone in a bucket", r.stdout)

    def test_ingest_records_fingerprint_and_brief_sha(self):
        k = self.k
        k.ingest_all()
        for inst in PC.READERS:
            pv = json.loads((k.piece.audit_dir(k.d().sha) / ("%s.json" % inst)).read_text())["pv"]
            self.assertEqual(pv["voice_fingerprint"], PC.voice_fingerprint(k.store), inst)
            self.assertEqual(pv["brief_sha"], PC.brief_sha(k.piece.brief()), inst)

    def test_fingerprint_ignores_pairs_flags_and_corpus(self):
        k = self.k
        before = PC.voice_fingerprint(k.store)
        k.store.teach_add("Whetstones are a game changer for every kitchen.", comment="No.", labels=["lexicon"])
        k.store.teach_add("A knife that cuts is a knife you use.", rewrite="I use the sharp one.", comment="Plain.", labels=["lexicon"])
        extra = k.tmp / "paring.md"
        extra.write_text("I strop the paring knife on an old belt after the fine stone.\n", encoding="utf-8")
        k.store.corpus_add(extra, "own-hand", "workshop")
        self.assertEqual(PC.voice_fingerprint(k.store), before)
        k.store.dial_set("external.enabled", True)
        self.assertEqual(PC.voice_fingerprint(k.store), before)
        k.store.dial_set("rhythm.short_words", 9)
        self.assertNotEqual(PC.voice_fingerprint(k.store)["dials"], before["dials"])
        self.assertEqual(PC.voice_fingerprint(k.store)["rules"], before["rules"])


class Brief(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit(approve=False)

    def tearDown(self):
        self.k.close()

    def errors(self, b):
        return PC.validate_brief(b, self.k.root, self.k.store)[0]

    def test_valid(self):
        self.assertEqual(self.errors(K.brief()), [])

    def test_author_fact_needs_quote(self):
        b = K.brief()
        b["facts"][1]["source"]["quote"] = ""
        self.assertIn("fact F2 has source type author, so source.quote must hold the author's own words",
                      self.errors(b))

    def test_doc_quote_must_be_in_the_file(self):
        b = K.brief()
        b["facts"][0]["source"]["quote"] = "A 1000 grit stone restores a dull edge in five minutes."
        self.assertIn("fact F1 source.quote is not in docs/whetstone-notes.md. Copy the line from the file exactly",
                      self.errors(b))

    def test_doc_ref_must_exist(self):
        b = K.brief()
        b["facts"][0]["source"]["ref"] = "docs/missing.md"
        self.assertTrue(any("source.ref docs/missing.md does not exist" in e for e in self.errors(b)))

    def test_audience_lists(self):
        b = K.brief()
        b["audience"]["insulted_by"] = "condescension"
        self.assertIn("audience.insulted_by must be a list of non-empty strings", self.errors(b))

    def test_register_must_be_a_voice_register(self):
        b = K.brief()
        b["register"] = "lyrical"
        self.assertTrue(any("register lyrical is not a register of the voice" in e for e in self.errors(b)))

    def test_outline_ids_resolve(self):
        b = K.brief()
        b["outline"][0]["facts"].append("F9")
        self.assertIn("outline S1 names fact F9, which the brief does not define", self.errors(b))

    def test_screenshot_needs_path(self):
        b = K.brief()
        b["assets"][1]["path"] = ""
        self.assertIn("asset A2 is a screenshot, so path must name the image file", self.errors(b))

    def test_hand_written_approval_rejected(self):
        b = K.brief()
        b["approval"] = {"by": "me", "at": "now", "brief_sha": "x", "quote": "ok"}
        self.assertTrue(any("never write it by hand" in e for e in self.errors(b)))

    def test_cli_validate_render_approve_path(self):
        k = self.k
        r = run_pv("brief", "validate", "--piece", "whetstone", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("approval: none", r.stdout)
        self.assertTrue(r.stdout.strip().endswith("valid (0 errors, 0 warnings)"))
        r = run_pv("brief", "render", "--piece", "whetstone", env=k.env, cwd=k.root)
        self.assertIn("## Facts", r.stdout)
        self.assertIn("Not approved yet.", r.stdout)
        r = run_pv("brief", "approve", "--piece", "whetstone", "--quote", "That is it, go.", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('with the words "That is it, go."', r.stdout)
        b = json.loads(k.piece.brief_file.read_text())
        self.assertEqual(b["approval"]["quote"], "That is it, go.")
        self.assertEqual(b["approval"]["brief_sha"], PC.brief_sha(b))
        r = run_pv("brief", "path", "--piece", "whetstone", env=k.env, cwd=k.root)
        self.assertEqual(r.stdout.strip(), str(k.piece.brief_file.resolve()))

    def test_approve_refuses_invalid_brief(self):
        b = K.brief()
        b["goal"] = ""
        self.k.write_brief(b)
        with self.assertRaises(PvError) as cm:
            PC.approve_brief(self.k.piece, "Yes, approve it.")
        self.assertIn("goal must be a non-empty string", str(cm.exception))

    def test_approve_needs_three_words(self):
        with self.assertRaises(PvError) as cm:
            PC.approve_brief(self.k.piece, "Looks good")
        self.assertIn("at least 3 different words of the author's own", str(cm.exception))
        self.assertIsNone(self.k.piece.brief()["approval"])
        r = run_pv("brief", "approve", "--piece", "whetstone", "--quote", "ok", env=self.k.env, cwd=self.k.root)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")

    def test_approve_prints_author_decision_first(self):
        k = self.k
        r = run_pv("brief", "approve", "--piece", "whetstone", "--quote", "That is the piece.", env=k.env,
                   cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        first = r.stdout.splitlines()[0]
        self.assertTrue(first.startswith("AUTHOR DECISION approve the brief of piece whetstone"), first)
        self.assertIn('"Sharpening a kitchen knife on a whetstone", sha %s' % PC.brief_sha(k.piece.brief())[:12],
                      first)

    def test_list_asset_kind(self):
        b = K.brief()
        b["assets"].append({"id": "A3", "kind": "list", "purpose": "p", "shows": "s", "near": "S1",
                            "capture": "c", "path": "", "status": "planned"})
        b["outline"][0]["assets"].append("A3")
        self.assertEqual(self.errors(b), [])
        self.assertIn("list", PC.ASSET_KINDS)

    def test_asset_path_must_stay_inside_the_project(self):
        for path, why in (("/etc/hostname", "must be relative to the project, not absolute"),
                          ("../outside.png", "leaves the project"),
                          ("~/x.png", "must be relative to the project, not absolute")):
            b = K.brief()
            b["assets"][1]["path"] = path
            self.assertTrue(any("asset A2 path %s %s" % (path, why) in e for e in self.errors(b)),
                            (path, self.errors(b)))

    def test_approval_cleared_by_any_change(self):
        k = self.k
        PC.approve_brief(k.piece, "Approved, go ahead.")
        self.assertEqual(PC.approval_state(k.piece.brief())[0], "approved")
        b = k.piece.brief()
        b["avoid"].append("Talking about steel chemistry")
        k.write_brief(b)
        self.assertEqual(PC.approval_state(k.piece.brief())[0], "stale")
        r = run_pv("brief", "validate", "--piece", "whetstone", env=k.env, cwd=k.root)
        self.assertIn("approval cleared", r.stdout)
        self.assertIsNone(k.piece.brief()["approval"])
        events = [json.loads(x)["event"] for x in k.piece.log_file.read_text().splitlines()]
        self.assertIn("approval-cleared", events)

    def test_whitespace_only_reformat_keeps_approval(self):
        k = self.k
        PC.approve_brief(k.piece, "Approved, go ahead.")
        b = k.piece.brief()
        k.piece.brief_file.write_text(json.dumps(b, indent=4), encoding="utf-8")
        self.assertEqual(PC.approval_state(k.piece.brief())[0], "approved")


class Gate(unittest.TestCase):
    """One test per gate condition. Each starts from a passing piece and breaks one condition."""

    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def conds(self):
        conds, _ = PC.gate(self.k.piece)
        return {c.name: c for c in conds}

    def assertOnlyFails(self, name, also=()):
        conds = self.conds()
        self.assertIn(name, conds)
        self.assertFalse(conds[name].ok, conds[name].line())
        failed = sorted(n for n, c in conds.items() if not c.ok)
        self.assertEqual(failed, sorted({name} | set(also)))
        return conds[name]

    def test_all_pass_and_closing_line(self):
        res = PC.evaluate(self.k.piece)
        self.assertTrue(all(c.ok for c in res.conds), [c.line() for c in res.conds if not c.ok])
        self.assertEqual(res.failed, 0)
        lines = res.lines()
        self.assertEqual(lines[-1], "Instruments passed. This is not a verdict on the voice. The author's read decides.")
        for line in lines[:len(res.conds)]:
            self.assertTrue(line.startswith("PASS  "), line)

    def test_cli_exit_codes_and_last_line(self):
        k = self.k
        r = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines()[-1], PC.CLOSING_PASS)
        k.draft.write_text(k.draft.read_text() + "\nOne more line about the stone.\n")
        r = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 1)
        n = sum(1 for x in r.stdout.splitlines() if x.startswith("FAIL"))
        self.assertEqual(r.stdout.splitlines()[-1], "Gate failed: %d conditions." % n)
        events = [json.loads(x) for x in k.piece.log_file.read_text().splitlines()]
        self.assertEqual([e["result"] for e in events if e["event"] == "gate"], ["pass", "fail"])

    def test_brief_approved_and_unchanged(self):
        b = self.k.piece.brief()
        b["angle"] = "A different angle"
        self.k.write_brief(b)
        c = self.assertOnlyFails("brief approved and unchanged")
        self.assertIn("changed after the approval", c.detail)

    def test_brief_not_approved(self):
        b = self.k.piece.brief()
        b["approval"] = None
        self.k.write_brief(b)
        self.assertOnlyFails("brief approved and unchanged")

    def test_draft_exists(self):
        self.k.draft.unlink()
        conds = self.conds()
        self.assertFalse(conds["draft exists"].ok)
        self.assertTrue(all(not c.ok for n, c in conds.items() if n not in (
            "a voice resolves", "brief approved and unchanged", "external reader ok")))

    def test_check_zero_block(self):
        self.k.store.rule_add({"id": "r-no-stroke", "title": "No strokes", "statement": "Say pass, not stroke.",
                               "kind": "ban", "severity": "block", "scope": "sentence",
                               "patterns": [{"regex": r"\bstrokes?\b", "flags": "i", "note": ""}]})
        self.k.ingest_all()
        self.assertOnlyFails("pv check has zero block findings")

    def _drop(self, inst):
        (self.k.piece.audit_dir(self.k.d().sha) / ("%s.json" % inst)).unlink()

    def test_voice_artifact(self):
        self._drop("voice")
        self.assertOnlyFails("voice artifact for the current draft",
                             also=("zero open block findings across the readers", "every check candidate dispositioned",
                                   "the voice reader says the draft sounds like the author"))

    def test_facts_artifact(self):
        self._drop("facts")
        self.assertOnlyFails("facts artifact for the current draft",
                             also=("zero open block findings across the readers", "fact map covers every unit",
                                   "connective share within dials", "connective run within dials",
                                   "zero unsupported, filler or fabricated units", "no unit uses an unverified fact",
                                   "every must fact carried by the draft"))

    def test_requirements_artifact(self):
        self._drop("requirements")
        self.assertOnlyFails("requirements artifact for the current draft",
                             also=("zero open block findings across the readers", "every requirement met"))

    def test_coldread_artifact(self):
        self._drop("coldread")
        self.assertOnlyFails("coldread artifact for the current draft",
                             also=("zero open block findings across the readers", "cold reader would act"))

    def test_zero_open_block_findings(self):
        art = _block_on(self.k, self.k.artifact("voice"), "Hold the blade")
        PC.ingest("voice", art, str(self.k.draft))
        c = self.assertOnlyFails("zero open block findings across the readers")
        self.assertIn("voice:v009", c.detail)

    def test_every_candidate_dispositioned(self):
        self.k.store.rule_add({"id": "r-plenty", "title": "Plenty", "statement": "Give the number.",
                               "kind": "prefer", "severity": "candidate", "scope": "sentence",
                               "patterns": [{"regex": r"\bburr\b", "flags": "i", "note": ""}]})
        k = self.k
        PC.ingest("check", k.check_json(), str(k.draft))
        for inst in ("facts", "requirements", "coldread"):
            PC.ingest(inst, k.artifact(inst), str(k.draft))
        # The old voice artifact predates the rule, so it is refused and its missing dispositions are named.
        c = self.assertOnlyFails("every check candidate dispositioned",
                                 also=("voice artifact for the current draft",
                                       "zero open block findings across the readers", "the voice reader says the draft sounds like the author"))
        self.assertIn("have no disposition in the stored one", c.detail)
        old = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())
        old.pop("pv")
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", old, str(k.draft))
        self.assertIn("dispositions is missing", cm.exception.render())

    def _restore(self, inst, change):
        """Store an artifact through pv's own writer, as an older segmenter would have left it."""
        k = self.k
        p = k.piece.audit_dir(k.d().sha) / ("%s.json" % inst)
        a = json.loads(p.read_text())
        change(a)
        PC._store_artifact(k.piece, k.d(), inst, a, "test")

    FACTS_LINES = ("zero open block findings across the readers", "fact map covers every unit",
                   "connective share within dials", "connective run within dials",
                   "zero unsupported, filler or fabricated units", "no unit uses an unverified fact",
                   "every must fact carried by the draft")

    def test_fact_map_covers_every_unit(self):
        # Ingest refuses a map that skips a unit. The gate validates the stored file again.
        self._restore("facts", lambda a: a.update(map=a["map"][1:]))
        c = self.assertOnlyFails("facts artifact for the current draft", also=self.FACTS_LINES)
        self.assertIn("no longer passes ingest", c.detail)
        self.assertIn("is missing unit", c.detail)
        self.assertEqual(self.conds()["fact map covers every unit"].detail, "no confirmed facts artifact")

    def test_voice_paragraphs_rechecked(self):
        self._restore("voice", lambda a: a.update(paragraphs=a["paragraphs"][1:]))
        c = self.assertOnlyFails("voice artifact for the current draft",
                                 also=("zero open block findings across the readers",
                                       "every check candidate dispositioned", "the voice reader says the draft sounds like the author"))
        self.assertIn("no longer passes ingest", c.detail)
        self.assertIn("paragraphs is missing para", c.detail)

    def test_artifact_changed_outside_pv(self):
        p = self.k.piece.audit_dir(self.k.d().sha) / "voice.json"
        a = json.loads(p.read_text())
        a["findings"] = []
        p.write_text(json.dumps(a))
        c = self.assertOnlyFails("voice artifact for the current draft",
                                 also=("zero open block findings across the readers",
                                       "every check candidate dispositioned", "the voice reader says the draft sounds like the author"))
        self.assertIn("changed after pv ingested it", c.detail)

    def test_hand_written_waiver_ignored(self):
        k = self.k
        PC.ingest("voice", _block_on(k, k.artifact("voice"), "Hold the blade"), str(k.draft))
        f = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())["findings"][-1]
        forged = [{"finding": "voice:v009", "instrument": "voice", "id": "v009", "code": f["code"],
                   "line": f["line"], "excerpt": f["excerpt"], "quote": "fine", "by": "author", "at": "x"}]
        (k.piece.audit_dir(k.d().sha) / "waivers.json").write_text(json.dumps(forged))
        c = self.assertOnlyFails("zero open block findings across the readers")
        self.assertIn("waivers.json changed outside pv", c.detail)

    def test_hand_written_approval_does_not_count(self):
        b = self.k.piece.brief()
        b["approval"] = {"by": "author", "at": "2026-01-01T00:00:00Z", "brief_sha": PC.brief_sha(b),
                         "quote": "Looks good to me."}
        self.k.write_brief(b)
        c = self.assertOnlyFails("brief approved and unchanged")
        self.assertIn("not recorded by pv brief approve", c.detail)

    def test_connective_share(self):
        art = self.k.artifact("facts")
        for n in (1, 3):
            art["map"][n].update({"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(self.k.draft))
        c = self.assertOnlyFails("connective share within dials")
        # The title is no prose unit, so the denominator leaves it out.
        self.assertIn("2 of %d prose units" % (len(self.k.d().map_units()) - 1), c.detail)

    def test_connective_run(self):
        self.k.store.dial_set("facts.connective_max_share", 0.25)
        self.k.ingest_all()
        art = self.k.artifact("facts")
        for n in (1, 2):
            art["map"][n].update({"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(self.k.draft))
        c = self.assertOnlyFails("connective run within dials")
        self.assertIn("2 prose units in a row carry no fact, at most 1 may", c.detail)

    def test_zero_bad_units(self):
        k = self.k
        art = k.artifact("facts")
        # Unit 1 is the title, so the first unit after it.
        u = k.d().map_units()[1]
        art["map"][1].update({"class": "filler", "facts": []})
        line = k.d().lines[u.line - 1]
        art["findings"] = [{"id": "fx001", "code": "FACT-FILLER", "severity": "warn", "line": u.line,
                            "excerpt": line[:20], "message": "Restates the title.", "evidence": ["F1"], "fix": None,
                            "status": "open"}]
        PC.ingest("facts", art, str(k.draft))
        c = self.assertOnlyFails("zero unsupported, filler or fabricated units")
        self.assertIn("unit %d filler" % u.n, c.detail)
        PC.waive("facts:fx001", "Keep it, the reader wants the summary.", str(k.draft))
        self.assertTrue(self.conds()["zero unsupported, filler or fabricated units"].ok)

    def test_no_unverified_fact(self):
        b = self.k.piece.brief()
        b["facts"][0]["verified"] = False
        b["approval"] = None
        self.k.write_brief(b)
        PC.approve_brief(self.k.piece, "Approved again, fine.")
        self.k.ingest_all()
        c = self.assertOnlyFails("no unit uses an unverified fact")
        self.assertIn("uses unverified F1", c.detail)

    def test_every_requirement_met(self):
        k = self.k
        art = k.artifact("requirements")
        art["requirements"][1]["met"] = False
        art["findings"] = [{"id": "q001", "code": "REQ-UNMET", "severity": "warn", "line": 1,
                            "excerpt": "# Sharpening", "message": "No picture.", "evidence": ["Q2"], "fix": None,
                            "status": "open"}]
        PC.ingest("requirements", art, str(k.draft))
        c = self.assertOnlyFails("every requirement met")
        self.assertIn("Q2 unmet", c.detail)

    def test_every_asset_file_exists(self):
        c = self.conds()["every asset file exists"]
        self.assertEqual(c.detail, "A1 in the draft at line %d, A2 img/angle.png" % self.k.line_of("| Grit | Use |"))
        (self.k.root / "img" / "angle.png").unlink()
        c = self.assertOnlyFails("every asset file exists")
        self.assertIn("A2 img/angle.png does not exist", c.detail)

    def _asset_path(self, path):
        """Point A2 at another path, approve the brief again and audit again, so only the asset line can fail."""
        k = self.k
        b = k.piece.brief()
        b["assets"][1]["path"] = path
        b["approval"] = None
        k.write_brief(b)
        k.draft.write_text(k.draft.read_text().replace("../img/angle.png", path), encoding="utf-8")
        PC.approve_brief(k.piece, "Use that picture instead.")
        k.ingest_all()

    def test_empty_asset_file(self):
        (self.k.root / "img" / "empty.png").write_bytes(b"")
        self._asset_path("img/empty.png")
        c = self.assertOnlyFails("every asset file exists")
        self.assertIn("A2 img/empty.png is empty", c.detail)

    def test_directory_as_asset(self):
        (self.k.root / "img" / "shots.png").mkdir()
        self._asset_path("img/shots.png")
        c = self.assertOnlyFails("every asset file exists")
        self.assertIn("A2 img/shots.png is not a regular file", c.detail)

    def test_absolute_asset_path(self):
        # The brief refuses an absolute path. The gate refuses it again on its own.
        k = self.k
        outside = k.tmp / "outside.png"
        outside.write_bytes(b"\x89PNG synthetic")
        b = k.piece.brief()
        b["assets"][1]["path"] = str(outside)
        self.assertIn("must be relative to the project", " ".join(PC.validate_brief(b, k.root, k.store)[0]))
        ok, how = PC.asset_status(k.piece, k.d(), b["assets"][1])
        self.assertFalse(ok)
        self.assertIn("must be relative to the project, not absolute", how)
        ok, how = PC.asset_status(k.piece, k.d(), dict(b["assets"][1], path="../outside.png"))
        self.assertFalse(ok)
        self.assertIn("leaves the project", how)

    def test_symlink_out_of_the_project(self):
        k = self.k
        outside = k.tmp / "outside.png"
        outside.write_bytes(b"\x89PNG synthetic")
        (k.root / "img" / "link.png").symlink_to(outside)
        ok, how = PC.asset_status(k.piece, k.d(), dict(k.piece.brief()["assets"][1], path="img/link.png"))
        self.assertFalse(ok)
        self.assertIn("leaves the project", how)

    def test_every_asset_referenced(self):
        (self.k.root / "img" / "edge.png").write_bytes(b"png")
        b = self.k.piece.brief()
        b["assets"].append({"id": "A3", "kind": "screenshot", "purpose": "p", "shows": "s", "near": "S1",
                            "capture": "c", "path": "img/edge.png", "status": "ready"})
        b["outline"][0]["assets"].append("A3")
        b["approval"] = None
        self.k.write_brief(b)
        PC.approve_brief(self.k.piece, "Approved again, fine.")
        k = self.k
        PC.ingest("check", k.check_json(), str(k.draft))
        for inst in ("voice", "facts", "coldread"):
            PC.ingest(inst, k.artifact(inst), str(k.draft))
        art = k.artifact("requirements")
        art["assets"].append({"id": "A3", "referenced_at": None, "file_exists": True})
        art["findings"] = [{"id": "q001", "code": "REQ-ASSET", "severity": "warn", "line": 1,
                            "excerpt": "# Sharpening", "message": "No edge picture.", "evidence": ["A3"],
                            "fix": None, "status": "open"}]
        PC.ingest("requirements", art, str(k.draft))
        c = self.assertOnlyFails("every asset referenced in the draft")
        self.assertIn("A3", c.detail)

    def test_in_draft_table_needs_its_block(self):
        k = self.k
        k.draft.write_text(k.draft.read_text().replace("| Grit | Use |", "Grit and use:"), encoding="utf-8")
        c = self.conds()["every asset file exists"]
        self.assertFalse(c.ok)
        self.assertIn("A1 line %d after the reference is not a table" % k.line_of("Grit and use:"), c.detail)

    def test_cold_reader_would_act(self):
        k = self.k
        art = k.artifact("coldread")
        art["answers"].update(would_i_act="no", why="I already own a sharpener that works well enough.")
        art["findings"].append({"id": "cr001", "code": "COLD-NOACT", "severity": "block",
                                "line": k.line_of("Hold the blade"), "excerpt": "Hold the blade",
                                "message": "I already own a sharpener that works well enough.", "evidence": [],
                                "fix": None, "status": "open"})
        PC.ingest("coldread", art, str(k.draft))
        c = self.assertOnlyFails("cold reader would act", also=("zero open block findings across the readers",))
        self.assertEqual(c.detail, 'no, "I already own a sharpener that works well enough."; could not restate 0 '
                                   'sentences')
        with self.assertRaises(PvError) as cm:
            PC.waive("coldread:cr001", "Ship it anyway, please.", str(k.draft))
        self.assertIn("That stops the piece", str(cm.exception))

    def test_external_required_when_enabled(self):
        self.k.store.dial_set("external.enabled", True)
        c = self.assertOnlyFails("external reader ok")
        self.assertIn("no external artifact", c.detail)

    def test_external_inconclusive_fails_until_waived(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        art = {"schema": PC.SCHEMA_AUDIT, "instrument": "external", "draft_sha256": k.d().sha,
               "reader": {"kind": "external", "model": "grok"}, "findings": [], "status": "inconclusive",
               "detail": "the reader timed out after 600s"}
        k.ingest_external(art)
        c = self.assertOnlyFails("external reader ok")
        self.assertIn("inconclusive", c.detail)
        PC.waive("external:status", "Grok is down today, go ahead.", str(k.draft))
        c = self.conds()["external reader ok"]
        self.assertTrue(c.ok)
        self.assertIn("waived by the author", c.detail)

    def test_external_ok_passes(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        k.ingest_external(k.artifact("external"))
        conds = self.conds()
        self.assertTrue(all(c.ok for c in conds.values()), [c.line() for c in conds.values() if not c.ok])
        self.assertIn("bound to the brief's stance only (stance sha %s)" % PC.stance_sha(k.piece.brief())[:12],
                      conds["external reader ok"].detail)

    def test_stale_audits_after_edit(self):
        k = self.k
        k.draft.write_text(k.draft.read_text().replace("about ten minutes", "about twelve minutes"))
        conds = self.conds()
        for inst in PC.READERS:
            self.assertFalse(conds["%s artifact for the current draft" % inst].ok)
        self.assertTrue(conds["brief approved and unchanged"].ok)


def _forge(kit, inst, art):
    """Write an artifact into the audits directory by hand and forge the log line that records its hash."""
    import hashlib
    d = kit.d()
    adir = kit.piece.audit_dir(d.sha)
    adir.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(art, indent=2) + "\n").encode("utf-8")
    path = adir / ("%s.json" % inst)
    path.write_bytes(data)
    rel = path.relative_to(kit.piece.dir).as_posix()
    with open(kit.piece.log_file, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": "2026-01-01T00:00:00Z", "event": "ingest", "instrument": inst,
                             "draft_sha256": d.sha, "source": "pv external run" if inst == "external" else "x",
                             "file": rel, "file_sha256": hashlib.sha256(data).hexdigest()}) + "\n")
    return path


class GateBindings(unittest.TestCase):
    """Each artifact is bound to the voice, the brief and the log entry it was stored under."""

    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def conds(self):
        return {c.name: c for c in PC.gate(self.k.piece)[0]}

    def readers_fail(self, conds, fragment, readers=PC.READERS):
        for inst in readers:
            c = conds["%s artifact for the current draft" % inst]
            self.assertFalse(c.ok, inst)
            self.assertIn(fragment, c.detail, inst)

    # The voice the gate judges against.

    def test_gate_with_no_voice_fails_closed(self):
        import os
        os.environ["PLAINVOICE_HOME"] = str(self.k.tmp / "no-voice-here")
        conds = self.conds()
        self.assertFalse(conds["a voice resolves"].ok)
        self.assertIn("no plainvoice 2 voice at %s" % (self.k.tmp / "no-voice-here"), conds["a voice resolves"].detail)
        self.readers_fail(conds, "no plainvoice 2 voice resolves, so nothing confirms the voice")
        r = run_pv("gate", "--draft", self.k.draft, env=dict(self.k.env, PLAINVOICE_HOME=os.environ["PLAINVOICE_HOME"]),
                   cwd=self.k.root)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL  a voice resolves", r.stdout)
        self.assertTrue(r.stdout.splitlines()[-1].startswith("Gate failed:"))

    def test_gate_with_a_blank_voice_fails_closed(self):
        import os
        from plainvoice.voice import Store
        blank = self.k.tmp / "blank-voice"
        Store(blank).init("Nobody", summary="Blank.", registers={"workshop": "anything"})
        os.environ["PLAINVOICE_HOME"] = str(blank)
        conds = self.conds()
        self.assertFalse(conds["a voice resolves"].ok)
        self.assertIn("holds no confirmed corpus", conds["a voice resolves"].detail)
        self.readers_fail(conds, "read against another voice than the one that resolves now")

    def test_changed_rules_name_the_rules(self):
        self.k.store.rule_add({"id": "r-no-honestly", "title": "No honestly", "statement": "Drop honestly.",
                               "kind": "ban", "severity": "warn", "scope": "sentence",
                               "patterns": [{"regex": r"\bhonestly\b", "flags": "i", "note": ""}]})
        self.readers_fail(self.conds(), "the rules of the voice changed since it was read, so a new audit is due")

    def test_changed_dials_name_the_dials(self):
        self.k.store.dial_set("facts.connective_max_share", 0.2)
        self.readers_fail(self.conds(), "the dials of the voice changed since it was read")

    def test_pairs_flags_and_corpus_keep_the_audit(self):
        k = self.k
        k.store.teach_add("Every knife deserves a little love on the stone.", comment="No.", labels=["lexicon"])
        extra = k.tmp / "strop.md"
        extra.write_text("I strop the paring knife on an old belt after the fine stone.\n", encoding="utf-8")
        k.store.corpus_add(extra, "own-hand", "workshop")
        conds = self.conds()
        self.assertTrue(all(c.ok for c in conds.values()), [c.line() for c in conds.values() if not c.ok])

    # The brief each reader read against.

    def test_changed_and_reapproved_brief_refuses_old_artifacts(self):
        k = self.k
        old = PC.brief_sha(k.piece.brief())
        b = k.piece.brief()
        b["requirements"][0]["text"] = "Name the grit that restores a dull edge and the one that polishes it"
        b["call_to_action"] = "Buy a combination stone and sharpen every knife this weekend"
        b["audience"]["who"] = "Home cooks who own a full block of knives"
        b["facts"][0]["claim"] = "A 1000 grit stone restores a dull edge in about ten minutes, often less."
        b["approval"] = None
        k.write_brief(b)
        PC.approve_brief(k.piece, "Yes, the new brief is right.")
        new = PC.brief_sha(k.piece.brief())
        conds = self.conds()
        self.assertTrue(conds["brief approved and unchanged"].ok)
        for inst in PC.BRIEF_BOUND:
            c = conds["%s artifact for the current draft" % inst]
            self.assertFalse(c.ok, inst)
            self.assertIn("read against brief sha %s, but the approved brief is %s" % (old[:12], new[:12]), c.detail)
        v = conds["voice artifact for the current draft"]
        self.assertTrue(v.ok, v.line())
        self.assertIn("bound to the brief's stance only (stance sha %s)" % PC.stance_sha(k.piece.brief())[:12],
                      v.detail)
        k.ingest_all()
        conds = self.conds()
        self.assertTrue(all(c.ok for c in conds.values()), [c.line() for c in conds.values() if not c.ok])

    def test_brief_edit_before_reapproval_reports_only_the_brief(self):
        k = self.k
        b = k.piece.brief()
        b["goal"] = "Get the reader to keep one knife sharp"
        k.write_brief(b)
        failed = sorted(n for n, c in self.conds().items() if not c.ok)
        self.assertEqual(failed, ["brief approved and unchanged"])

    def test_voice_pack_carries_no_brief_content(self):
        from plainvoice import pack as PK
        k = self.k
        text = PK.reader_pack("voice", str(k.draft), k.piece)
        b = k.piece.brief()
        for value in (b["goal"], b["call_to_action"], b["angle"], b["audience"]["who"], b["facts"][0]["claim"],
                      b["requirements"][0]["text"]):
            self.assertNotIn(value, text)

    def test_brief_with_errors(self):
        k = self.k
        b = k.piece.brief()
        b["goal"] = ""
        k.write_brief(b)
        c = self.conds()["brief approved and unchanged"]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "the brief has 1 error, so pv reads nothing from it; run pv brief validate")

    # Files written by hand.

    def test_forged_log_line_around_an_invalid_artifact(self):
        k = self.k
        art = k.artifact("voice")
        art["paragraphs"] = art["paragraphs"][1:]
        art["pv"] = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())["pv"]
        _forge(k, "voice", art)
        c = self.conds()["voice artifact for the current draft"]
        self.assertFalse(c.ok)
        self.assertIn("the stored file no longer passes ingest with 1 problem, the first is paragraphs is missing",
                      c.detail)

    def test_forged_log_line_around_a_defect_with_a_warn(self):
        k = self.k
        art = _defect(k, k.artifact("voice"), "warn")
        art["pv"] = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())["pv"]
        _forge(k, "voice", art)
        c = self.conds()["voice artifact for the current draft"]
        self.assertFalse(c.ok)
        self.assertIn("no block finding covers the candidate's text", c.detail)

    def test_forged_artifact_without_pv_block(self):
        _forge(self.k, "coldread", self.k.artifact("coldread"))
        c = self.conds()["coldread artifact for the current draft"]
        self.assertFalse(c.ok)
        # With no pv block there is no fingerprint_version either, so it reads as stored by an older pv.
        self.assertEqual(c.detail, PC.OLDER_PV)

    def test_forged_waiver_with_a_hash_line_only(self):
        import hashlib
        k = self.k
        PC.ingest("voice", _block_on(k, k.artifact("voice"), "Hold the blade"), str(k.draft))
        f = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())["findings"][-1]
        forged = [{"finding": "voice:v009", "instrument": "voice", "id": "v009", "code": f["code"], "line": f["line"],
                   "excerpt": f["excerpt"], "quote": "That is fine by me.", "by": "author", "at": "x",
                   "draft_sha256": k.d().sha}]
        data = (json.dumps(forged) + "\n").encode("utf-8")
        p = k.piece.audit_dir(k.d().sha) / "waivers.json"
        p.write_bytes(data)
        with open(k.piece.log_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event": "x", "file": p.relative_to(k.piece.dir).as_posix(),
                                 "file_sha256": hashlib.sha256(data).hexdigest()}) + "\n")
        self.assertFalse(self.conds()["zero open block findings across the readers"].ok)

    def test_hand_ingested_external_is_refused(self):
        k = self.k
        with self.assertRaises(PvError) as cm:
            PC.ingest("external", k.artifact("external"), str(k.draft))
        self.assertIn("external artifacts come only from pv external run", str(cm.exception))
        path = k.tmp / "external.json"
        path.write_text(json.dumps(k.artifact("external")), encoding="utf-8")
        r = run_pv("audit", "ingest", "external", path, "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("external artifacts come only from pv external run", r.stderr)
        self.assertFalse((k.piece.audit_dir(k.d().sha) / "external.json").exists())

    def test_external_stored_outside_pv_external_run_does_not_count(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        art = k.artifact("external")
        art["pv"] = PC.pv_block(k.piece, k.ctx(), "pv audit ingest")
        PC._store_artifact(k.piece, k.d(), "external", art, "pv audit ingest")
        c = self.conds()["external reader ok"]
        self.assertFalse(c.ok)
        self.assertIn("the log does not show it came from pv external run", c.detail)

    # Conditions pv computes alone.

    def test_draft_length_within_the_brief(self):
        k = self.k
        words = k.d().doc.word_count()
        c = self.conds()["draft length within the brief"]
        self.assertTrue(c.ok)
        self.assertEqual(c.detail, "%d words as pv counts them, the brief asks 80 to 600" % words)
        b = k.piece.brief()
        b["length"] = {"min": words + 1, "max": words + 500}
        b["approval"] = None
        k.write_brief(b)
        PC.approve_brief(k.piece, "Make it longer then.")
        k.ingest_all()
        failed = sorted(n for n, c in self.conds().items() if not c.ok)
        self.assertEqual(failed, ["draft length within the brief"])
        self.assertIn("the brief asks %d to %d" % (words + 1, words + 500),
                      self.conds()["draft length within the brief"].detail)

    def test_connective_dials_are_capped(self):
        # pv dials set refuses these values, so they can only arrive in a dials.json written by hand.
        k = self.k
        raw = json.loads(k.store.dials_file.read_text()) if k.store.dials_file.exists() else {
            "schema": "plainvoice.dials.v1"}
        raw.setdefault("facts", {}).update(connective_max_share=1.0, connective_max_run=100)
        k.store.dials_file.write_text(json.dumps(raw), encoding="utf-8")
        k.ingest_all()
        art = k.artifact("facts")
        # Four of the eleven prose units (the title is none), so the share is above the cap of a quarter.
        for n in (1, 2, 3, 4):
            art["map"][n].update({"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(k.draft))
        conds = self.conds()
        share, run = conds["connective share within dials"], conds["connective run within dials"]
        self.assertFalse(share.ok)
        self.assertIn("at most 25% may", share.detail)
        self.assertIn("(the dial says 1.0 but pv caps it at 0.25)", share.detail)
        self.assertFalse(run.ok)
        self.assertIn("4 prose units in a row carry no fact, at most 2 may", run.detail)
        self.assertIn("(the dial says 100 but pv caps it at 2)", run.detail)
        voice = conds["a voice resolves"]
        self.assertFalse(voice.ok)
        self.assertIn("is invalid (dial facts.connective_max_share must be at most 0.25", voice.detail)

    def test_unmet_requirement_excused_by_waiver(self):
        k = self.k
        art = k.artifact("requirements")
        art["requirements"][1]["met"] = False
        art["findings"] = [{"id": "q001", "code": "REQ-UNMET", "severity": "block", "line": 1,
                            "excerpt": "# Sharpening", "message": "No picture of the angle.", "evidence": ["Q2"],
                            "fix": None, "status": "open"}]
        PC.ingest("requirements", art, str(k.draft))
        self.assertFalse(self.conds()["every requirement met"].ok)
        PC.waive("requirements:q001", "The table is picture enough.", str(k.draft))
        c = self.conds()["every requirement met"]
        self.assertTrue(c.ok, c.line())
        self.assertIn("1 excused by waiver", c.detail)


class GateHonesty(unittest.TestCase):
    """Round 3 of the review: what the gate says about waivers, assets, the voice and the brief."""

    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def res(self):
        return PC.evaluate(self.k.piece)

    def conds(self):
        return {c.name: c for c in self.res().conds}

    def gate_cli(self, *extra):
        k = self.k
        return run_pv("gate", "--draft", k.draft, *extra, env=k.env, cwd=k.root)

    def _blocks(self, needles):
        k = self.k
        art = k.artifact("voice")
        for n, needle in enumerate(needles, 9):
            _block_on(k, art, needle)
            art["findings"][-1]["id"] = "v%03d" % n
        PC.ingest("voice", art, str(k.draft))

    # 1. Waived findings stay visible.

    def test_no_waivers_section_and_bare_pass(self):
        r = self.gate_cli()
        lines = r.stdout.splitlines()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("PASS  zero open block findings across the readers (0 open)", lines)
        self.assertEqual(lines[-2:], ["Author waivers (0), none", PC.CLOSING_PASS])

    def test_waived_block_is_shown_everywhere(self):
        k = self.k
        self._blocks(["Hold the blade"])
        PC.waive("voice:v009", "The imperative is how I write steps.", str(k.draft))
        r = self.gate_cli()
        self.assertEqual(r.returncode, 0, r.stdout)
        lines = r.stdout.splitlines()
        self.assertIn("PASS  zero open block findings across the readers (0 open, 1 waived by the author "
                      "(voice:v009))", lines)
        line = k.line_of("Hold the blade")
        self.assertIn('  voice:v009 block VOICE-READ line %d "Hold the blade", waived with the words "The imperative '
                      'is how I write steps."' % line, lines)
        self.assertIn("Author waivers (1):", lines)
        self.assertEqual(lines[-1], "Gate passed with 1 author waiver. This is not a verdict on the voice. The "
                                    "author's read decides.")
        data = json.loads(self.gate_cli("--json").stdout)
        self.assertEqual(data["result"], "pass")
        self.assertEqual([(w["id"], w["severity"], w["code"], w["line"], w["excerpt"], w["quote"])
                          for w in data["waivers"]],
                         [("voice:v009", "block", "VOICE-READ", line, "Hold the blade",
                           "The imperative is how I write steps.")])
        self.assertTrue(data["final"].startswith("Gate passed with 1 author waiver"))
        r = run_pv("piece", "list", env=k.env, cwd=k.root)
        self.assertIn("pass, 1 author waiver", r.stdout)
        self.assertEqual(json.loads(run_pv("piece", "list", "--json", env=k.env, cwd=k.root).stdout)[0]["waivers"], 1)
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual(r.stdout.splitlines()[-1], "author waivers 1")

    def test_three_blocks_waived_one_by_one(self):
        k = self.k
        self._blocks(["Hold the blade", "Ten minutes is plenty.", "A 1000 grit whetstone"])
        for n, quote in ((9, "Leave the step as written."), (10, "That line stays in."), (11, "Keep the opening.")):
            PC.waive("voice:v%03d" % n, quote, str(k.draft))
        res = self.res()
        c = {x.name: x for x in res.conds}["zero open block findings across the readers"]
        self.assertEqual(c.detail, "0 open, 3 waived by the author (voice:v009, voice:v010, voice:v011)")
        self.assertEqual(len(res.waivers), 3)
        self.assertTrue(res.final_line().startswith("Gate passed with 3 author waivers."))

    def test_failed_gate_still_lists_waivers(self):
        k = self.k
        self._blocks(["Hold the blade", "Ten minutes is plenty."])
        PC.waive("voice:v009", "Leave the step as written.", str(k.draft))
        lines = self.gate_cli().stdout.splitlines()
        self.assertIn("FAIL  zero open block findings across the readers (1 open: voice:v010, 1 waived by the "
                      "author (voice:v009))", lines)
        self.assertIn("Author waivers (1):", lines)
        self.assertEqual(lines[-1], "Gate failed: 1 condition.")

    # 2. A waiver covers exactly the finding it was given for.

    def test_waiver_does_not_carry_over_to_a_different_finding(self):
        k = self.k
        PC.waive("voice:v001", "Water is fine, leave it.", str(k.draft))
        self.assertEqual(len(self.res().waivers), 1)
        art = k.artifact("voice")
        art["findings"][0].update(severity="block", message="Water hides what the bucket does.")
        PC.ingest("voice", art, str(k.draft))
        rows = PC.collect_findings(k.piece, k.d())[0]
        self.assertEqual(next(r for r in rows if r["id"] == "voice:v001")["status"], "open")
        res = self.res()
        c = {x.name: x for x in res.conds}["zero open block findings across the readers"]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "1 open: voice:v001")
        self.assertEqual(res.waivers, [])
        self.assertIn("1 waiver recorded for this draft matches no current finding and does not count", res.info)

    def test_waiver_key_covers_every_judged_field(self):
        f = {"id": "v001", "code": "VOICE-READ", "severity": "warn", "line": 3, "excerpt": "x", "message": "m",
             "evidence": ["p0002"], "fix": "y", "status": "open"}
        base = PC.finding_sha("voice", f)
        self.assertEqual(PC.finding_sha("voice", dict(f, status="waived")), base)
        for key, value in (("severity", "block"), ("message", "n"), ("evidence", ["f0002"]), ("fix", "z"),
                           ("code", "R-RUN3"), ("line", 4), ("excerpt", "w")):
            self.assertNotEqual(PC.finding_sha("voice", dict(f, **{key: value})), base, key)

    # 3. A block in the draft has to hold something.

    def _in_draft(self, kind, block):
        k = self.k
        b = k.piece.brief()
        b["assets"][0].update(kind=kind)
        b["assets"][0].pop("content", None)
        if kind == "code":
            # A code asset's text is the brief's (item 68): its content is the fence's body.
            b["assets"][0]["content"] = "\n".join(block.split("\n")[1:-1] if block.rstrip().endswith("```")
                                                  else block.split("\n")[1:]) or "x"
        b["approval"] = None
        k.write_brief(b)
        text = k.draft.read_text()
        start = text.index("<!-- A1 -->\n") + len("<!-- A1 -->\n")
        end = text.index("\n\n", start)
        k.draft.write_text(text[:start] + block + text[end:], encoding="utf-8")
        PC.approve_brief(k.piece, "Use that block instead.")
        k.ingest_all()
        return self.conds()["every asset file exists"]

    def test_empty_fence_fails(self):
        c = self._in_draft("chart", "```\n```")
        self.assertFalse(c.ok)
        self.assertIn("A1 the fence on line %d holds nothing" % self.k.line_of("```"), c.detail)

    def test_image_pointing_nowhere_fails(self):
        c = self._in_draft("diagram", "![](nowhere.png)")
        self.assertFalse(c.ok)
        self.assertIn("A1 the image on line %d points at nowhere.png, which does not exist"
                      % self.k.line_of("![](nowhere.png)"), c.detail)

    def test_image_on_an_empty_file_or_url_fails(self):
        (self.k.root / "img" / "blank.png").write_bytes(b"")
        c = self._in_draft("chart", "![](../img/blank.png)")
        self.assertIn("points at ../img/blank.png, which is empty", c.detail)
        c = self._in_draft("chart", "![](https://example.com/chart.png)")
        self.assertIn("points at https://example.com/chart.png, not at a file in the project", c.detail)

    def test_header_only_table_fails(self):
        c = self._in_draft("table", "| Grit | Use |\n| --- | --- |")
        self.assertIn("A1 the table at line %d needs a header row and at least one data row"
                      % self.k.line_of("| Grit | Use |"), c.detail)

    def test_unclosed_fence_and_empty_list_item_fail(self):
        c = self._in_draft("code", "```text\nrestore 1000")
        self.assertIn("never closes", c.detail)
        c = self._in_draft("list", "-")
        self.assertIn("A1 the list item on line %d holds no letter or digit" % (self.k.line_of("<!-- A1 -->") + 1), c.detail)

    def test_good_in_draft_blocks_pass(self):
        for kind, block in (("chart", "```text\n1000 | 6000\n```"), ("diagram", "![Angle](../img/angle.png)"),
                            ("list", "- 1000 grit restores the edge"), ("table", "| Grit | Use |\n| --- | --- |\n"
                                                                                 "| 1000 | Restore |")):
            c = self._in_draft(kind, block)
            self.assertTrue(c.ok, (kind, c.line()))

    # 5. The judgment fingerprint covers what a pack prints. The corpus is checked too.

    def _voice_json(self, **change):
        v = self.k.store.voice()
        v.update(change)
        self.k.store.voice_file.write_text(json.dumps(v), encoding="utf-8")

    def test_summary_rewrite_fails_old_audits(self):
        self._voice_json(summary="Breezy marketing copy with lots of energy.")
        for inst in PC.READERS:
            c = self.conds()["%s artifact for the current draft" % inst]
            self.assertFalse(c.ok, inst)
            self.assertIn("the summary, registers or smoothing note of the voice changed", c.detail)

    def test_registers_rewrite_fails_old_audits(self):
        regs = dict(self.k.store.voice()["registers"], workshop="how-to notes for professional sharpeners")
        self._voice_json(registers=regs)
        self.assertFalse(self.conds()["voice artifact for the current draft"].ok)

    def test_models_dial_leaves_audits_alone(self):
        self.k.store.dial_set("models.writer", "some-other-model")
        res = self.res()
        self.assertEqual(res.failed, 0, [c.line() for c in res.conds if not c.ok])

    def test_corpus_edited_in_place_fails_voice_resolves(self):
        k = self.k
        e = next(e for e in k.store.eligible_corpus() if e["file"] != "pair-soak.own.md")
        (k.store.corpus_dir / e["file"]).write_text("Rewritten by somebody else entirely.\n", encoding="utf-8")
        c = self.conds()["a voice resolves"]
        self.assertFalse(c.ok)
        self.assertIn("corpus/%s was edited in place since it was added" % e["file"], c.detail)

    def test_corpus_file_withdrawn_fails_the_voice_artifact(self):
        k = self.k
        idx = json.loads(k.store.index_file.read_text())
        idx[0]["confirmed"] = False
        k.store.index_file.write_text(json.dumps(idx), encoding="utf-8")
        conds = self.conds()
        c = conds["voice artifact for the current draft"]
        self.assertFalse(c.ok)
        self.assertIn("1 corpus file it compared against has been removed or replaced since", c.detail)
        self.assertTrue(conds["facts artifact for the current draft"].ok)

    # 6. Quotes are words.

    def test_quote_words(self):
        for quote, n in (("- - -", 0), ("a a a", 0), ("go go go", 1), ("... --- ...", 0),
                         ("Yes, that is it.", 4), ("I am in", 2)):
            self.assertEqual(PC.quote_words(quote), n, quote)
        k = self.k
        for quote in ("- - -", "a a a", "ok ok ok"):
            r = run_pv("waive", "voice:v001", "--quote", quote, env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 2, quote)
            r = run_pv("brief", "approve", "--piece", "whetstone", "--quote", quote, env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 2, quote)

    # 7. audit status uses the gate's trust check.

    def test_audit_status_after_reapproval_and_voice_change(self):
        k = self.k
        b = k.piece.brief()
        b["goal"] = "Get the reader to keep one knife sharp"
        b["approval"] = None
        k.write_brief(b)
        PC.approve_brief(k.piece, "Yes, the new goal is right.")
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        lines = {ln.split()[0]: ln for ln in r.stdout.splitlines()[1:-1] if not ln.startswith("overall ")}
        for inst in PC.BRIEF_BOUND:
            self.assertIn("stale, read against an older brief", lines[inst], inst)
        self.assertIn("present", lines["voice"])
        k.ingest_all()
        k.store.rule_add({"id": "r-no-honestly", "title": "No honestly", "statement": "Drop honestly.",
                          "kind": "ban", "severity": "warn", "scope": "sentence",
                          "patterns": [{"regex": r"\bhonestly\b", "flags": "i", "note": ""}]})
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        for ln in r.stdout.splitlines()[1:-1]:
            if ln.split()[0] in PC.READERS:
                self.assertIn("stale, read against an older voice", ln)

    # 8. A brief with something to check, a draft with prose, sources pv could not check.

    def test_brief_needs_a_requirement_and_a_fact(self):
        b = K.brief()
        b["requirements"] = []
        b["facts"] = []
        for o in b["outline"]:
            o["facts"] = []
        errors = PC.validate_brief(b, self.k.root, self.k.store)[0]
        self.assertIn("requirements must hold at least one requirement, or the requirements reader has nothing to "
                      "check", errors)
        self.assertIn("facts must hold at least one fact, or no sentence of the draft can be supported", errors)

    def test_draft_without_sentences_fails(self):
        k = self.k
        k.draft.write_text("# Sharpening a kitchen knife on a whetstone\n", encoding="utf-8")
        c = self.conds()["the draft holds prose"]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "pv segment finds no sentence, so no reader has prose to judge")

    def test_unchecked_fact_sources_are_listed(self):
        k = self.k
        self.assertIn("1 fact rests on the author's word (F2)", self.res().info)
        b = k.piece.brief()
        b["facts"].append({"id": "F5", "claim": "Whetstones come in many grits.",
                           "source": {"type": "web", "ref": "https://example.com/grits", "quote": "many grits"},
                           "verified": True, "how": "Read the page.", "weight": "may"})
        b["approval"] = None
        k.write_brief(b)
        PC.approve_brief(k.piece, "Yes, add that fact.")
        k.ingest_all()
        res = self.res()
        self.assertEqual(res.failed, 0, [c.line() for c in res.conds if not c.ok])
        self.assertIn("1 fact rests on the author's word (F2); 1 fact rests on a web page pv does not fetch (F5)",
                      res.info)
        self.assertIn("INFO  1 fact rests on the author's word (F2); 1 fact rests on a web page pv does not fetch (F5)",
                      self.gate_cli().stdout.splitlines())

    # 9. Warn findings and deletions that would drop a fact.

    def test_warn_counts_and_fact_dropping_delete(self):
        k = self.k
        self.assertIn("1 open warn finding from voice", self.res().info)
        art = k.artifact("voice")
        art["findings"][0].update(fix="", delete=True)
        PC.ingest("voice", art, str(k.draft))
        u = next(u for u in k.d().map_units() if u.line <= k.line_of("I soak the stone") <= u.end_line)
        self.assertIn('voice:v001 deletes "I soak the stone in water" on line %d while unit %d carries F2, so '
                      "deleting it drops the fact" % (k.line_of("I soak the stone"), u.n), self.res().info)


class Protected(unittest.TestCase):
    def test_names(self):
        self.assertEqual(PC.PROTECTED_NAMES, ("audits", "log.jsonl", "waivers.json"))

    def test_paths(self):
        base = "/p/.plainvoice/pieces/whetstone"
        for path in (base + "/log.jsonl", base + "/audits", base + "/audits/0123456789ab/voice.json",
                     base + "/audits/0123456789ab/waivers.json", base + "/audits/0123456789ab/draft.md"):
            self.assertTrue(PC.is_protected_path(path), path)
        for path in (base + "/brief.json", base + "/piece.json", "/p/drafts/log.jsonl", "/p/waivers.json",
                     "/p/.plainvoice/voice/rules.json", "/p/.plainvoice/pieces"):
            self.assertFalse(PC.is_protected_path(path), path)


class CliErrors(unittest.TestCase):
    """An OSError or a not-found exits 2 with one line. Exit 1 is kept for a failed gate or a rejected ingest."""

    def setUp(self):
        self.k = K.Kit()

    def tearDown(self):
        import os
        for p in (self.k.piece.dir, self.k.piece.log_file):
            if p.exists():
                os.chmod(p, 0o755 if p.is_dir() else 0o644)
        self.k.close()

    def assertOneLine(self, r):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_ingest_a_directory(self):
        k = self.k
        r = run_pv("audit", "ingest", "voice", k.root / "img", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertOneLine(r)
        self.assertIn("cannot read", r.stderr)

    def test_ingest_a_missing_file(self):
        k = self.k
        r = run_pv("audit", "ingest", "voice", k.tmp / "nope.json", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertOneLine(r)
        self.assertIn("no such file", r.stderr)

    def test_unreadable_log(self):
        import os
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        k = self.k
        os.chmod(k.piece.log_file, 0)
        r = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertOneLine(r)
        self.assertIn("cannot read %s" % k.piece.log_file, r.stderr)

    def test_read_only_piece_directory(self):
        import os
        if os.geteuid() == 0:
            self.skipTest("root writes anywhere")
        k = self.k
        k.ingest_all()
        os.chmod(k.piece.log_file, 0o444)
        r = run_pv("waive", "voice:v001", "--quote", "Leave it as it is.", env=k.env, cwd=k.root)
        self.assertOneLine(r)
        self.assertIn("cannot write", r.stderr)


class FindingsAndWaive(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def test_findings_json_and_open(self):
        k = self.k
        r = run_pv("findings", "--draft", k.draft, "--json", env=k.env, cwd=k.root)
        data = json.loads(r.stdout)
        self.assertEqual(data["draft_sha256"], k.d().sha)
        ids = [f["id"] for f in data["findings"]]
        self.assertEqual(ids, ["voice:v001"])
        f = data["findings"][0]
        for key in ("instrument", "code", "severity", "line", "excerpt", "message", "evidence", "fix", "status"):
            self.assertIn(key, f)
        r = run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertIn('voice:v001 warn open L', r.stdout)
        self.assertTrue(r.stdout.strip().endswith("1 open (0 block, 1 warn), 0 waived"))

    def test_waive_stores_quote_and_logs(self):
        k = self.k
        r = run_pv("waive", "voice:v001", "--quote", "Water is fine, leave it.", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        w = json.loads((k.piece.audit_dir(k.d().sha) / "waivers.json").read_text())
        self.assertEqual(w[0]["quote"], "Water is fine, leave it.")
        self.assertEqual(w[0]["finding"], "voice:v001")
        log = [json.loads(x) for x in k.piece.log_file.read_text().splitlines()]
        self.assertEqual(log[-1]["event"], "waive")
        self.assertEqual(log[-1]["quote"], "Water is fine, leave it.")
        r = run_pv("findings", "--draft", k.draft, "--open", "--json", env=k.env, cwd=k.root)
        self.assertEqual(json.loads(r.stdout)["findings"], [])
        r = run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertIn('waived ("Water is fine, leave it.")', r.stdout)

    def test_waive_needs_quote_and_known_id(self):
        k = self.k
        r = run_pv("waive", "voice:v001", "--quote", " ", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        r = run_pv("waive", "voice:v001", "--quote", "x", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("at least 3 different words of the author's own", r.stderr)
        self.assertFalse((k.piece.audit_dir(k.d().sha) / "waivers.json").exists())
        r = run_pv("waive", "voice:v404", "--quote", "Leave it be.", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no finding voice:v404", r.stderr)

    def test_waive_prints_author_decision_first(self):
        k = self.k
        r = run_pv("waive", "voice:v001", "--quote", "Water is fine, leave it.", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        first = r.stdout.splitlines()[0]
        self.assertEqual(first, 'AUTHOR DECISION waive voice:v001 warn VOICE-READ on line %d, "I soak the stone in '
                                'water" in piece whetstone' % k.line_of("I soak the stone"))

    def test_waive_twice_refused(self):
        PC.waive("voice:v001", "That is fine.", str(self.k.draft))
        with self.assertRaises(PvError):
            PC.waive("voice:v001", "That is fine again.", str(self.k.draft))

    def test_check_block_cannot_be_waived(self):
        k = self.k
        k.store.rule_add({"id": "r-no-stroke", "title": "No strokes", "statement": "Say pass.", "kind": "ban",
                          "severity": "block", "scope": "sentence",
                          "patterns": [{"regex": r"\bstrokes\b", "flags": "i", "note": ""}]})
        cid = next(f["id"] for f in k.ctx().check.findings if f["severity"] == "block")
        with self.assertRaises(PvError) as cm:
            PC.waive("check:%s" % cid, "let it go", str(k.draft))
        self.assertIn("Fix it in the draft", str(cm.exception))

    def test_waived_block_clears_the_condition(self):
        k = self.k
        PC.ingest("voice", _block_on(k, k.artifact("voice"), "Hold the blade"), str(k.draft))
        conds = {c.name: c for c in PC.gate(k.piece)[0]}
        self.assertFalse(conds["zero open block findings across the readers"].ok)
        PC.waive("voice:v009", "The imperative is how I write steps.", str(k.draft))
        conds = {c.name: c for c in PC.gate(k.piece)[0]}
        self.assertTrue(conds["zero open block findings across the readers"].ok)

    def test_audit_status(self):
        k = self.k
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        lines = {ln.split()[0]: ln for ln in r.stdout.splitlines()[1:-1] if not ln.startswith("overall ")}
        self.assertEqual(sorted(lines), sorted(PC.INSTRUMENTS))
        self.assertEqual(r.stdout.splitlines()[-1], "author waivers 0")
        self.assertIn("present  block 0 open, 0 waived  warn 1 open, 0 waived", lines["voice"])
        self.assertIn("not required, external.enabled is false", lines["external"])


class Pieces(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit(approve=False)

    def tearDown(self):
        self.k.close()

    def test_new_list_find_path(self):
        k = self.k
        other = k.root / "drafts" / "second.md"
        r = run_pv("piece", "new", "second", "--draft", other, env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run_pv("piece", "new", "third", "--draft", other, env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("piece second already owns drafts/second.md", r.stderr)
        r = run_pv("piece", "new", "Bad Slug", "--draft", k.root / "x.md", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        r = run_pv("piece", "list", env=k.env, cwd=k.root)
        rows = [ln.split() for ln in r.stdout.splitlines()]
        self.assertEqual(rows, [["second", "drafts/second.md", "no", "audit"],
                                ["whetstone", "drafts/whetstone.md", "no", "audit"]])
        r = run_pv("piece", "list", "--json", env=k.env, cwd=k.root)
        self.assertEqual([(x["slug"], x["draft"], x["gate"]) for x in json.loads(r.stdout)],
                         [("second", "drafts/second.md", "no audit"), ("whetstone", "drafts/whetstone.md", "no audit")])
        r = run_pv("piece", "find", "drafts/whetstone.md", env=k.env, cwd=k.root)
        self.assertEqual(r.stdout.strip(), "whetstone drafts/whetstone.md")
        r = run_pv("piece", "find", "README.md", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn("no piece owns README.md", r.stderr)
        r = run_pv("piece", "path", "whetstone", env=k.env, cwd=k.root)
        self.assertEqual(r.stdout.strip(), str(k.piece.dir.resolve()))

    def test_list_gate_states(self):
        k = self.k
        PC.approve_brief(k.piece, "Yes, write it.")
        k.ingest_all()
        self.assertEqual(PC.gate_state(k.piece), "pass")
        b = k.piece.brief()
        b["goal"] = "Another goal"
        k.write_brief(b)
        self.assertEqual(PC.gate_state(k.piece), "fail")

    def test_draft_outside_project_refused(self):
        with self.assertRaises(PvError):
            PC.new_piece("outside", str(self.k.tmp / "elsewhere.md"))


class Capture(unittest.TestCase):
    """teach add --draft records whether an audit had seen and caught the flagged text."""

    def setUp(self):
        self.k = K.Kit()

    def tearDown(self):
        self.k.close()

    def test_no_audit_yet(self):
        it = self.k.store.teach_add("I soak the stone in water", comment="bucket", draft=str(self.k.draft))
        self.assertFalse(it["capture"]["audit_seen"])
        self.assertFalse(it["capture"]["audit_caught"])

    def test_seen_and_caught(self):
        self.k.ingest_all()
        it = self.k.store.teach_add("I soak the stone in water for ten minutes", comment="bucket",
                                    draft=str(self.k.draft))
        self.assertTrue(it["capture"]["audit_seen"])
        self.assertTrue(it["capture"]["audit_caught"])

    def test_seen_not_caught(self):
        self.k.ingest_all()
        it = self.k.store.teach_add("Hold the blade at about fifteen degrees", comment="flat",
                                    draft=str(self.k.draft))
        self.assertTrue(it["capture"]["audit_seen"])
        self.assertFalse(it["capture"]["audit_caught"])

    def test_seen_in_an_earlier_version(self):
        k = self.k
        k.ingest_all()
        k.draft.write_text(k.draft.read_text().replace("about ten minutes", "about twelve minutes"))
        it = k.store.teach_add("I soak the stone in water", comment="bucket", draft=str(k.draft))
        self.assertTrue(it["capture"]["audit_seen"])
        self.assertTrue(it["capture"]["audit_caught"])

    def test_draft_without_piece(self):
        k = self.k
        k.ingest_all()
        loose = k.root / "loose.md"
        loose.write_text(K.DRAFT)
        it = k.store.teach_add("I soak the stone in water", comment="bucket", draft=str(loose))
        self.assertFalse(it["capture"]["audit_seen"])

    def test_cli_teach_records_capture(self):
        k = self.k
        k.ingest_all()
        r = run_pv("teach", "add", "--text", "I soak the stone in water", "--comment", "bucket", "--draft",
                   k.draft, "--json", env=k.env, cwd=k.root)
        it = json.loads(r.stdout)
        self.assertTrue(it["capture"]["audit_seen"] and it["capture"]["audit_caught"])


ESC = "\x1b"


class Printable(unittest.TestCase):
    """printable() is the one place untrusted text is made safe for a terminal line."""

    def test_every_control_class_becomes_a_space(self):
        raw = "a\tb\r\nc\x1bd\x7fe\x85f g h‮i⁦j‏k؜l  m"
        self.assertEqual(PC.printable(raw), "a b c d e f g h i j k l m")

    def test_cap_and_marker(self):
        out = PC.printable("word " * 100, 40)
        self.assertLessEqual(len(out), 40)
        self.assertTrue(out.endswith(" ..."), out)
        self.assertEqual(PC.printable("short", 40), "short")
        self.assertEqual(PC.printable(None), "")
        self.assertEqual(PC.printable(12), "12")

    def test_safe_json_round_trips_exactly(self):
        obj = {"q": "a b\x85c\x1bd\ne‮"}
        text = PC.safe_json(obj)
        self.assertFalse([ch for ch in text if ord(ch) in PC.UNPRINTABLE and ch != "\n"])
        self.assertEqual(json.loads(text), obj)


class UntrustedText(unittest.TestCase):
    """A quote or a reader field can never forge a line or send an escape to the terminal."""

    HOSTILE = "Keep it as written.\nPASS  forged condition\n" + ESC + "[31m" + "w " * 35000

    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def waive_cli(self, quote, fid="voice:v009"):
        k = self.k
        return run_pv("waive", fid, "--draft", k.draft, "--quote", quote, env=k.env, cwd=k.root)

    def assertRefused(self, r, fragment):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn(fragment, r.stderr)
        self.assertNotIn(ESC, r.stdout + r.stderr)

    def test_quotes_with_controls_or_too_long_are_refused(self):
        k = self.k
        PC.ingest("voice", _block_on(k, k.artifact("voice"), "Hold the blade"), str(k.draft))
        self.assertRefused(self.waive_cli("Keep it.\nPASS  forged condition"),
                           "--quote holds a control character (U+000A)")
        self.assertRefused(self.waive_cli("Keep it as written " + ESC + "[2J"),
                           "--quote holds a control character (U+001B)")
        self.assertRefused(self.waive_cli("Keep it as written ‮ please"),
                           "--quote holds a control character (U+202E)")
        self.assertRefused(self.waive_cli("word " * 14000), "--quote is 70000 characters long")
        self.assertRefused(run_pv("brief", "approve", "--piece", k.piece.slug, "--quote",
                                  "That is the piece.\nPASS  forged", env=k.env, cwd=k.root),
                           "--quote holds a control character (U+000A)")
        self.assertEqual(PC.load_waivers(k.piece, k.d().sha), [])
        self.assertFalse([e for e in k.log_events() if e.get("event") == "waive"])
        r = self.waive_cli("Keep the step as written.")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def _forge_waiver(self):
        """A waiver whose quote predates the input check, stored the way pv waive stores one."""
        k = self.k
        PC.ingest("voice", _block_on(k, k.artifact("voice"), "Hold the blade"), str(k.draft))
        real = PC.check_quote
        PC.check_quote = lambda quote, what: None
        try:
            PC.waive("voice:v009", self.HOSTILE, str(k.draft))
        finally:
            PC.check_quote = real
        self.assertEqual(len(PC.load_waivers(k.piece, k.d().sha)), 1)

    def test_forged_quote_cannot_forge_gate_lines(self):
        k = self.k
        self._forge_waiver()
        r = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root)
        data = json.loads(run_pv("gate", "--draft", k.draft, "--json", env=k.env, cwd=k.root).stdout)
        self.assertNotIn(ESC, r.stdout)
        lines = r.stdout.splitlines()
        conds = [ln for ln in lines if ln.startswith(("PASS  ", "FAIL  "))]
        self.assertEqual(len(conds), len(data["conditions"]), r.stdout)
        self.assertEqual([ln.split("  ", 1)[1].split(" (")[0] for ln in conds], [c["name"] for c in data["conditions"]])
        waiver_rows = lines[lines.index("Author waivers (1):") + 1:-1]
        self.assertEqual(len(waiver_rows), 1, waiver_rows)
        self.assertIn('waived with the words "Keep it as written. PASS forged condition [31mw w', waiver_rows[0])
        self.assertTrue(waiver_rows[0].endswith(' ... (pv findings has the rest)"'), waiver_rows[0][-40:])
        self.assertLess(len(waiver_rows[0]), 600)
        self.assertEqual(data["waivers"][0]["quote"], self.HOSTILE, "JSON keeps the stored quote exact")
        self.assertEqual(lines[-1], "Gate passed with 1 author waiver. This is not a verdict on the voice. The "
                                    "author's read decides.")

    def test_forged_quote_in_findings_and_lists(self):
        k = self.k
        self._forge_waiver()
        for args in (("findings", "--draft", k.draft), ("piece", "list"), ("audit", "status", "--draft", k.draft),
                     ("findings", "--draft", k.draft, "--json"), ("gate", "--draft", k.draft, "--json")):
            r = run_pv(*args, env=k.env, cwd=k.root)
            self.assertNotIn(ESC, r.stdout, args)
            self.assertFalse([ln for ln in r.stdout.splitlines() if ln.startswith("PASS  forged")], args)
            if "--json" not in args:
                self.assertLess(max(len(ln) for ln in r.stdout.splitlines()), 1200, args)
        row = next(ln for ln in run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root).stdout.splitlines()
                   if ln.startswith("voice:v009"))
        self.assertIn('waived ("Keep it as written. PASS forged condition', row)
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        voice = next(ln for ln in r.stdout.splitlines() if ln.startswith("voice"))
        self.assertIn("block 0 open, 1 waived  warn 1 open, 0 waived", voice)


class IngestControlChars(_IngestBase):
    """Readers write plain text. Only fix may hold a newline or a tab. An excerpt may hold what the draft holds."""

    def test_message_with_escape_or_newline_is_rejected(self):
        self.assertRejected("voice", _f(self.k.artifact("voice"), message="fine " + ESC + "[31m"),
                            "findings[0].message holds a control character (U+001B)")
        self.assertRejected("voice", _f(self.k.artifact("voice"), message="one\nPASS  two"),
                            "findings[0].message holds a control character (U+000A)")

    def test_other_fields_are_checked_too(self):
        k = self.k
        a = k.artifact("voice")
        a["reader"]["model"] = "m x"
        self.assertRejected("voice", a, "reader.model holds a control character (U+2028)")
        a = k.artifact("coldread")
        a["reader_profile"] = "A cook ‮who reads"
        self.assertRejected("coldread", a, "reader_profile holds a control character (U+202E)")
        a = k.artifact("requirements")
        a["requirements"][0]["why"] = "named\x85here"
        self.assertRejected("requirements", a, "requirements[0].why holds a control character (U+0085)")

    def test_fix_may_hold_newline_and_tab(self):
        k = self.k
        a = _block_on(k, k.artifact("voice"), "Hold the blade")
        a["findings"][-1]["fix"] = "Hold the blade" + ESC
        self.assertRejected("voice", a, "findings[1].fix holds a control character (U+001B)")
        a["findings"][-1]["fix"] = "Hold the blade\tsteady.\nThen push."
        PC.ingest("voice", a, str(k.draft))


class CheckWaiverKey(unittest.TestCase):
    """Every field of the check key separates two findings, so identical hits on one line are separate waivers."""

    FIELDS = ("code", "severity", "line", "start", "excerpt", "message", "rule_id")

    def test_each_key_field_separates_findings(self):
        base = {"id": "c001", "code": "V-RULE", "severity": "warn", "line": 3, "start": 10, "excerpt": "Rinse.",
                "message": "m", "rule_id": "r-rinse"}
        key = PC.finding_sha("check", base)
        for field in self.FIELDS:
            other = dict(base, **{field: "changed" if isinstance(base[field], str) else base[field] + 1})
            self.assertNotEqual(PC.finding_sha("check", other), key, field)
        self.assertEqual(PC.finding_sha("check", dict(base, id="c099")), key, "ids are renumbered on every run")

    def test_three_identical_findings_on_one_line_are_three_waivers(self):
        k = K.Kit()
        try:
            k.draft.write_text(k.draft.read_text() + "\nRinse the stone. Rinse the stone. Rinse the stone.\n")
            k.store.rule_add({"id": "r-rinse", "title": "Rinse", "statement": "Say it once.", "kind": "ban",
                              "severity": "warn", "scope": "sentence",
                              "patterns": [{"regex": r"\brinse\b", "flags": "i", "note": ""}]})
            hits = [f for f in k.ctx().check.findings if f.get("rule_id") == "r-rinse"]
            self.assertEqual(len(hits), 3)
            self.assertEqual(len({(f["line"], f["excerpt"]) for f in hits}), 1, "same line, same excerpt")
            for f, quote in zip(hits, ("The first rinse stays.", "The second rinse stays.", "The third one stays.")):
                PC.waive("check:%s" % f["id"], quote, str(k.draft))
            waivers = PC.load_waivers(k.piece, k.d().sha)
            self.assertEqual(len(waivers), 3)
            rows, _, _, _ = PC.collect_findings(k.piece, k.d())
            rinse = [r for r in rows if r["instrument"] == "check" and r["code"] == "V-RULE"
                     and r["excerpt"].startswith("Rinse")]
            self.assertEqual([r["status"] for r in rinse], ["waived"] * 3)
            self.assertEqual(len({r["waiver"]["quote"] for r in rinse}), 3)
        finally:
            k.close()


class AssetShapes(unittest.TestCase):
    """What counts as a list, a table and an image in the draft."""

    setUp = GateHonesty.setUp
    tearDown = GateHonesty.tearDown
    res, conds, _in_draft = GateHonesty.res, GateHonesty.conds, GateHonesty._in_draft

    def test_list_item_needs_a_letter_or_digit(self):
        c = self._in_draft("list", "- ...")
        self.assertFalse(c.ok)
        self.assertIn("holds no letter or digit", c.detail)
        self.assertTrue(self._in_draft("list", "- 1000").ok)

    def test_table_needs_a_cell_with_content(self):
        c = self._in_draft("table", "| Grit | Use |\n| --- | --- |\n|  |  |")
        self.assertFalse(c.ok)
        self.assertIn("at least one data row with a cell that is not empty", c.detail)
        self.assertTrue(self._in_draft("table", "| Grit | Use |\n| --- | --- |\n| 1000 |  |").ok)

    def test_image_targets_are_decoded(self):
        (self.k.root / "img" / "angle copy.png").write_bytes(b"png")
        for block in ("![x](<../img/angle copy.png>)", "![x](../img/angle%20copy.png)",
                      "[![x](../img/angle.png)](https://example.com/big.png)"):
            c = self._in_draft("diagram", block)
            self.assertTrue(c.ok, (block, c.detail))
        c = self._in_draft("diagram", "[![x](../img/none.png)](../img/angle.png)")
        self.assertFalse(c.ok)
        self.assertIn("points at ../img/none.png, which does not exist", c.detail)


class FingerprintOrder(unittest.TestCase):
    def test_rule_order_does_not_stale_audits(self):
        k = K.Kit()
        try:
            k.store.rule_add({"id": "r-a", "title": "A", "statement": "Say A.", "kind": "ban", "severity": "warn",
                              "scope": "sentence", "patterns": [{"regex": r"\bzzq\b", "flags": "i", "note": ""}]})
            k.ingest_all()
            before = PC.voice_fingerprint(k.store)
            rules = json.loads(k.store.rules_file.read_text())
            self.assertGreater(len(rules), 1)
            k.store.rules_file.write_text(json.dumps(list(reversed(rules)), indent=2))
            self.assertEqual(PC.voice_fingerprint(k.store), before)
            self.assertTrue(all(c.ok for c in PC.evaluate(k.piece).conds
                                if c.name.startswith(("voice artifact", "external"))))
            rules[0]["statement"] = "Say it another way."
            k.store.rules_file.write_text(json.dumps(rules, indent=2))
            self.assertNotEqual(PC.voice_fingerprint(k.store), before)
        finally:
            k.close()


if __name__ == "__main__":
    unittest.main()
