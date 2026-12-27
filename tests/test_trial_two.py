"""Items 59 to 64, from the second real trial: ids are never cut, findings are never cut, a rejected artifact is
moved aside, the corpus keeps its metrics current, the trial banner shows once, the draft's title is its own
class and pv findings --since marks what is new on unchanged text."""

import json
import os
import re
import unittest
from pathlib import Path

import piecekit as K
from piecekit import run_pv
from plainvoice import pack as PK
from plainvoice import piece as PC
from plainvoice import work as W

LONG_RULE = "r-" + "-".join(["no-antithesis-or-contradiction-framing"] * 3)[:78]
LONG_MESSAGE = ("The sentence sets up a contrast the author never draws and then reverses it, which is the "
                "pattern the rule names. It does so with a word the corpus never uses in this place. " * 4).strip()


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)

    def conds(self):
        return {c.name: c for c in PC.evaluate(self.k.piece).conds}


# 59. No id is cut -------------------------------------------------------------------------------------------

class Ids(_Base):
    def add_long_rules(self):
        ids = []
        for n in range(3):
            rid = (LONG_RULE[:-1] + "abc"[n])[:80]
            self.assertGreaterEqual(len(rid), 78)
            self.k.store.rule_add({"id": rid, "title": "No contrast framing %d" % n,
                                   "statement": "Do not frame a point as not this but that.", "kind": "ban",
                                   "severity": "warn", "scope": "sentence",
                                   "patterns": [{"regex": r"\bnot only\b", "flags": "i", "note": ""}]})
            ids.append(rid)
        return ids

    def test_every_id_the_voice_pack_prints_is_accepted_as_evidence(self):
        k = self.k
        ids = self.add_long_rules()
        k.ingest_all()
        text = PK.reader_pack("voice", str(k.draft), k.piece, k.store)
        printed = re.findall(r"^### Rule (\S+)$", text, re.M)
        printed += re.findall(r"^### ([pf]\d{4,}) \(", text, re.M)
        for rid in ids:
            self.assertIn(rid, printed)
        self.assertNotIn(" ...", "\n".join(l for l in text.splitlines() if l.startswith("### ")))
        a = k.artifact("voice")
        a["findings"][0]["evidence"] = printed
        PC.ingest("voice", a, str(k.draft))
        stored = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())
        self.assertEqual(stored["findings"][0]["evidence"], printed)

    def test_a_long_finding_id_prints_whole(self):
        k = self.k
        a = k.artifact("voice")
        a["findings"][0]["id"] = "v" + "0" * 30 + "1"
        PC.ingest("voice", a, str(k.draft))
        out = K.unwrap(self.pv("findings", "--draft", k.draft).stdout)
        self.assertTrue(any(l.startswith("voice:v%s1 warn open" % ("0" * 30)) for l in out), out)

    def test_findings_and_the_gate_print_a_long_id_whole(self):
        k = self.k
        ids = self.add_long_rules()
        k.ingest_all()
        a = k.artifact("voice")
        a["findings"][0].update(evidence=[ids[0]], severity="block")
        PC.ingest("voice", a, str(k.draft))
        out = "\n".join(K.unwrap(self.pv("findings", "--draft", k.draft).stdout))
        self.assertIn("evidence: %s" % ids[0], out)
        r = self.pv("waive", "voice:v001", "--quote", "I keep the water, it is how I say it.")
        self.assertEqual(r.returncode, 0, r.stderr)
        gate = self.pv("gate", "--draft", k.draft).stdout
        self.assertIn("voice:v001", gate)


# 60. Findings print whole, gate lines cut only at 300 -------------------------------------------------------

