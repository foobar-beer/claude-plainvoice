"""Items 65 to 67, from the third real trial: each reader's overall in pv findings, pv's work directory and
--out. A paragraph reused from the corpus is counted on its own."""

import datetime
import json
import os
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import piece as PC
from plainvoice import work as W

OVERALL = "the voice reader says the draft sounds like the author"


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)


# 65. The readers' overall in pv findings ------------------------------------------------------------------

class Overall(_Base):
    def test_findings_json_carries_each_readers_overall(self):
        k = self.k
        a = k.artifact("voice")
        reasons = ["The steps carry their reasons the way the sink-stone notes do. " * 5,
                   "The second reason, whole as the reader wrote it."]
        a["overall"]["reasons"] = reasons
        PC.ingest("voice", a, str(k.draft))
        doc = json.loads(self.pv("findings", "--draft", k.draft, "--json").stdout)
        n = len(a["paragraphs"])
        self.assertEqual(doc["overall"]["voice"], {
            "answer": "yes", "confidence": "medium", "reasons": reasons, "corpus_gap": "",
            "paragraphs": {"yes": n, "no": 0, "cannot_tell": 0, "reused_from_corpus": 0}})
        self.assertEqual(doc["overall"]["coldread"], {
            "would_i_act": "yes", "why": "Ten minutes and one stone is cheap enough to try.", "could_not_restate": 0})
        self.assertNotIn("external", doc["overall"])

    def test_text_prints_the_whole_reasons_and_the_cold_line(self):
        k = self.k
        a = k.artifact("voice")
        long = ("The steps carry their reasons the way the sink-stone notes do, one clause at a time and with "
                "the number first, which is how the corpus explains a tool to someone who owns one. ") * 3
        a["overall"]["reasons"] = [long.strip()]
        PC.ingest("voice", a, str(k.draft))
        r = self.pv("findings", "--draft", k.draft)
        out = K.unwrap(r.stdout)
        self.assertTrue(out[0].endswith(PC.after_because(long.strip())), out[0][-60:])
        self.assertGreater(len(r.stdout.splitlines()[0:4]), 2)
        self.assertIn("overall coldread would act yes, because ten minutes and one stone is cheap enough to try; "
                      "could not restate 0 sentences", out)


# 66. The work directory and --out -------------------------------------------------------------------------

