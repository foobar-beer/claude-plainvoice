import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from helpers import FIXTURES, run_pv


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {"PLAINVOICE_HOME": str(self.dir / "voice"), "XDG_CONFIG_HOME": str(self.dir / "xdg")}

    def tearDown(self):
        self.tmp.cleanup()

    def pv(self, *args, code=0):
        r = run_pv(*args, env=self.env, cwd=self.dir)
        self.assertEqual(r.returncode, code, "pv %s\nstdout:\n%s\nstderr:\n%s" % (" ".join(map(str, args)),
                                                                                r.stdout, r.stderr))
        return r


class CheckCommand(Base):
    def test_bad_draft_blocks_with_run3_line_and_literal_excerpt(self):
        draft = FIXTURES / "bad_draft.md"
        r = self.pv("check", draft, code=1)
        line = next(l for l in r.stdout.splitlines() if " R-RUN3 block" in l)
        m = re.match(r'L(\d+) R-RUN3 block(?: \[[^\]]+\])?: "(.*)"(?:\.\.\.)? - ', line)
        self.assertIsNotNone(m, line)
        self.assertEqual(m.group(1), "4")
        self.assertIn(m.group(2), draft.read_text(encoding="utf-8"))
        tail = r.stdout.rstrip().splitlines()[-5:]
        self.assertEqual(tail[0], "voice none (shipped defaults only)")
        self.assertRegex(tail[1], r"^\d+ block$")
        self.assertRegex(tail[2], r"^\d+ warn$")
        self.assertRegex(tail[3], r"^\d+ candidate$")
        self.assertRegex(tail[4], r"^\d+ units read$")

    def test_clean_draft_passes(self):
        r = self.pv("check", FIXTURES / "clean_draft.md")
        self.assertIn("0 block", r.stdout)

    def test_json_output(self):
        src = (FIXTURES / "bad_draft.md").read_text(encoding="utf-8")
        r = self.pv("check", FIXTURES / "bad_draft.md", "--json", code=1)
        data = json.loads(r.stdout)
        self.assertEqual(data["schema"], "plainvoice.check.v1")
        self.assertEqual(data["draft_sha256"], hashlib.sha256(src.encode("utf-8")).hexdigest())
        self.assertGreater(data["units"], 5)
        ids = [f["id"] for f in data["findings"]]
        self.assertEqual(ids, ["c%03d" % (i + 1) for i in range(len(ids))])
        for f in data["findings"]:
            self.assertIn(f["excerpt"], src)
            self.assertEqual(f["instrument"], "check")
            self.assertIn(f["severity"], ("block", "warn", "candidate"))
        self.assertEqual(sum(data["counts"].values()), len(data["findings"]))

    def test_only_and_lines(self):
        r = self.pv("check", FIXTURES / "bad_draft.md", "--json", "--only", "R-", code=1)
        codes = {f["code"] for f in json.loads(r.stdout)["findings"]}
        self.assertTrue(codes and all(c.startswith("R-") for c in codes), codes)
        r = self.pv("check", FIXTURES / "bad_draft.md", "--json", "--only", "L-MACHINE")
        self.assertEqual({f["code"] for f in json.loads(r.stdout)["findings"]}, {"L-MACHINE"})
        r = self.pv("check", FIXTURES / "bad_draft.md", "--json", "--lines", "10-11")
        lines = {f["line"] for f in json.loads(r.stdout)["findings"]}
        self.assertTrue(lines and lines <= {10, 11}, lines)

    def test_explain(self):
        r = self.pv("check", "--explain", "R-RUN3")
        self.assertIn("R-RUN3 (rhythm)", r.stdout)
        r = self.pv("check", "--explain")
        self.assertIn("P-ANIM", r.stdout)
        self.pv("check", "--explain", "NOPE", code=2)

    def test_errors_exit_2(self):
        self.pv("check", self.dir / "missing.md", code=2)
        self.pv("check", code=2)
        self.pv("check", FIXTURES / "clean_draft.md", "--lines", "x-y", code=2)
        self.pv("check", FIXTURES / "clean_draft.md", "--voice", self.dir / "novoice", code=2)
        self.pv(code=2)
        self.pv("nonsense", code=2)

    def test_old_voice_is_ignored_with_a_note(self):
        (self.dir / "voice").mkdir()
        (self.dir / "voice" / "voice.json").write_text('{"schema": "something-else"}')
        r = self.pv("check", FIXTURES / "clean_draft.md")
        self.assertIn("not a plainvoice 2 voice", r.stdout)


class Segment(Base):
    def test_segment_json_has_text_sha(self):
        r = self.pv("segment", FIXTURES / "segment_mixed.md", "--json")
        units = json.loads(r.stdout)
        self.assertTrue(units)
        for u in units:
            self.assertEqual(u["text_sha"], hashlib.sha256(u["text"].encode("utf-8")).hexdigest())
            self.assertEqual(set(u) >= {"n", "kind", "line", "end_line", "para", "text"}, True)
        self.pv("segment", FIXTURES / "segment_mixed.md")


