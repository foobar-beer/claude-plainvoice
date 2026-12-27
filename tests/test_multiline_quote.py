"""A fact that quotes nine lines of a pipeline step from a doc file, with the code asset that shows it: the
brief validates, the author approves it and the gate passes. The real trial brief broke on exactly this."""

import json
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import pack as PK
from plainvoice import piece as PC

STEP = """    - name: Sharpen
      run: |
        soak stone 10m
        set angle 15
        stroke until burr
        flip
        stroke until burr
        hone 6000
      timeout-minutes: 30"""

DOC = "# Sharpening pipeline\n\nThe step the kitchen runner uses:\n\n" + STEP + "\n\nNothing else runs.\n"

CODE_BLOCK = "\n<!-- A3 -->\n```yaml\n" + STEP + "\n```\n"


class NineLineQuote(unittest.TestCase):
    def setUp(self):
        k = self.k = K.Kit(approve=False)
        (k.root / "docs" / "pipeline.md").write_text(DOC, encoding="utf-8")
        k.draft.write_text(k.draft.read_text(encoding="utf-8") + CODE_BLOCK, encoding="utf-8")
        b = k.piece.brief()
        b["facts"].append({"id": "F5", "claim": "The kitchen runner's Sharpen step soaks, sets the angle, raises a "
                                               "burr on both sides and hones at 6000.",
                           "source": {"type": "doc", "ref": "docs/pipeline.md", "quote": STEP + "\r\n"},
                           "verified": True, "how": "Read the step in the doc.", "weight": "may"})
        b["assets"].append({"id": "A3", "kind": "code", "purpose": "The reader sees the whole step",
                            "shows": "The Sharpen step:\n\tsoak, angle, burr, flip, burr, hone",
                            "near": "S1", "capture": "Copied from docs/pipeline.md", "path": "", "status": "ready",
                            "content": STEP, "source": {"ref": "docs/pipeline.md", "quote": STEP}})
        b["outline"][0]["assets"].append("A3")
        k.write_brief(b)
        self.brief = b

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)

    def test_validates_approves_and_gates(self):
        k = self.k
        errs, _ = PC.validate_brief(self.brief, k.root, k.store)
        self.assertEqual(errs, [])
        r = self.pv("brief", "validate", "--piece", "whetstone")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.pv("brief", "approve", "--piece", "whetstone", "--quote", "Yes, quote the whole step.")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        PC.ingest("check", k.check_json(), str(k.draft))
        for inst in ("voice", "facts", "coldread"):
            PC.ingest(inst, k.artifact(inst), str(k.draft))
        req = k.artifact("requirements")
        req["assets"].append({"id": "A3", "referenced_at": k.line_of("<!-- A3 -->"), "file_exists": True})
        PC.ingest("requirements", req, str(k.draft))
        r = self.pv("gate", "--draft", k.draft)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("PASS  every asset referenced in the draft (3 assets)", r.stdout)

    def test_the_quote_keeps_its_lines_in_show_and_packs(self):
        k = self.k
        out = self.pv("brief", "show", "--piece", "whetstone").stdout
        fenced = "\n".join("    " + ln for ln in STEP.split("\n"))
        self.assertIn("  - quote:\n\n    ```text\n" + fenced + "\n    ```\n", out)
        pack = PK.writer_pack(k.piece, k.store)
        self.assertIn("    ```text\n" + fenced + "\n    ```\n", pack)
        self.assertIn("  - shows:\n\n    ```text\n    The Sharpen step:\n    \tsoak, angle, burr, flip, burr, hone\n"
                      "    ```", pack)
        self.assertNotIn("\r", pack)

    def test_one_line_fields_still_refuse_a_newline(self):
        b = json.loads(json.dumps(self.brief))
        b["assets"][2]["purpose"] = "The reader sees\nthe whole step"
        errs, _ = PC.validate_brief(b, self.k.root, self.k.store)
        self.assertTrue([e for e in errs if e.startswith("assets[2].purpose holds a control or invisible character "
                                                         "(U+000A)")], errs)
        b = json.loads(json.dumps(self.brief))
        b["facts"][4]["source"]["quote"] = STEP + "\x1b"
        errs, _ = PC.validate_brief(b, self.k.root, self.k.store)
        self.assertTrue([e for e in errs if e.startswith("facts[4].source.quote holds a control or invisible "
                                                         "character (U+001B)")], errs)


class Block(unittest.TestCase):
    def test_line_ends_and_hidden_characters(self):
        from plainvoice.safetext import printable_block
        self.assertEqual(printable_block("a\r\nb\rc\nd"), "a\nb\nc\nd")
        self.assertEqual(printable_block("  key:\tvalue  \n\x1b[2Jx\u202e\n\n"), "  key:\tvalue\n [2Jx")
        self.assertEqual(printable_block(None), "")


if __name__ == "__main__":
    unittest.main()