class Whole(_Base):
    def long_finding(self):
        k = self.k
        a = k.artifact("voice")
        a["findings"][0]["message"] = LONG_MESSAGE
        a["findings"][0]["fix"] = "I soak the stone in a bucket " + "and wait " * 40 + "then start."
        PC.ingest("voice", a, str(k.draft))
        return a

    def test_findings_print_the_whole_message_wrapped(self):
        self.long_finding()
        r = self.pv("findings", "--draft", self.k.draft, "--open")
        self.assertNotIn(" ...", r.stdout)
        joined = K.unwrap(r.stdout)
        head = next(l for l in joined if l.startswith("voice:v001 "))
        self.assertTrue(head.endswith(" - " + LONG_MESSAGE), head[-80:])
        self.assertTrue(any(l.startswith("    fix (replace with): I soak the stone in a bucket")
                            and l.endswith("then start.") for l in joined))
        for line in r.stdout.splitlines():
            self.assertLessEqual(len(line), PC.WRAP_WIDTH, line)

    def test_the_wrap_joins_back_to_the_line(self):
        text = "v001 warn open L3 VOICE-READ \"x\" - " + LONG_MESSAGE
        lines = PC.wrapped(text)
        self.assertGreater(len(lines), 2)
        self.assertEqual(" ".join(l.strip() for l in lines), text)
        self.assertTrue(all(l.startswith(PC.WRAP_INDENT) for l in lines[1:]))

    def test_a_gate_line_cuts_a_sentence_only_past_300(self):
        exact = ("word " * 60).strip()[:300]
        self.assertEqual(PC.gate_text(exact), exact)
        long = ("word " * 80).strip()
        cut = PC.gate_text(long)
        self.assertTrue(cut.endswith(" ... (pv findings has the rest)"))
        self.assertLessEqual(len(cut) - len(PC.REST_IN_FINDINGS), 300)
        self.assertTrue(long.startswith(cut[:-len(PC.REST_IN_FINDINGS)]))

    def test_the_cold_line_keeps_a_why_under_300_whole(self):
        k = self.k
        a = k.artifact("coldread")
        why = ("I would not buy a stone for this, since the pull-through I own already gives me an edge that "
               "lasts the week and the draft never says what the stone does better than that, so I keep the one I "
               "have on the shelf.")
        self.assertGreater(len(why), 200)
        self.assertLess(len(why), 300)
        a["answers"].update(would_i_act="no", why=why)
        a["findings"] = [{"id": "cr001", "code": "COLD-NOACT", "severity": "block", "line": k.line_of("Ten minutes"),
                          "excerpt": "Ten minutes", "message": "No reason to switch.", "evidence": [], "fix": None,
                          "status": "open"}]
        PC.ingest("coldread", a, str(k.draft))
        self.assertEqual(self.conds()["cold reader would act"].detail,
                         'no, "%s"; could not restate 0 sentences' % why)


# 61. A rejected artifact is moved aside -------------------------------------------------------------------

