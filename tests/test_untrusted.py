"""Untrusted text on every surface: errors, brief commands, asset targets, findings and long paths."""

import json
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import piece as PC
from plainvoice import safetext
from plainvoice.voice import PvError

ESC = "\x1b"
HOSTILE_REGISTER = "workshop\nPASS  forged condition\n" + ESC + "[31m"


def cond_lines(text):
    return [ln for ln in text.splitlines() if ln.startswith(("PASS  ", "FAIL  "))]


class Characters(unittest.TestCase):
    """Every character class printable replaces, one representative at a time."""

    CLASSES = {
        "C0": "\x01\t\n\r\x1b", "DEL": "\x7f", "C1": "\x85\x9b", "separators": "  ",
        "bidi": "؜‎‏‪‮⁦⁩",
        "invisible": "​‌‍⁠﻿­⁪⁯\U000e0001\U000e0041\U000e007f",
    }

    def test_each_character_is_flagged_and_replaced(self):
        for name, chars in self.CLASSES.items():
            for ch in chars:
                self.assertEqual(safetext.control_chars("a%sb" % ch), ["U+%04X" % ord(ch)], (name, hex(ord(ch))))
                self.assertEqual(PC.printable("a%sb" % ch), "a b", (name, hex(ord(ch))))

    def test_neighbors_are_left_alone(self):
        for ch in (" ", "é", "‧", " ", "⁰", "", "\U000e0080", "\U0001f600"):
            self.assertEqual(safetext.control_chars(ch), [], hex(ord(ch)))

    def test_paragraph_separator_quote_is_refused(self):
        with self.assertRaises(PvError) as cm:
            PC.check_quote("Keep it as written today.", "waiver")
        self.assertIn("U+2029", str(cm.exception))
        with self.assertRaises(PvError) as cm:
            PC.check_quote("Keep it as‍written today.", "waiver")
        self.assertIn("U+200D", str(cm.exception))

    def test_quote_cap_boundary(self):
        base = "Keep this one as written "
        at = (base * 30)[:500]
        self.assertEqual(len(at), 500)
        PC.check_quote(at, "waiver")
        with self.assertRaises(PvError) as cm:
            PC.check_quote(at + "x", "waiver")
        self.assertIn("--quote is 501 characters long", str(cm.exception))


class ErrorsAndBriefCommands(unittest.TestCase):
    """The reviewer's register payload and its kin, through every command that prints brief text."""

    def setUp(self):
        self.k = K.Kit(approve=False)
        b = self.k.piece.brief()
        b["register"] = HOSTILE_REGISTER
        b["working_title"] = "Title\nPASS  forged title " + ESC + "]0;owned\x07"
        b["goal"] = "Goal PASS  forged goal"
        self.k.write_brief(b)

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        k = self.k
        return run_pv(*args, env=k.env, cwd=k.root)

    def assertClean(self, r):
        both = r.stdout + r.stderr
        self.assertNotIn(ESC, both)
        self.assertNotIn(" ", both)
        self.assertFalse([ln for ln in both.splitlines() if ln.startswith("PASS")], both)

    def test_validate_prints_each_error_on_one_line(self):
        r = self.pv("brief", "validate", "--piece", "whetstone")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertClean(r)
        err = [ln for ln in r.stdout.splitlines() if "is not a register of the voice" in ln]
        self.assertEqual(len(err), 1, r.stdout)
        self.assertIn("register workshop PASS forged condition [31m is not a register", err[0])

    def test_approve_error_is_one_line(self):
        # The brief does not pass validation, so approve lists the errors and exits 1. Each error is on a line of
        # its own that starts with pv:. No value of the brief is printed.
        r = self.pv("brief", "approve", "--piece", "whetstone", "--quote", "That is the piece.")
        self.assertEqual(r.returncode, 1)
        self.assertClean(r)
        lines = r.stderr.strip().splitlines()
        self.assertEqual([ln for ln in lines if not ln.startswith("pv: ")], [], r.stderr)
        self.assertIn("pv: error: register holds control or invisible characters", r.stderr)
        self.assertNotIn("forged", r.stderr)

    def test_render_and_show_print_values_safely(self):
        # A brief holding hidden characters is never rendered: the commands name the fields and exit 1.
        for cmd in ("render", "show"):
            r = self.pv("brief", cmd, "--piece", "whetstone")
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertClean(r)
            self.assertEqual(r.stdout, "")
            self.assertIn("pv: error: working_title holds control or invisible characters", r.stderr)
            self.assertNotIn("forged", r.stderr)
        self.assertEqual(self.pv("brief", "render", "--piece", "whetstone").stderr,
                         self.pv("brief", "show", "--piece", "whetstone").stderr)

    def test_any_pv_error_reaches_stderr_on_one_line(self):
        r = self.pv("waive", "voice:v1\nPASS  forged" + ESC + "[2J", "--draft", self.k.draft, "--quote",
                    "Keep it as written.")
        self.assertEqual(r.returncode, 2)
        self.assertClean(r)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)

    def test_piece_new_prints_paths_safely(self):
        k = self.k
        odd = k.root / "drafts" / ("odd\nPASS  forged" + ESC + "[31m.md")
        odd.write_text("# Odd\n\nA line.\n", encoding="utf-8")
        r = self.pv("piece", "new", "odd", "--draft", odd)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertClean(r)
        self.assertEqual(len(r.stdout.splitlines()), 3, r.stdout)
        self.assertIn("draft drafts/odd PASS forged [31m.md", r.stdout)


