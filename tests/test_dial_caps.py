"""The connective dials have upper bounds the fact map gate relies on."""

import json
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts lib/ on sys.path and sets the hermetic environment)
from plainvoice.voice import DIAL_CAPS, PvError, Store, validate_dials
from plainvoice.check import deep_merge, default_dials


class DialCaps(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=str(helpers.SANDBOX)))
        self.store = Store(self.dir / "voice")
        self.store.init("Caps", summary="Plain.", registers={"workshop": "notes"})

    def errors(self, **facts):
        return validate_dials(deep_merge(default_dials(), {"facts": facts}))[0]

    def test_caps(self):
        self.assertEqual(DIAL_CAPS, {("facts", "connective_max_share"): 0.25, ("facts", "connective_max_run"): 2,
                                     ("piece", "max_quoted_share"): 0.5})

    def test_at_the_cap_is_valid(self):
        self.assertEqual(self.errors(connective_max_share=0.25, connective_max_run=2), [])
        self.store.dial_set("facts.connective_max_share", 0.25)
        self.store.dial_set("facts.connective_max_run", 2)
        self.assertEqual(self.store.dials()["facts"]["connective_max_share"], 0.25)

    def test_share_above_the_cap(self):
        self.assertIn("dial facts.connective_max_share must be at most 0.25; above that connective units could "
                      "carry the piece", self.errors(connective_max_share=0.26))
        with self.assertRaises(PvError):
            self.store.dial_set("facts.connective_max_share", 1.0)
        self.assertNotEqual(self.store.dials()["facts"]["connective_max_share"], 1.0)

    def test_run_above_the_cap(self):
        self.assertIn("dial facts.connective_max_run must be at most 2; above that connective units could carry "
                      "the piece", self.errors(connective_max_run=3))
        with self.assertRaises(PvError):
            self.store.dial_set("facts.connective_max_run", 100)

    def test_hand_written_dials_fail_validation(self):
        self.store.dials_file.write_text(json.dumps({"schema": "plainvoice.dials.v1",
                                                     "facts": {"connective_max_run": 5}}), encoding="utf-8")
        errors, _ = self.store.validate()
        self.assertTrue(any("connective_max_run must be at most 2" in e for e in errors), errors)
        r = helpers.run_pv("voice", "validate", "--voice", self.store.path)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