class Rejected(_Base):
    """61 and 70. pv moves a rejected file aside only inside a work directory pv work new made."""

    def setUp(self):
        super().setUp()
        r = self.pv("work", "new", "--piece", "whetstone")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.work = Path(r.stdout.strip())

    def write(self, name, art, where=None):
        p = (where or self.work) / name
        p.write_text(json.dumps(art), encoding="utf-8")
        return p

    def test_a_rejected_file_is_moved_beside_itself_and_named(self):
        bad = self.k.artifact("coldread")
        bad["answers"]["would_i_act"] = "maybe"
        p = self.write("cold.json", bad)
        r = self.pv("audit", "ingest", "coldread", p, "--draft", self.k.draft)
        self.assertEqual(r.returncode, 1)
        moved = self.work / "cold.rejected-1.json"
        self.assertFalse(p.exists())
        self.assertTrue(moved.is_file())
        self.assertEqual(json.loads(moved.read_text()), bad)
        self.assertIn("pv moved the rejected file to %s. Read the draft again, write a new artifact that answers "
                      "every problem above and ingest that file." % moved, r.stdout)
        # A second rejection takes the next number.
        p = self.write("cold.json", bad)
        self.pv("audit", "ingest", "coldread", p, "--draft", self.k.draft)
        self.assertTrue((self.work / "cold.rejected-2.json").is_file())
        # The same content fixed only where the rejection named is judged on its own and stored.
        bad["answers"]["would_i_act"] = "yes"
        p = self.write("cold.json", bad)
        r = self.pv("audit", "ingest", "coldread", p, "--draft", self.k.draft)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(p.exists())

    def test_a_name_without_json_and_a_file_that_cannot_move(self):
        bad = self.k.artifact("coldread")
        bad["answers"]["would_i_act"] = "maybe"
        p = self.write("cold", bad)
        self.pv("audit", "ingest", "coldread", p, "--draft", self.k.draft)
        self.assertTrue((self.work / "cold.rejected-1.json").is_file())
        if os.geteuid() == 0:
            self.skipTest("root moves anywhere")
        sub = self.work / "ro"
        sub.mkdir()
        p = sub / "cold.json"
        p.write_text(json.dumps(bad), encoding="utf-8")
        os.chmod(sub, 0o555)
        try:
            r = self.pv("audit", "ingest", "coldread", p, "--draft", self.k.draft)
        finally:
            os.chmod(sub, 0o755)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Fix every problem above and ingest again.", r.stdout)
        self.assertIn("the rejected file stays at %s (" % p, r.stdout)
        self.assertTrue(p.exists())

    def test_nothing_outside_a_work_directory_is_ever_moved(self):
        k = self.k
        bad = k.artifact("coldread")
        bad["answers"]["would_i_act"] = "maybe"
        (k.root / "docs" / "art.json").write_text(json.dumps(bad), encoding="utf-8")
        hand = W.work_root(k.root) / "whetstone-20200101T000000Z"
        hand.mkdir()
        (hand / "cold.json").write_text(json.dumps(bad), encoding="utf-8")
        link = self.work / "link.json"
        os.symlink(k.root / "docs" / "art.json", link)
        stored = next(k.piece.audits_dir.glob("*/voice.json"))
        targets = [k.draft, k.piece.dir / "log.jsonl", k.piece.brief_file, k.store.path / "voice.json",
                   next(k.store.corpus_dir.glob("*.md")), k.root / "docs" / "whetstone-notes.md",
                   k.root / "img" / "angle.png", stored, k.tmp / "outside.json", k.root / "docs" / "art.json",
                   hand / "cold.json", link]
        (k.tmp / "outside.json").write_text(json.dumps(bad), encoding="utf-8")
        for t in targets:
            with self.subTest(target=str(t)[-40:]):
                self.assertTrue(os.path.lexists(t), t)
                before = t.read_bytes() if not t.is_symlink() else os.readlink(t)
                r = self.pv("audit", "ingest", "coldread", t, "--draft", k.draft)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("the rejected file stays at %s (" % PC.shown_path(t), r.stdout)
                self.assertTrue(os.path.lexists(t))
                self.assertEqual(t.read_bytes() if not t.is_symlink() else os.readlink(t), before)
                self.assertEqual(list(t.parent.glob(t.name.replace(".json", "") + "*.rejected-*")), [])


# 62. The corpus keeps its metrics current, the trial banner shows once ------------------------------------