class Work(_Base):
    def new(self):
        r = self.pv("work", "new", "--piece", "whetstone")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_work_new_makes_a_directory_under_plainvoice_work(self):
        w = self.new()
        self.assertTrue(os.path.isdir(w))
        self.assertRegex(os.path.basename(w), r"^whetstone-\d{8}T\d{6}Z(-\d+)?$")
        self.assertEqual(os.path.dirname(w), str(W.work_root(self.k.root)))
        # Two in the same second get distinct names.
        self.assertNotEqual(self.new(), w)

    def test_every_listed_command_takes_out(self):
        p = __import__("plainvoice.cli", fromlist=["build_parser"]).build_parser()
        for path in W.OUT_COMMANDS:
            sp = W._subparser(p, path)
            with self.subTest(command=" ".join(path)):
                self.assertIsNotNone(sp)
                self.assertTrue(any("--out" in a.option_strings for a in sp._actions))

    def test_out_writes_the_file_and_says_so(self):
        k = self.k
        w = self.new()
        for argv, name in ((["pack", "reader", "--piece", "whetstone", "--draft", k.draft, "--for", "cold"], "cold.md"),
                           (["pack", "writer", "--piece", "whetstone"], "writer.md"),
                           (["findings", "--draft", k.draft], "findings.txt"),
                           (["gate", "--draft", k.draft], "gate.txt"),
                           (["brief", "show", "--piece", "whetstone"], "brief.md")):
            with self.subTest(command=argv[:2]):
                plain = self.pv(*argv)
                target = os.path.join(w, name)
                r = self.pv(*(argv + ["--out", target]))
                self.assertEqual(r.returncode, plain.returncode, r.stderr)
                with open(target, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), plain.stdout)
                self.assertEqual(r.stdout, "wrote %s (%d lines)\n" % (target, plain.stdout.count("\n")))

    def test_out_outside_the_project_plainvoice_is_allowed(self):
        target = self.k.tmp / "outside.md"
        r = self.pv("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "cold",
                    "--out", target)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(target.is_file())

    def test_out_is_refused_inside_plainvoice_and_on_a_missing_directory(self):
        k = self.k
        pvdir = k.root / ".plainvoice"
        for target, needle in ((pvdir / "x.md", "which holds what pv records"),
                               (pvdir / "pieces" / "whetstone" / "brief.json", "which holds what pv records"),
                               (k.root / "nope" / "x.md", "names a directory that does not exist"),
                               (k.root, "is a directory")):
            with self.subTest(target=str(target)[-30:]):
                before = target.read_bytes() if target.is_file() else None
                r = self.pv("findings", "--draft", k.draft, "--out", target)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn(needle, r.stderr)
                if before is not None:
                    self.assertEqual(target.read_bytes(), before)
        link = W.work_root(k.root)
        link.mkdir(parents=True, exist_ok=True)
        os.symlink(k.root / ".plainvoice" / "pieces" / "whetstone" / "brief.json", link / "link.json")
        r = self.pv("findings", "--draft", k.draft, "--out", link / "link.json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("is a symlink", r.stderr)

    def test_an_artifact_written_in_the_work_directory_is_ingested_from_there(self):
        w = self.new()
        p = os.path.join(w, "coldread.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(self.k.artifact("coldread"), fh)
        r = self.pv("audit", "ingest", "coldread", p, "--draft", self.k.draft)
        self.assertEqual(r.returncode, 0, r.stdout)

    def made(self, stamp, slug="whetstone"):
        """A directory as pv work new makes it, with its marker, at a given stamp."""
        d = W.work_root(self.k.root) / ("%s-%s" % (slug, stamp))
        d.mkdir(parents=True)
        (d / W.MARKER).write_text(json.dumps({"schema": W.SCHEMA_MARKER, "piece": slug, "created": stamp}),
                                  encoding="utf-8")
        return d

    def test_list_and_prune(self):
        k = self.k
        base = W.work_root(k.root)
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)).strftime(W.STAMP)
        d_old = self.made(old)
        (d_old / "a.md").write_text("x", encoding="utf-8")
        fresh = self.new()
        hand = base / ("whetstone-%s-7" % old)
        hand.mkdir()                     # named like pv's but without its marker
        (hand / "mine.md").write_text("mine", encoding="utf-8")
        (base / "not-ours").mkdir()
        (base / "a-99999999T999999Z").mkdir()
        r = self.pv("work", "list")
        lines = r.stdout.splitlines()
        self.assertEqual(lines[-1], "2 work directories under %s" % base)
        self.assertRegex(lines[0], r"whetstone-%s  piece whetstone, 10\.0 days old, 1 file$" % old)
        self.assertIn("skipped 1 directory whose name holds no valid UTC time: a-99999999T999999Z", lines)
        self.assertIn("left alone 2 entries pv work new did not make: not-ours, whetstone-%s-7" % old, lines)
        r = self.pv("work", "prune", "--older-than", "7")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "removed %s" % d_old)
        self.assertEqual(r.stdout.splitlines()[-1], "removed 1 work directory older than 7 days; 1 left")
        self.assertTrue(os.path.isdir(fresh))
        self.assertTrue((hand / "mine.md").is_file())
        self.assertTrue((base / "not-ours").is_dir())
        r = self.pv("work", "prune", "--older-than", "0")
        self.assertEqual(r.stdout.splitlines()[-1], "removed 1 work directory older than 0 days; 0 left")
        self.assertTrue((hand / "mine.md").is_file())

    def test_older_than_takes_a_finite_number(self):
        for bad in ("-1", "nan", "inf", "-inf", "x", "1e999"):
            with self.subTest(value=bad):
                r = self.pv("work", "prune", "--older-than=" + bad)
                self.assertEqual(r.returncode, 2)
                self.assertIn("takes a number of days, 0 or more", r.stderr)
        r = self.pv("work", "prune", "--older-than", "1")
        self.assertIn("older than 1 day;", r.stdout)

    def test_a_directory_of_no_piece_and_a_symlinked_one_are_never_removed(self):
        k = self.k
        base = W.work_root(k.root)
        stray = self.made("20200101T000000Z", slug="nopiece")
        outside = k.tmp / "elsewhere"
        outside.mkdir()
        (outside / W.MARKER).write_text(json.dumps({"schema": W.SCHEMA_MARKER, "piece": "whetstone"}),
                                        encoding="utf-8")
        (outside / "keep.md").write_text("keep", encoding="utf-8")
        os.symlink(outside, base / "whetstone-20200101T000000Z")
        r = self.pv("work", "prune", "--older-than", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(stray.is_dir())
        self.assertTrue((outside / "keep.md").is_file())

    def test_a_symlinked_work_root_is_neither_listed_nor_pruned(self):
        k = self.k
        target = k.tmp / "records"
        target.mkdir()
        (target / "keep.md").write_text("keep", encoding="utf-8")
        W.work_root(k.root).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, W.work_root(k.root))
        r = self.pv("work", "list")
        self.assertIn("pv lists no work directory: %s is a symlink, which pv does not follow" % W.work_root(k.root),
                      r.stdout)
        r = self.pv("work", "prune", "--older-than", "0")
        self.assertEqual(r.returncode, 2)
        self.assertTrue((target / "keep.md").is_file())
        r = self.pv("work", "new", "--piece", "whetstone")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(os.listdir(target), ["keep.md"])


