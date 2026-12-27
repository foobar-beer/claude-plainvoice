"""How test_review6.EveryCommand runs each command the piece workspace adds (piece, brief, audit, findings, gate,
waive, pack, external, work). Each runs in a project of its own: a copy of one template with a piece whose brief
the author approved, its draft and the check artifact of that draft. The template is built once, with pv itself
and an environment of its own, so nothing here reads or writes the process environment the sweep's threads
share."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import piecekit as K
import helpers
from helpers import HERMETIC_ENV, PV

SLUG = "whetstone"
DRAFT = "drafts/whetstone.md"
QUOTE = "Yes, that is the piece I want."
_TEMPLATE = {}
_LOCK = threading.Lock()


def _pv(env, cwd, *args):
    r = subprocess.run(helpers.as_author([str(a) for a in args], env, cwd), capture_output=True, text=True,
                       env=env, cwd=str(cwd), timeout=120)
    return r


def _build(voice):
    """The template project, made once from a copy of the sweep's voice."""
    t = Path(tempfile.mkdtemp(prefix="pv-recipe-template-"))
    proj = t / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / "drafts").mkdir()
    (proj / "docs").mkdir()
    (proj / "img").mkdir()
    (proj / DRAFT).write_text(K.DRAFT, encoding="utf-8")
    (proj / "drafts" / "other.md").write_text("# Another piece\n\nA line of it.\n", encoding="utf-8")
    (proj / "docs" / "whetstone-notes.md").write_text(K.DOC, encoding="utf-8")
    (proj / "img" / "angle.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    shutil.copytree(voice, t / "voice")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PV_TEST_") and k not in ("PYTHONPATH",
                                                                                              "XAI_API_KEY")}
    env.update(HERMETIC_ENV)
    env.update({"PLAINVOICE_HOME": str(t / "voice"), "PLAINVOICE_CACHE": str(t / "cache"),
                "CLAUDE_PROJECT_DIR": str(proj)})
    steps = [("piece", "new", SLUG, "--draft", DRAFT)]
    for step in steps:
        r = _pv(env, proj, *step)
        if r.returncode:
            raise RuntimeError("recipe template: pv %s failed: %s" % (" ".join(step), r.stderr.strip()))
    brief = K.brief()
    path = Path(_pv(env, proj, "brief", "path", "--piece", SLUG).stdout.strip())
    path.write_text(json.dumps(brief, indent=2), encoding="utf-8")
    r = _pv(env, proj, "brief", "approve", "--piece", SLUG, "--quote", QUOTE)
    if r.returncode:
        raise RuntimeError("recipe template: pv brief approve failed: %s" % r.stderr.strip())
    r = _pv(env, proj, "check", DRAFT, "--json")
    (t / "check.json").write_text(r.stdout, encoding="utf-8")
    return t


def project(work):
    """The path of a fresh copy of the template project, made in the work directory of one run."""
    with _LOCK:
        if "dir" not in _TEMPLATE:
            _TEMPLATE["dir"] = _build(work / "voice")
    proj = work / "proj"
    shutil.copytree(_TEMPLATE["dir"] / "proj", proj, symlinks=True)
    shutil.copy(_TEMPLATE["dir"] / "check.json", work / "check.json")
    return proj


def recipe(*args):
    def make(work, places):
        return {"args": list(args), "project": project(work)}
    return make


# A stand-in for the external reader: it reads its prompt and answers with an object that is no artifact, so the
# run ends inconclusive at once. pv external run never starts the real grok in a test.
FAKE_READER = "import sys\nsys.stdin.read()\nprint('{}')\n"


def external_recipe(*args):
    def make(work, places):
        from plainvoice.voice import Store
        proj = project(work)
        fake = work / "fake-reader.py"
        fake.write_text(FAKE_READER, encoding="utf-8")
        Store(work / "voice").dial_set("external.command", [sys.executable, str(fake)])
        return {"args": list(args), "project": proj}
    return make


RECIPES = {
    ("piece", "new"): recipe("other", "--draft", "drafts/other.md"),
    ("piece", "list"): recipe(),
    ("piece", "find"): recipe(DRAFT),
    ("piece", "path"): recipe(SLUG),
    ("piece", "length"): recipe("--piece", SLUG),
    ("brief", "path"): recipe("--piece", SLUG),
    ("brief", "show"): recipe("--piece", SLUG),
    ("brief", "render"): recipe("--piece", SLUG),
    ("brief", "validate"): recipe("--piece", SLUG),
    ("brief", "approve"): recipe("--piece", SLUG, "--quote", QUOTE),
    ("audit", "ingest"): recipe("check", "{dir}/check.json", "--draft", DRAFT),
    ("audit", "status"): recipe("--draft", DRAFT),
    ("findings",): recipe("--draft", DRAFT),
    ("gate",): recipe("--draft", DRAFT),
    ("waive",): recipe("voice:v001", "--quote", "The sentence before says what the minutes are for.", "--draft",
                       DRAFT),
    ("pack", "writer"): recipe("--piece", SLUG),
    ("pack", "reader"): recipe("--piece", SLUG, "--draft", DRAFT, "--for", "facts"),
    # pv external run starts external.command whether or not the reader is enabled, so the recipe points it at
    # a fake in the run's own voice.
    ("external", "run"): external_recipe("--piece", SLUG, "--draft", DRAFT),
    ("work", "new"): recipe("--piece", SLUG),
    ("work", "list"): recipe(),
    ("work", "prune"): recipe("--older-than", "1"),
}


class Recipes(unittest.TestCase):
    """Each recipe runs as the sweep runs it, without a plant: in its own project, never in the checkout."""

    @classmethod
    def setUpClass(cls):
        from plainvoice.voice import Store
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        Store(cls.dir / "voice").init("Synthetic", summary="Plain.")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_recipe_runs_in_its_own_project(self):
        import test_review6 as R6
        from plainvoice import cli
        mine = {p for p in R6.subcommands(cli.build_parser()) if p[0] in ("piece", "brief", "audit", "findings",
                                                                          "gate", "waive", "pack", "external",
                                                                          "work")}
        self.assertEqual(sorted(mine), sorted(RECIPES))
        checkout = Path(__file__).resolve().parent.parent
        for path, make in sorted(RECIPES.items()):
            with self.subTest(command=" ".join(path)):
                work = Path(tempfile.mkdtemp(dir=self.dir))
                shutil.copytree(self.dir / "voice", work / "voice")
                got = make(work, {"dir": str(work)})
                proj = got["project"]
                self.assertTrue(str(proj).startswith(str(work)))
                env = {k: v for k, v in os.environ.items() if k not in ("XAI_API_KEY",)}
                env.update(HERMETIC_ENV)
                env.update({"PLAINVOICE_HOME": str(work / "voice"), "CLAUDE_PROJECT_DIR": str(proj)})
                r = _pv(env, proj, *path, *[a.format(dir=str(work)) for a in got["args"]])
                self.assertIn(r.returncode, (0, 1, 2), r.stderr)
                self.assertNotIn("internal error", r.stderr)
                if path == ("external", "run"):
                    self.assertIn("inconclusive", r.stdout + r.stderr)
        self.assertFalse((checkout / ".plainvoice").exists())


if __name__ == "__main__":
    unittest.main()
