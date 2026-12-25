"""Shared test helpers."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PV = ROOT / "bin" / "pv"
sys.path.insert(0, str(ROOT / "lib"))

L = "We moved the parser into its own module last spring because the old layout kept breaking the release build."
L2 = "The new layout puts every format behind one small interface, which made the tests far easier to read and run."
FILL = " ".join([L, L2] * 8)


def expand(text):
    return text.replace("{L2}", L2).replace("{L}", L).replace("{FILL}", FILL)


def load_cases():
    with open(FIXTURES / "detector_cases.json", encoding="utf-8") as fh:
        return json.load(fh)["cases"]


def run_pv(*args, env=None, cwd=None, input=None):
    e = dict(os.environ)
    e.pop("CLAUDE_PROJECT_DIR", None)
    e.update(env or {})
    return subprocess.run([sys.executable, str(PV)] + [str(a) for a in args], capture_output=True, text=True,
                          env=e, cwd=cwd, input=input, timeout=120)