# 67. A paragraph reused from the corpus -------------------------------------------------------------------

class Reused(_Base):
    def setUp(self):
        self.k = K.Kit()
        # The second paragraph of the kit draft, as the author once wrote it, is a corpus file of its own.
        para = [p for p in self.k.d().voice_paragraphs()][0]
        self.text = " ".join(u.text for u in self.k.d().doc.units if u.para == para)
        self.k.store.corpus_add(("# A soak note\n\n" + self.text + "\n").encode("utf-8"), "own-hand", "workshop",
                                name="soak-note.md")
        self.k.ingest_all()

    def reused(self, a, para, why="Reused from corpus: this is the sink-stone note word for word.", **kw):
        p = next(x for x in a["paragraphs"] if x["para"] == para)
        p.update(would_author_write_it="cannot tell", why=why, **kw)
        return p

    def corpus_file(self):
        return "soak-note.md"

    def test_the_gate_and_findings_count_a_reused_paragraph_on_its_own(self):
        k = self.k
        a = k.artifact("voice")
        paras = [p["para"] for p in a["paragraphs"]]
        self.reused(a, paras[0], reused_from=self.corpus_file())
        a["overall"].update(answer="cannot tell", corpus_gap="The corpus has nothing about grit numbers.")
        PC.ingest("voice", a, str(k.draft))
        c = {x.name: x for x in PC.evaluate(k.piece).conds}[OVERALL]
        tally = "%d of %d paragraphs yes, 1 cannot tell (paragraph %d), 1 of them reused from the corpus " \
                "(paragraph %d)" % (len(paras) - 1, len(paras), paras[0], paras[0])
        self.assertIn(tally, c.detail)
        out = K.unwrap(self.pv("findings", "--draft", k.draft).stdout)
        self.assertIn(tally, out[0])
        doc = json.loads(self.pv("findings", "--draft", k.draft, "--json").stdout)
        self.assertEqual(doc["overall"]["voice"]["paragraphs"]["reused_from_corpus"], 1)

    def test_the_why_alone_marks_it(self):
        a = self.k.artifact("voice")
        para = a["paragraphs"][0]["para"]
        self.reused(a, para)
        self.assertEqual(PC.reused_paragraphs(a), [para])
        self.reused(a, para, why="The corpus has nothing about grit numbers, so I cannot tell.")
        self.assertEqual(PC.reused_paragraphs(a), [])

    def test_for_an_overall_yes_a_reused_paragraph_is_cannot_tell(self):
        # Two of three paragraphs reused: more than a third cannot tell, so an overall yes is refused.
        k = self.k
        a = k.artifact("voice")
        for p in a["paragraphs"][:2]:
            self.reused(a, p["para"])
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", a, str(k.draft))
        self.assertIn("overall.answer is yes, but 2 of 3 prose paragraphs are cannot tell, more than a third",
                      cm.exception.render())

    def test_the_voice_pack_says_how_to_answer_a_reused_paragraph(self):
        from plainvoice import pack as PK
        text = PK.reader_pack("voice", str(self.k.draft), self.k.piece, self.k.store)
        para = sorted(self.k.d().voice_paragraphs())[0]
        self.assertIn("A paragraph the pack marks \"follows the corpus\" (para %d) is the author's own text, reused. "
                      "Answer it `cannot tell`, since the author's words cannot be judged against themselves. Give "
                      "it a `why` of at least 3 words that says where the author wrote it. Name one of the files "
                      "the pack lists for it in `reused_from`." % para, text)

    def test_reused_from_names_a_file_of_the_corpus_index(self):
        k = self.k
        for value, needle in (("no-such.md", "reused_from no-such.md is not a file the pack lists for paragraph"),
                              ("", "reused_from must name the corpus file"), (7, "reused_from must name the corpus")):
            a = k.artifact("voice")
            self.reused(a, a["paragraphs"][0]["para"], reused_from=value)
            a["overall"].update(answer="cannot tell", corpus_gap="Nothing about grit numbers.")
            with self.subTest(value=value), self.assertRaises(PC.Rejected) as cm:
                PC.ingest("voice", a, str(k.draft))
            self.assertIn(needle, cm.exception.render())
        a = k.artifact("voice")
        a["paragraphs"][0]["reused_from"] = self.corpus_file()
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", a, str(k.draft))
        self.assertIn("names reused_from, so it is answered cannot tell", cm.exception.render())


if __name__ == "__main__":
    unittest.main()
