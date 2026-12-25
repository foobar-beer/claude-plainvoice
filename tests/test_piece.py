"""Piece workspace: brief, approval, ingest rejections, gate conditions, waivers and capture."""

import json
import unittest

import piecekit as K
from helpers import run_pv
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


def _block_on(k, a, needle, code="VOICE-READ", evidence=None):
    line = k.line_of(needle)
    a["findings"].append({"id": "v009", "code": code, "severity": "block", "line": line, "excerpt": needle,
                          "message": "m", "evidence": evidence or [k.dev_flag["id"]], "fix": needle + " fixed",
                          "status": "open"})
    return a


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
     "evidence is empty; every facts finding cites at least one fact, requirement or asset id"),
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
     "evidence F9 is not a fact, requirement or asset id of the brief"),
    ("evidence_brief_unknown_requirements", "requirements", lambda k, a: dict(a, findings=[{
        "id": "q001", "code": "REQ-AVOID", "severity": "block", "line": 1, "excerpt": "# Sharpening",
        "message": "m", "evidence": ["Q7"], "fix": None, "status": "open"}]),
     "evidence Q7 is not a fact, requirement or asset id of the brief"),
    ("fix_missing_voice", "voice", lambda k, a: _f(a, fix=None), "fix must hold the full replacement text"),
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
     "candidate 'c077' is not a candidate in pv check of this draft (candidates are c001)"),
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
     "says defect, but no finding covers the candidate's text on line"),
    ("dispositions_missing", "voice", lambda k, a: dict(a, dispositions=[]), "dispositions is missing c001"),
    # Voice paragraphs.
    ("paragraphs_not_list", "voice", lambda k, a: dict(a, paragraphs=None), "paragraphs must be a list"),
    ("paragraph_not_object", "voice", lambda k, a: dict(a, paragraphs=[3] + a["paragraphs"][1:]),
     "paragraphs[0] must be an object"),
    ("paragraph_index", "voice", lambda k, a: _para(a, 0, para=99), "para 99 is not a paragraph index of this draft"),
    ("paragraph_twice", "voice", lambda k, a: dict(a, paragraphs=a["paragraphs"] + [a["paragraphs"][0]]),
     "(para 1) is listed twice"),
    ("paragraph_read", "voice", lambda k, a: _para(a, 0, read=False), "read must be true"),
    ("paragraph_verdict", "voice", lambda k, a: _para(a, 0, would_author_write_it="maybe"),
     "would_author_write_it 'maybe' must be yes or no"),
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
     "says the author would not write it, but no finding sits on lines 1 to 1"),
    ("paragraphs_missing", "voice", lambda k, a: dict(a, paragraphs=a["paragraphs"][1:]), "paragraphs is missing para 1"),
    # Facts map.
    ("map_not_list", "facts", lambda k, a: dict(a, map={}), "map must be a list"),
    ("map_not_object", "facts", lambda k, a: dict(a, map=[1] + a["map"][1:]), "map[0] must be an object"),
    ("map_unit_unknown", "facts", lambda k, a: _map(a, 0, unit=500), "unit 500 is not a unit number of this draft"),
    ("map_unit_heading", "facts", lambda k, a: _map(a, 0, unit=1), "unit 1 is a heading, which the map leaves out"),
    ("map_unit_twice", "facts", lambda k, a: dict(a, map=a["map"] + [a["map"][0]]), "is mapped twice"),
    ("map_text_sha", "facts", lambda k, a: _map(a, 0, text_sha="ab" * 32), "text_sha abababababab does not match"),
    ("map_class", "facts", lambda k, a: _map(a, 0, **{"class": "true"}), "class 'true' must be one of supported"),
    ("map_facts_type", "facts", lambda k, a: _map(a, 0, facts="F1"), "facts must be a list of fact ids"),
    ("map_fact_unknown", "facts", lambda k, a: _map(a, 0, facts=["F8"]), "names fact F8, which is not in the brief"),
    ("map_supported_empty", "facts", lambda k, a: _map(a, 0, facts=[]),
     "is supported, so facts must name the fact ids"),
    ("map_connective_why", "facts", lambda k, a: _map(a, 0, **{"class": "connective"}),
     "is connective, so why must say why"),
    ("map_bad_class_without_finding", "facts", lambda k, a: _fact_finding(k, a, "filler", "FACT-FILLER"),
     "is classed filler, but no FACT-FILLER finding sits on line"),
    ("map_missing_unit", "facts", lambda k, a: dict(a, map=a["map"][1:]), "map is missing unit 2"),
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
    ("cold_would_act", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], would_i_act="probably")),
     "answers.would_i_act 'probably' must be yes or no"),
    ("cold_why", "coldread", lambda k, a: dict(a, answers=dict(a["answers"], why="")),
     "answers.why must give the reason for would_i_act"),
    # External.
    ("external_status", "external", lambda k, a: dict(a, status="great"), "status 'great' must be one of ok"),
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
        a2 = next(a for a in stored["assets"] if a["id"] == "A2")
        self.assertIs(a2["file_exists"], True)
        self.assertIs(a2["reader_file_exists"], False)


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
            PC.approve_brief(self.k.piece, "yes")
        self.assertIn("goal must be a non-empty string", str(cm.exception))

    def test_approval_cleared_by_any_change(self):
        k = self.k
        PC.approve_brief(k.piece, "Approved.")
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
        PC.approve_brief(k.piece, "Approved.")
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
        conds, _ = PC.gate(self.k.piece)
        self.assertTrue(all(c.ok for c in conds), [c.line() for c in conds if not c.ok])
        lines, failed = PC.gate_lines(conds)
        self.assertEqual(failed, 0)
        self.assertEqual(lines[-1], "Instruments passed. This is not a verdict on the voice. The author's read decides.")
        for line in lines[:-1]:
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
        self.assertTrue(all(not c.ok for n, c in conds.items() if n != "brief approved and unchanged"
                            and n != "external reader ok"))

    def test_check_zero_block(self):
        self.k.store.rule_add({"id": "r-no-stroke", "title": "No strokes", "statement": "Say pass, not stroke.",
                               "kind": "ban", "severity": "block", "scope": "sentence",
                               "patterns": [{"regex": r"\bstrokes?\b", "flags": "i", "note": ""}]})
        self.assertOnlyFails("pv check has zero block findings")

    def _drop(self, inst):
        (self.k.piece.audit_dir(self.k.d().sha) / ("%s.json" % inst)).unlink()

    def test_voice_artifact(self):
        self._drop("voice")
        self.assertOnlyFails("voice artifact for the current draft",
                             also=("zero open block findings across the readers", "every check candidate dispositioned"))

    def test_facts_artifact(self):
        self._drop("facts")
        self.assertOnlyFails("facts artifact for the current draft",
                             also=("zero open block findings across the readers", "fact map covers every unit",
                                   "connective share within dials", "connective run within dials",
                                   "zero unsupported, filler or fabricated units", "no unit uses an unverified fact"))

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
        c = self.assertOnlyFails("every check candidate dispositioned")
        self.assertIn("have no disposition", c.detail)

    def _restore(self, inst, change):
        """Store an artifact through pv's own writer, as an older segmenter would have left it."""
        k = self.k
        p = k.piece.audit_dir(k.d().sha) / ("%s.json" % inst)
        a = json.loads(p.read_text())
        change(a)
        PC._store_artifact(k.piece, k.d(), inst, a, "test")

    def test_fact_map_covers_every_unit(self):
        self._restore("facts", lambda a: a.update(map=a["map"][1:]))
        self.assertOnlyFails("fact map covers every unit")

    def test_voice_paragraphs_rechecked(self):
        self._restore("voice", lambda a: a.update(paragraphs=a["paragraphs"][1:]))
        c = self.assertOnlyFails("voice artifact for the current draft",
                                 also=("zero open block findings across the readers",
                                       "every check candidate dispositioned"))
        self.assertIn("does not list every paragraph", c.detail)

    def test_artifact_changed_outside_pv(self):
        p = self.k.piece.audit_dir(self.k.d().sha) / "voice.json"
        a = json.loads(p.read_text())
        a["findings"] = []
        p.write_text(json.dumps(a))
        c = self.assertOnlyFails("voice artifact for the current draft",
                                 also=("zero open block findings across the readers",
                                       "every check candidate dispositioned"))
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
        b["angle"] = "Another angle"
        b["approval"] = {"by": "author", "at": "2026-01-01T00:00:00Z", "brief_sha": PC.brief_sha(b),
                         "quote": "Looks good."}
        self.k.write_brief(b)
        c = self.assertOnlyFails("brief approved and unchanged")
        self.assertIn("not recorded by pv brief approve", c.detail)

    def test_connective_share(self):
        art = self.k.artifact("facts")
        art["map"][1].update({"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(self.k.draft))
        c = self.assertOnlyFails("connective share within dials")
        self.assertIn("1 of 8 units", c.detail)

    def test_connective_run(self):
        self.k.store.dial_set("facts.connective_max_share", 0.5)
        art = self.k.artifact("facts")
        for n in (1, 2):
            art["map"][n].update({"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(self.k.draft))
        c = self.assertOnlyFails("connective run within dials")
        self.assertIn("longest run 2", c.detail)

    def test_zero_bad_units(self):
        k = self.k
        art = k.artifact("facts")
        u = k.d().map_units()[0]
        art["map"][0].update({"class": "filler", "facts": []})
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
        PC.approve_brief(self.k.piece, "Approved again.")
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
        (self.k.root / "img" / "angle.png").unlink()
        c = self.assertOnlyFails("every asset file exists")
        self.assertIn("A2 img/angle.png", c.detail)

    def test_every_asset_referenced(self):
        (self.k.root / "img" / "edge.png").write_bytes(b"png")
        b = self.k.piece.brief()
        b["assets"].append({"id": "A3", "kind": "screenshot", "purpose": "p", "shows": "s", "near": "S1",
                            "capture": "c", "path": "img/edge.png", "status": "ready"})
        b["outline"][0]["assets"].append("A3")
        b["approval"] = None
        self.k.write_brief(b)
        PC.approve_brief(self.k.piece, "Approved again.")
        c = self.assertOnlyFails("every asset referenced in the draft")
        self.assertIn("A3", c.detail)

    def test_in_draft_table_needs_its_block(self):
        k = self.k
        k.draft.write_text(k.draft.read_text().replace("| Grit | Use |", "Grit and use:"), encoding="utf-8")
        self.assertFalse(self.conds()["every asset file exists"].ok)

    def test_cold_reader_would_act(self):
        art = self.k.artifact("coldread")
        art["answers"]["would_i_act"] = "no"
        PC.ingest("coldread", art, str(self.k.draft))
        self.assertOnlyFails("cold reader would act")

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
        PC.ingest("external", art, str(k.draft))
        c = self.assertOnlyFails("external reader ok")
        self.assertIn("inconclusive", c.detail)
        PC.waive("external:status", "Grok is down today, go ahead.", str(k.draft))
        c = self.conds()["external reader ok"]
        self.assertTrue(c.ok)
        self.assertIn("waived by the author", c.detail)

    def test_external_ok_passes(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        PC.ingest("external", k.artifact("external"), str(k.draft))
        self.assertTrue(all(c.ok for c in self.conds().values()))

    def test_stale_audits_after_edit(self):
        k = self.k
        k.draft.write_text(k.draft.read_text().replace("about ten minutes", "about twelve minutes"))
        conds = self.conds()
        for inst in PC.READERS:
            self.assertFalse(conds["%s artifact for the current draft" % inst].ok)
        self.assertTrue(conds["brief approved and unchanged"].ok)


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
        r = run_pv("waive", "voice:v404", "--quote", "x", env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no finding voice:v404", r.stderr)

    def test_waive_twice_refused(self):
        PC.waive("voice:v001", "fine", str(self.k.draft))
        with self.assertRaises(PvError):
            PC.waive("voice:v001", "fine again", str(self.k.draft))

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
        lines = {ln.split()[0]: ln for ln in r.stdout.splitlines()[1:]}
        self.assertEqual(sorted(lines), sorted(PC.INSTRUMENTS))
        self.assertIn("present  block 0  warn 1", lines["voice"])
        self.assertIn("missing", lines["external"])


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
        self.assertEqual(r.returncode, 1)
        r = run_pv("piece", "path", "whetstone", env=k.env, cwd=k.root)
        self.assertEqual(r.stdout.strip(), str(k.piece.dir.resolve()))

    def test_list_gate_states(self):
        k = self.k
        PC.approve_brief(k.piece, "yes")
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


if __name__ == "__main__":
    unittest.main()