class Corpus(_Base):
    def test_corpus_add_and_remove_recompute_the_metrics(self):
        k = self.k
        new = k.tmp / "more.md"
        new.write_text("I sharpen on Sundays. The stone sits by the sink all week, wet.\n", encoding="utf-8")
        r = self.pv("corpus", "add", new, "--provenance", "own-hand", "--register", "workshop")
        self.assertEqual(r.returncode, 0, r.stderr)
        last = r.stdout.strip().splitlines()[-1]
        self.assertRegex(last, r"^recomputed the voice metrics over \d+ confirmed files \(corpus sha [0-9a-f]{12}\); "
                               r"pv voice metrics shows them$")
        m = k.store.metrics()
        self.assertEqual(m["corpus_sha"], k.store.corpus_sha())
        r = self.pv("corpus", "remove", "more.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().splitlines()[-1].startswith("recomputed the voice metrics over"))
        self.assertEqual(k.store.metrics()["corpus_sha"], k.store.corpus_sha())


# 63. The draft's title ------------------------------------------------------------------------------------

TITLE = "# Sharpening a kitchen knife on a whetstone"


class Title(_Base):
    def test_the_first_h1_is_the_title(self):
        d = self.k.d()
        self.assertEqual(d.lines[d.title_unit().line - 1], TITLE)
        self.assertEqual(len(d.title_unit().text.split()), 7)

    def test_a_seven_word_title_is_accepted_as_title(self):
        self.assertEqual(self.k.artifact("facts")["map"][0]["class"], "title")
        self.assertTrue(self.conds()["fact map covers every unit"].ok)

    def test_the_title_takes_only_the_title_class(self):
        for cls in ("structure", "supported"):
            a = self.k.artifact("facts")
            a["map"][0].update({"class": cls, "facts": ["F1"] if cls == "supported" else [], "why": "x"})
            with self.subTest(cls=cls), self.assertRaises(PC.Rejected) as cm:
                PC.ingest("facts", a, str(self.k.draft))
            self.assertIn("map[0] (unit 1) is the draft's title, its first H1, so its class is title",
                          cm.exception.render())
        a = self.k.artifact("facts")
        a["map"][0]["facts"] = ["F1"]
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("facts", a, str(self.k.draft))
        self.assertIn("map[0] (unit 1) is the title, so it names no facts", cm.exception.render())
        a = self.k.artifact("facts")
        a["map"][1].update({"class": "title", "facts": []})
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("facts", a, str(self.k.draft))
        self.assertIn("map[1] (unit 2) is classed title, but only the draft's title, its first H1 on line 1, takes "
                      "that class", cm.exception.render())

    def test_other_headings_keep_the_six_word_rule(self):
        k = self.k
        text = k.draft.read_text(encoding="utf-8").replace(
            "\n| Grit |", "\n## A heading of exactly seven words here\n\n| Grit |", 1)
        k.draft.write_text(text, encoding="utf-8")
        k.ingest_all()
        a = k.artifact("facts")
        u = next(u for u in k.d().map_units() if u.text.startswith("A heading of"))
        e = next(e for e in a["map"] if e["unit"] == u.n)
        e.update({"class": "structure", "facts": [], "why": "section heading"})
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("facts", a, str(k.draft))
        self.assertIn("a label of more than 6 words states something", cm.exception.render())

    def test_setext_and_later_h1(self):
        d = PC.Draft.__new__(PC.Draft)
        for text, line in (("Intro text.\n\nThe Title Here\n==============\n\nBody.\n", 3),
                           ("## Section\n\n# Real Title\n\n# Second H1\n", 3), ("## Only a section\n", None)):
            p = self.k.tmp / "t.md"
            p.write_text(text, encoding="utf-8")
            t = PC.Draft(p).title_unit()
            with self.subTest(text=text[:20]):
                self.assertEqual(t.line if t else None, line)

    def test_the_requirements_reader_holds_the_title_to_the_working_title(self):
        k = self.k
        pack = PK.reader_pack("requirements", str(k.draft), k.piece, k.store)
        self.assertIn("## Title", pack)
        self.assertIn("Line 1 holds the draft's title, its first H1, as data:", pack)
        self.assertIn("Hold the title to the working title.", pack)
        self.assertIn('"title": {', pack)
        a = k.artifact("requirements")
        a.pop("title")
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("requirements", a, str(k.draft))
        self.assertIn('title must be {"line", "held_to_brief", "why"} for the draft\'s title on line 1; the artifact '
                      'leaves it out', cm.exception.render())
        a = k.artifact("requirements")
        a["title"]["held_to_brief"] = False
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("requirements", a, str(k.draft))
        self.assertIn("title is not held to the brief, so exactly one REQ-TITLE block finding sits on line 1 (there "
                      "are 0)", cm.exception.render())
        a["findings"] = [{"id": "q001", "code": "REQ-TITLE", "severity": "block", "line": 1,
                          "excerpt": TITLE, "message": "The title promises a whetstone guide for chefs.",
                          "evidence": [], "fix": None, "status": "open"}]
        PC.ingest("requirements", a, str(k.draft))
        c = self.conds()["every requirement met"]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "the title on line 1 not held to the brief")
        PC.waive("requirements:q001", "The title is mine, I chose it.", str(k.draft))
        c = self.conds()["every requirement met"]
        self.assertTrue(c.ok, c.detail)
        self.assertEqual(c.detail, "2 requirements and the title, 1 excused by waiver")

    def test_facts_pack_names_the_title_unit(self):
        pack = PK.reader_pack("facts", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("Unit 1 on line 1 is the draft's title, its first H1. Class it `title` with no facts", pack)


# 64. pv findings --since ----------------------------------------------------------------------------------

class Since(_Base):
    def second_round(self, edit=True):
        """Round 1 is the kit's ingest. Round 2 changes one sentence, then the readers raise findings."""
        k = self.k
        first = k.d().sha
        if edit:
            text = k.draft.read_text(encoding="utf-8").replace("Ten minutes is plenty.", "Ten minutes is enough.")
            k.draft.write_text(text, encoding="utf-8")
        k.ingest_all()
        return first

    def test_each_finding_is_marked(self):
        k = self.k
        first = self.second_round()
        a = k.artifact("facts")
        line = k.line_of("Ten minutes is enough.")
        a["findings"] = [
            {"id": "fx001", "code": "FACT-OVERSTATED", "severity": "block", "line": line,
             "excerpt": "Ten minutes is enough.", "message": "Enough is stronger than the source.", "evidence": ["F1"],
             "fix": None, "status": "open"},
            {"id": "fx002", "code": "FACT-OVERSTATED", "severity": "block", "line": k.line_of("A 1000 grit"),
             "excerpt": "A 1000 grit whetstone", "message": "About ten minutes, not ten.", "evidence": ["F1"],
             "fix": None, "status": "open"}]
        PC.ingest("facts", a, str(k.draft))
        r = self.pv("findings", "--draft", k.draft, "--since", first[:12])
        self.assertEqual(r.returncode, 0, r.stderr)
        out = K.unwrap(r.stdout)
        i = next(n for n, l in enumerate(out) if l.startswith("facts:fx001 "))
        self.assertIn("    since %s: new on changed text" % first[:12], out[i + 1:i + 4])
        i = next(n for n, l in enumerate(out) if l.startswith("facts:fx002 "))
        self.assertIn("    since %s: new on unchanged text" % first[:12], out[i + 1:i + 4])
        # The voice finding of the kit sits on an unchanged sentence in both rounds.
        i = next(n for n, l in enumerate(out) if l.startswith("voice:v001 "))
        self.assertIn("    since %s: carried" % first[:12], out[i + 1:i + 4])
        self.assertEqual(out[-1], "since draft %s: 1 carried, 1 new on changed text, 1 new on unchanged text"
                         % first[:12])
        doc = json.loads(self.pv("findings", "--draft", k.draft, "--since", first, "--json").stdout)
        self.assertEqual(doc["since"], {"draft_sha256": first, "changed_outside_pv": [], "counts": {
            "carried": 1, "new on changed text": 1, "new on unchanged text": 1}})
        marks = {f["id"]: f["since"]["mark"] for f in doc["findings"]}
        self.assertEqual(marks, {"voice:v001": "carried", "facts:fx001": "new on changed text",
                                 "facts:fx002": "new on unchanged text"})

    def test_the_gate_counts_findings_on_unchanged_text(self):
        k = self.k
        first = self.second_round()
        a = k.artifact("facts")
        a["findings"] = [{"id": "fx002", "code": "FACT-OVERSTATED", "severity": "block",
                          "line": k.line_of("A 1000 grit"), "excerpt": "A 1000 grit whetstone",
                          "message": "About ten minutes, not ten.", "evidence": ["F1"], "fix": None, "status": "open"}]
        PC.ingest("facts", a, str(k.draft))
        info = PC.evaluate(k.piece).info
        self.assertIn("1 open finding raised on text unchanged since draft %s, the one read before this; pv findings "
                      "--since %s marks each" % (first[:12], first[:12]), info)

    def test_no_earlier_draft_no_line_and_a_bad_sha(self):
        info = PC.evaluate(self.k.piece).info
        self.assertFalse([i for i in info if "unchanged since draft" in i])
        for ref, needle in (("xyz", "--since takes the sha of an earlier draft"),
                            ("0123456789ab", "no earlier draft with sha 0123456789ab")):
            r = self.pv("findings", "--draft", self.k.draft, "--since", ref)
            self.assertEqual(r.returncode, 2, r.stdout)
            self.assertIn(needle, r.stderr)


if __name__ == "__main__":
    unittest.main()