class EndToEnd(Base):
    """The whole voice workflow on a synthetic voice in a temp dir."""

    def test_workflow(self):
        self.pv("voice", "init", "--name", "Synthetic", "--summary", "Plain. Direct.", "--register", "blog=a dev blog")
        self.pv("voice", "init", "--name", "Again", code=2)
        self.assertEqual(self.pv("voice", "path").stdout.strip(), str(self.dir / "voice"))
        sample = self.dir / "sample.txt"
        sample.write_text("We ship on Fridays only when the rollback plan has been tried on staging first.\n")
        self.assertIn("added corpus/sample.txt", self.pv("corpus", "add", sample, "--provenance", "own-hand",
                                                         "--register", "blog").stdout)
        self.pv("corpus", "add", sample, "--provenance", "machine", "--register", "blog", code=2)
        self.pv("rule", "add", "--id", "r-no-very", "--title", "No very", "--statement", "Cut very.",
                "--kind", "ban", "--severity", "warn", "--scope", "sentence", "--pattern", "\\bvery\\b")
        self.pv("rule", "add", "--title", "No id", "--statement", "x", code=2)
        self.pv("rule", "update", "r-no-very", "--add-pattern", "\\breally\\b", "--add-bad", "It is very fast.",
                "--add-good", "It is fast.", "--severity", "block")
        listed = self.pv("rule", "list").stdout
        self.assertIn("r-no-very ban block sentence, 2 patterns", listed)
        draft = self.dir / "draft.md"
        draft.write_text("It is very fast. It scales. It ships.\n")
        r = self.pv("check", draft, code=1)
        self.assertIn("V-RULE block [r-no-very]", r.stdout)
        self.assertIn("voice %s" % (self.dir / "voice"), r.stdout)
        r = self.pv("teach", "add", "--text", "It scales.", "--draft", draft, "--label", "run",
                    "--comment", "drumbeat")
        first = r.stdout.splitlines()[0]
        self.assertEqual(first, "f0001")
        self.assertIn("caught it", r.stdout)
        r = self.pv("teach", "add", "--text", "The parser wants clean input.", "--rewrite",
                    "The parser fails on dirty input.", "--label", "anim")
        self.assertEqual(r.stdout.splitlines()[0], "p0001")
        self.pv("teach", "link", "f0001", "--rule", "r-no-very")
        self.pv("teach", "link", "f0001", "--rule", "r-nope", code=2)
        r = self.pv("voice", "import-source", FIXTURES / "voice_source_synth")
        self.assertIn("imported 3 corpus files, 2 pairs, 3 flags, 2 rules", r.stdout)
        self.assertIn("orphan", r.stdout)
        r = self.pv("voice", "metrics")
        self.assertIn("Low confidence", r.stdout)
        self.assertTrue((self.dir / "voice" / "metrics.json").exists())
        self.pv("voice", "validate")
        self.pv("dials", "set", "rhythm.short_words", "7")
        self.assertEqual(self.pv("dials", "get", "rhythm.short_words").stdout.strip(), "7")
        self.pv("dials", "set", "floor.long_dash", "warn", code=2)
        self.pv("dials", "set", "floor.spelling", "us")
        self.assertIn("floor.spelling = \"us\"  (voice)", self.pv("dials", "show").stdout)
        self.assertEqual(json.loads(self.pv("dials", "show", "--json").stdout)["rhythm"]["short_words"], 7)
        r = self.pv("metrics", draft, "--against-voice")
        self.assertIn("low-confidence", r.stdout)
        self.assertIn("Synthetic", self.pv("voice", "show").stdout)
        r = self.pv("eval")
        for n in range(1, 6):
            self.assertRegex(r.stdout, r"(?m)^%d\. " % n)
        self.assertIn("Low confidence", r.stdout)
        self.assertIn("not evidence that the detectors generalize", r.stdout)
        data = json.loads(self.pv("eval", "--json").stdout)
        self.assertEqual(data["sizes"]["pairs"], 3)
        doc, key = self.dir / "reader.md", self.dir / "key.json"
        self.pv("eval", "reader-doc", "--out", doc, "--key", key, "--seed", "7")
        k = json.loads(key.read_text())
        planted = [i for i in k["items"] if i["kind"] == "planted"]
        self.assertEqual(len(planted), data["sizes"]["heldout"])
        lines = doc.read_text().split("\n")
        self.assertTrue(all(lines[i["line"] - 1].strip() for i in k["items"]))
        art = self.dir / "voice_art.json"
        art.write_text(json.dumps({"findings": [{"line": planted[0]["line"]}]}))
        r = self.pv("eval", "score-reader", "--key", key, "--artifact", art)
        self.assertIn("recall on planted lines: 1 of %d" % len(planted), r.stdout)
        # Same seed, same document.
        doc2, key2 = self.dir / "reader2.md", self.dir / "key2.json"
        self.pv("eval", "reader-doc", "--out", doc2, "--key", key2, "--seed", "7")
        self.assertEqual(doc.read_text(), doc2.read_text())

    def test_invalid_store_exits_1(self):
        self.pv("voice", "init", "--name", "Synthetic")
        (self.dir / "voice" / "rules.json").write_text("[{}]")
        r = self.pv("voice", "validate", code=1)
        self.assertIn("invalid", r.stdout)

    def test_init_project(self):
        proj = self.dir / "proj"
        (proj / ".git").mkdir(parents=True)
        env = {"XDG_CONFIG_HOME": str(self.dir / "xdg"), "PLAINVOICE_HOME": None}
        r = run_pv("voice", "init", "--project", "--name", "Proj", env=env, cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((proj / ".plainvoice" / "voice" / "voice.json").exists())
        r = run_pv("voice", "path", env=env, cwd=proj)
        self.assertEqual(r.stdout.strip(), str(proj / ".plainvoice" / "voice"))

    def test_commands_without_voice_exit_2(self):
        for args in (("voice", "show"), ("eval",), ("rule", "list"), ("dials", "show")):
            with self.subTest(args=args):
                self.pv(*args, code=2)


if __name__ == "__main__":
    unittest.main()