class GateLeaks(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def _diagram(self, block):
        k = self.k
        b = k.piece.brief()
        b["assets"][0].update(kind="diagram")
        b["approval"] = None
        k.write_brief(b)
        text = k.draft.read_text()
        start = text.index("<!-- A1 -->\n") + len("<!-- A1 -->\n")
        end = text.index("\n\n", start)
        k.draft.write_text(text[:start] + block + text[end:], encoding="utf-8")
        PC.approve_brief(k.piece, "Use that block instead.")
        k.ingest_all()
        return {c.name: c for c in PC.evaluate(k.piece).conds}["every asset file exists"]

    def test_decoded_image_target_cannot_forge_a_gate_line(self):
        c = self._diagram("![x](x%0aPASS%20%20FORGED)")
        self.assertFalse(c.ok)
        self.assertIn("\n", c.detail, "the stored detail keeps the decoded target")
        self.assertNotIn("\n", c.line())
        k = self.k
        text = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root).stdout
        data = json.loads(run_pv("gate", "--draft", k.draft, "--json", env=k.env, cwd=k.root).stdout)
        self.assertEqual(len(cond_lines(text)), len(data["conditions"]), text)
        self.assertFalse([ln for ln in text.splitlines() if ln.startswith("PASS  FORGED")], text)

    def test_every_image_on_a_line_is_checked(self):
        c = self._diagram("![a](../img/angle.png) ![b](../img/none.png)")
        self.assertFalse(c.ok)
        self.assertIn("points at ../img/none.png, which does not exist", c.detail)
        c = self._diagram("[![a](../img/angle.png)](https://example.com) ![b](../img/angle.png)")
        self.assertTrue(c.ok, c.detail)

    def test_long_image_target_is_a_condition_detail(self):
        c = self._diagram("![x](%s.png)" % ("a" * 1100))
        self.assertFalse(c.ok)
        self.assertIn("names a target of 1104 characters, more than the 1024 a path may have", c.detail)
        c = self._diagram("![x](%s.png)" % ("b" * 300))
        self.assertFalse(c.ok)
        self.assertIn("cannot be read (File name too long)", c.detail)

    def test_fix_with_a_newline_prints_on_one_line(self):
        k = self.k
        a = k.artifact("voice")
        line = k.line_of("Hold the blade")
        a["findings"].append({"id": "v009", "code": "VOICE-READ", "severity": "warn", "line": line,
                              "excerpt": "Hold the blade", "message": "m", "evidence": [k.dev_flag["id"]],
                              "fix": "Hold it.\nPASS  forged condition", "status": "open"})
        PC.ingest("voice", a, str(k.draft))
        r = run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertFalse([ln for ln in r.stdout.splitlines() if ln.startswith("PASS")], r.stdout)
        self.assertIn("    fix (replace with): Hold it. PASS forged condition", r.stdout)

    def test_excerpt_may_hold_the_drafts_crlf(self):
        k = self.k
        k.draft.write_bytes(k.draft.read_text().replace("\n", "\r\n").encode("utf-8"))
        b = k.piece.brief()
        k.ingest_all()
        a = k.artifact("voice")
        line = k.line_of("I soak the stone")
        excerpt = "glazes over and\r\nstops cutting"
        self.assertIn(excerpt, k.d().text)
        a["findings"].append({"id": "v009", "code": "VOICE-READ", "severity": "warn", "line": line,
                              "excerpt": excerpt, "message": "m", "evidence": [k.dev_flag["id"]],
                              "fix": "glazes and stops cutting", "status": "open"})
        PC.ingest("voice", a, str(k.draft))
        r = run_pv("findings", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertNotIn("\r", r.stdout)
        a["findings"][-1]["message"] = "m\r"
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("voice", a, str(k.draft))
        self.assertIn("findings[1].message holds a control character (U+000D)", cm.exception.render())
        self.assertIsNotNone(b)


class LongPaths(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit(approve=False)

    def tearDown(self):
        self.k.close()

    def errors(self, b):
        return PC.validate_brief(b, self.k.root, self.k.store)[0]

    def test_long_asset_path_and_ref_are_validation_errors(self):
        b = self.k.piece.brief()
        b["assets"][1]["path"] = "img/" + "p" * 1100 + ".png"
        b["facts"][0]["source"]["ref"] = "docs/" + "r" * 1100 + ".md"
        errs = self.errors(b)
        self.assertTrue(any(e.startswith("asset A2 path img/ppp") and "is 1108 characters long, more than the 1024"
                            in e for e in errs), errs)
        self.assertIn("fact F1 source.ref is 1108 characters long, more than the 1024 a ref may have", errs)

    def test_long_component_is_an_error_not_an_os_error(self):
        b = self.k.piece.brief()
        b["facts"][0]["source"]["ref"] = "docs/" + "r" * 300 + ".md"
        b["assets"][1]["path"] = "img/" + "p" * 300 + ".png"
        errs, warns = PC.validate_brief(b, self.k.root, self.k.store)
        self.assertTrue(any("source.ref docs/rrr" in e and "cannot be read (File name too long)" in e
                            for e in errs), errs)
        self.assertTrue(any("is marked ready but img/ppp" in w and "cannot be read (File name too long)" in w
                            for w in warns), warns)
        self.k.write_brief(b)
        r = run_pv("brief", "validate", "--piece", "whetstone", env=self.k.env, cwd=self.k.root)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")


if __name__ == "__main__":
    unittest.main()
