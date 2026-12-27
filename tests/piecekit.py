"""A synthetic project for the piece, pack and external tests.

Everything here is invented: a home cook sharpening kitchen knives. The kit
builds a voice store, a draft, a brief and one valid artifact per reader,
computed from the draft itself, so each test can break exactly one thing.
"""

import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

import random

import helpers  # puts lib/ on sys.path and sets the hermetic environment
from plainvoice import piece as PC
from plainvoice.voice import Store

CORPUS_A = """I keep two stones by the sink, a coarse one for the knives my brother borrows and a fine one for
the paring knife nobody else touches.

When the edge folds over on a tomato skin I know the burr was never taken off, so I go back to the fine
stone and do ten light strokes a side.
"""

CORPUS_B = """The cheapest fix I know for a dull bread knife is a ceramic rod (the serrations want a round
file, not a flat stone) and it costs less than a takeaway.

My mother sharpened on the back step with a stone she soaked in a bucket, which is still how I picture
the job whenever I start.
"""

HELD_OWN = "Soak it for ten minutes and the stone keeps cutting instead of skating over the steel."
HELD_MACHINE = "Proper soaking is a crucial step that unlocks the full potential of your whetstone."
DEV_MACHINE = "Sharpening is a journey that rewards patience and practice in equal measure."
DEV_OWN = "Sharpening gets easier after the third or fourth knife."
HELD_FLAG = "Let's dive into the fascinating world of whetstone grits and what they mean for you."
DEV_FLAG = "Here's the thing about angles that nobody tells you at the store."

DRAFT = """# Sharpening a kitchen knife on a whetstone

A 1000 grit whetstone takes a dull kitchen knife back to a clean edge in about ten minutes, which is why
it suits a home cook who sharpens once a month.

<!-- A1 -->
| Grit | Use |
| --- | --- |
| 1000 | Restore a dull edge |
| 6000 | Polish the edge after the burr is gone |

I soak the stone in water for ten minutes before the first stroke, because a dry stone glazes over and
stops cutting the steel. Ten minutes is plenty.

<!-- A2 -->
![The blade held at fifteen degrees on the stone](../img/angle.png)

Hold the blade at about fifteen degrees and push it across the stone until a small burr forms along the
whole edge, then turn the knife over and repeat the strokes on the other side.
"""

DOC = """# Whetstone notes

A 1000 grit stone restores a dull edge in about ten minutes.
A 6000 grit stone polishes the edge once the burr is removed.
Hold the blade at about fifteen degrees until a burr forms along the edge, then switch sides.
"""


def brief():
    return {
        "schema": "plainvoice.brief.v1",
        "working_title": "Sharpening a kitchen knife on a whetstone",
        "publication": "A home cooking newsletter",
        "register": "workshop",
        "person": "first",
        "length": {"min": 80, "max": 600},
        "audience": {
            "who": "Home cooks who own one good knife",
            "knows": "How to chop and that a dull knife slips",
            "does_not_know": ["What a burr is"],
            "uses_today": "A pull-through sharpener from the supermarket",
            "wants": "A sharp knife without paying a shop",
            "acts_when": "They see it takes ten minutes and one stone",
            "insulted_by": ["Being told a sharp knife is safer as if they never heard it"],
            "not_for": ["Professional chefs"],
        },
        "goal": "Get the reader to sharpen their own knife on a stone",
        "call_to_action": "Buy a 1000 grit stone and sharpen one knife this weekend",
        "angle": "Ten minutes and one stone beat the pull-through sharpener",
        "requirements": [
            {"id": "Q1", "text": "Name the grit that restores a dull edge", "kind": "content", "origin": "author"},
            {"id": "Q2", "text": "Show the angle in a picture", "kind": "asset", "origin": "author"},
        ],
        "facts": [
            {"id": "F1", "claim": "A 1000 grit stone restores a dull edge in about ten minutes.",
             "source": {"type": "doc", "ref": "docs/whetstone-notes.md",
                        "quote": "A 1000 grit stone restores a dull edge in about ten minutes."},
             "verified": True, "how": "Read the line in the notes."},
            {"id": "F2", "claim": "The author soaks the stone for ten minutes because a dry stone glazes.",
             "source": {"type": "author", "ref": "conversation",
                        "quote": "I soak it ten minutes first or it glazes and stops cutting."},
             "verified": True, "how": "The author's own words."},
            {"id": "F3", "claim": "Hold the blade at about fifteen degrees until a burr forms, then switch sides.",
             "source": {"type": "doc", "ref": "docs/whetstone-notes.md",
                        "quote": "Hold the blade at about fifteen degrees until a burr forms along the edge, "
                                 "then switch sides."},
             "verified": True, "how": "Read the line in the notes."},
            {"id": "F4", "claim": "A 6000 grit stone polishes the edge once the burr is removed.",
             "source": {"type": "doc", "ref": "docs/whetstone-notes.md",
                        "quote": "A 6000 grit stone polishes the edge once the burr is removed."},
             "verified": True, "how": "Read the line in the notes."},
        ],
        "assets": [
            {"id": "A1", "kind": "table", "purpose": "The reader picks a grit", "shows": "Grit against use",
             "near": "S1", "capture": "Values from the notes", "path": "", "status": "ready"},
            {"id": "A2", "kind": "screenshot", "purpose": "The reader sees the angle",
             "shows": "The blade at fifteen degrees", "near": "S1", "capture": "Photo over the stone",
             "path": "img/angle.png", "status": "ready"},
        ],
        "outline": [
            {"id": "S1", "heading": "Sharpening a kitchen knife on a whetstone", "purpose": "The whole job",
             "facts": ["F1", "F2", "F3", "F4"], "assets": ["A1", "A2"]},
        ],
        "avoid": ["Brand names of stones"],
        "approval": None,
    }


# The default run reads a fixed sample of each big sweep; PV_TEST_FULL=1 reads all of it. The seed never changes,
# so two default runs read the same cases and a failure found once is found again.
FULL = os.environ.get("PV_TEST_FULL") == "1"
SAMPLE_SEED = 20261226
# name -> (cases read, cases in the sweep), written to PV_SAMPLE_COUNTS when that names a file.
SAMPLED = {}


def sample(name, items, n, strata=None):
    """items itself under PV_TEST_FULL=1, else n of them chosen by SAMPLE_SEED, in their first order. With strata,
    a function of an item, every stratum keeps at least one item, so no value or field drops out of the sample."""
    items = list(items)
    if FULL or len(items) <= n:
        chosen = items
    else:
        rng = random.Random("%s:%s" % (SAMPLE_SEED, name))
        idx = set()
        if strata is not None:
            groups = {}
            for i, it in enumerate(items):
                groups.setdefault(strata(it), []).append(i)
            for key in sorted(groups, key=repr):
                idx.add(rng.choice(groups[key]))
        rest = [i for i in range(len(items)) if i not in idx]
        idx.update(rng.sample(rest, max(0, n - len(idx))))
        chosen = [items[i] for i in sorted(idx)]
    SAMPLED[name] = (len(chosen), len(items))
    if os.environ.get("PV_SAMPLE_COUNTS"):
        with open(os.environ["PV_SAMPLE_COUNTS"], "w", encoding="utf-8") as fh:
            json.dump({k: {"read": a, "of": b} for k, (a, b) in sorted(SAMPLED.items())}, fh, indent=2)
    return chosen


# Spawn bin/pv for every command run, as a user's shell does. The full run spawns; the default run calls
# cli.main in this process, which reads the same code without the cost of a new interpreter for each command.
SPAWN = FULL or os.environ.get("PV_TEST_SPAWN") == "1"


def _decision(args):
    """True for a pv waive or pv brief approve call pv's own parser reads as one (see plainvoice.consent)."""
    from plainvoice import consent
    try:
        return consent.parse_decision([str(a) for a in args]) is not None
    except ValueError:
        return False


def run_pv(*args, env=None, cwd=None, input=None):
    """helpers.run_pv, in this process unless SPAWN: the same hermetic environment with the overrides in env (None
    removes a key), the same working directory and stdin. It returns the exit code and both output streams."""
    if SPAWN or _decision(args):
        # pv takes a decision only inside the command the guard's ticket names, which an in-process call is not.
        return helpers.run_pv(*args, env=env, cwd=cwd, input=input)
    import contextlib
    import io
    import subprocess
    import sys
    from plainvoice import cli
    argv = [str(a) for a in args]
    saved_env, saved_cwd, saved_in = dict(os.environ), os.getcwd(), sys.stdin
    os.environ.pop("CLAUDE_PROJECT_DIR", None)
    os.environ.update(helpers.HERMETIC_ENV)
    for k, v in (env or {}).items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    out, err = io.StringIO(), io.StringIO()
    try:
        if cwd is not None:
            os.chdir(cwd)
        sys.stdin = io.StringIO(input or "")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(argv)
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
                if isinstance(e.code, str):
                    err.write(e.code + "\n")
    finally:
        sys.stdin = saved_in
        os.chdir(saved_cwd)
        os.environ.clear()
        os.environ.update(saved_env)
    return subprocess.CompletedProcess([sys.executable, str(helpers.PV)] + argv, code, out.getvalue(),
                                       err.getvalue())


# The default kit is built once per process and copied for each test after that, which reads the same bytes in
# a fraction of the time. A copy goes to one fixed place per process, so every path recorded inside the kit stays
# what it was when the template was built. The full run builds every kit from nothing.
TEMPLATE = not FULL and os.environ.get("PV_TEST_NO_TEMPLATE") != "1"
_TEMPLATES = {}    # pid -> {"fresh", "digest", "ingested", "attrs"}
_SLOT_BUSY = set()  # pids whose fixed place holds an open kit
ATTRS = ("held_pair", "dev_pair", "held_flag", "dev_flag")


def tree_digest(root):
    """A digest of every path, symlink target and file under root, to tell a kit nobody has touched."""
    import hashlib
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in sorted(os.walk(root)):
        dirnames.sort()
        h.update(b"dir:" + os.path.relpath(dirpath, root).encode("utf-8", "surrogatepass") + b"\0")
        for name in sorted(filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]):
            full = os.path.join(dirpath, name)
            h.update(os.path.relpath(full, root).encode("utf-8", "surrogatepass") + b"\0")
            if os.path.islink(full):
                h.update(b"link:" + os.readlink(full).encode("utf-8", "surrogatepass"))
            elif os.path.isfile(full):
                with open(full, "rb") as fh:
                    h.update(fh.read())
            h.update(b"\0")
    return h.hexdigest()


# The default run reads pv check of the same draft, brief and voice once per process. A changed voice store, a
# changed draft or a test that replaces the detectors or the check reads afresh. The full run never keeps one.
_REAL_PIECE_CHECK = PC.piece_check
_CHECK_MEMO = {}


def _memo_piece_check(draft, store, brief, **kw):
    from plainvoice import check as C
    if C.check_with_voice is not _REAL_CHECK_WITH_VOICE or C.run_detectors is not _REAL_RUN_DETECTORS:
        return _REAL_PIECE_CHECK(draft, store, brief, **kw)
    sp = getattr(store, "path", None)
    key = (draft.text, repr(PC.prose_quote_ranges(draft, brief)), str(draft.path), draft.sha,
           tree_digest(sp) if sp is not None and os.path.isdir(sp) else None, repr(sorted(kw.items())))
    hit = _CHECK_MEMO.get(key)
    if hit is None:
        hit = _REAL_PIECE_CHECK(draft, store, brief, **kw)
        if getattr(hit, "timed_out", False):
            return hit
        _CHECK_MEMO[key] = hit
    return copy.deepcopy(hit)


def _quiet_argparse():
    """argparse looks up a translation for every help string of every parser it builds. pv has no catalog, so in
    the default run the lookup is the identity, without a search of the locale directories."""
    import argparse
    argparse._ = lambda message: message
    argparse.ngettext = lambda singular, plural, n: singular if n == 1 else plural


if TEMPLATE:
    from plainvoice import check as _C
    _REAL_CHECK_WITH_VOICE, _REAL_RUN_DETECTORS = _C.check_with_voice, _C.run_detectors
    PC.piece_check = _memo_piece_check
    _quiet_argparse()


def unwrap(text):
    """The lines of pv findings output with each wrapped line joined back: a line indented six or more spaces
    deeper than the line before it continues that line."""
    out, depth = [], []
    for line in text.splitlines():
        ind = len(line) - len(line.lstrip(" "))
        if out and ind >= depth[-1] + len(PC.WRAP_INDENT) and line.strip():
            out[-1] += " " + line.strip()
        else:
            out.append(line)
            depth.append(ind)
    return out


class Kit:
    """A temporary project with a voice, a draft and a piece directory ready for a brief."""

    def __init__(self, with_piece=True, approve=True, external=None):
        pid = os.getpid()
        self._slot = TEMPLATE and with_piece and approve and external is None and pid not in _SLOT_BUSY
        if self._slot:
            _SLOT_BUSY.add(pid)
            self.tmp = helpers.SANDBOX / ("kit-%d" % pid)
            shutil.rmtree(self.tmp, ignore_errors=True)
            t = _TEMPLATES.get(pid)
            if t is not None:
                shutil.copytree(t["fresh"], self.tmp, symlinks=True)
                self._attach(t["attrs"])
                return
            self.tmp.mkdir()
        else:
            # Inside the suite's hermetic sandbox, so nothing reaches a real home, voice or cache.
            self.tmp = Path(tempfile.mkdtemp(prefix="pv-piece-test-", dir=str(helpers.SANDBOX)))
        self._build(with_piece, approve, external)
        if self._slot:
            tdir = helpers.SANDBOX / ("kit-template-%d" % pid)
            shutil.rmtree(tdir, ignore_errors=True)
            shutil.copytree(self.tmp, tdir, symlinks=True)
            _TEMPLATES[pid] = {"fresh": tdir, "digest": tree_digest(self.tmp), "ingested": None,
                               "attrs": {a: copy.deepcopy(getattr(self, a)) for a in ATTRS}}

    def _paths(self):
        self.root = self.tmp / "proj"
        self.voice_dir = self.root / ".plainvoice" / "voice"
        self.env = {"CLAUDE_PROJECT_DIR": str(self.root), "PLAINVOICE_HOME": str(self.voice_dir)}
        self._saved = {k: os.environ.get(k) for k in list(self.env) + ["XAI_API_KEY"]}
        os.environ.update(self.env)
        self.cwd = os.getcwd()
        os.chdir(self.root)

    def _attach(self, attrs):
        """Take up a copy of the template: the same paths, the same store and piece, nothing rebuilt."""
        self._paths()
        self.store = Store(self.voice_dir)
        for a in ATTRS:
            setattr(self, a, copy.deepcopy(attrs[a]))
        self.draft = self.root / "drafts" / "whetstone.md"
        self.piece = PC.Piece(self.root, "whetstone")

    def _build(self, with_piece, approve, external):
        self.root = self.tmp / "proj"
        (self.root / ".git").mkdir(parents=True)
        self._paths()
        self.store = Store(self.voice_dir)
        self.store.init("Synthetic Cook", summary="Plain kitchen talk with the reason joined to the step.",
                        registers={"workshop": "how-to notes for other home cooks"})
        a = self.tmp / "sink-stones.md"
        a.write_text(CORPUS_A, encoding="utf-8")
        b = self.tmp / "bread-knife.md"
        b.write_text(CORPUS_B, encoding="utf-8")
        own = self.tmp / "soak.own.md"
        own.write_text(HELD_OWN + "\n", encoding="utf-8")
        self.store.corpus_add(a, "own-hand", "workshop")
        self.store.corpus_add(b, "own-hand", "workshop")
        self.store.corpus_add(own, "own-rewrite", "workshop", name="pair-soak.own.md")
        self.store.rule_add({"id": "r-no-journey", "title": "No journey talk",
                             "statement": "Never call a task a journey.", "kind": "ban", "severity": "warn",
                             "scope": "sentence", "patterns": [{"regex": r"\bjourney\b", "flags": "i", "note": ""}],
                             "examples_bad": [HELD_MACHINE], "examples_good": [DEV_OWN]})
        self.held_pair = self.store.teach_add(HELD_MACHINE, rewrite=HELD_OWN, comment="Say what soaking does.",
                                              labels=["lexicon"])
        self.dev_pair = self.store.teach_add(DEV_MACHINE, rewrite=DEV_OWN, comment="No journeys.",
                                             labels=["lexicon"])
        self.held_flag = self.store.teach_add(HELD_FLAG, comment="Nobody dives into grits.", labels=["signpost"])
        self.dev_flag = self.store.teach_add(DEV_FLAG, comment="Just say it.", labels=["signpost"])
        assert self.held_pair["split"] == "heldout" and self.dev_pair["split"] == "dev"
        assert self.held_flag["split"] == "heldout" and self.dev_flag["split"] == "dev"
        if external is not None:
            self.store.dial_set("external.enabled", True)
            self.store.dial_set("external.command", external)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "whetstone-notes.md").write_text(DOC, encoding="utf-8")
        (self.root / "img").mkdir()
        (self.root / "img" / "angle.png").write_bytes(b"\x89PNG synthetic")
        (self.root / "drafts").mkdir()
        self.draft = self.root / "drafts" / "whetstone.md"
        self.draft.write_text(DRAFT, encoding="utf-8")
        self.piece = None
        if with_piece:
            self.piece = PC.new_piece("whetstone", str(self.draft))
            self.write_brief(brief())
            if approve:
                PC.approve_brief(self.piece, "Yes, that is the piece I want.")

    def write_brief(self, b):
        self.piece.brief_file.write_text(json.dumps(b, indent=2), encoding="utf-8")

    def close(self):
        os.chdir(self.cwd)
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)
        if self._slot:
            _SLOT_BUSY.discard(os.getpid())
            self._slot = False

    # Artifacts -----------------------------------------------------------

    def ctx(self):
        return PC.Ctx(self.piece, PC.Draft(self.draft))

    def d(self):
        return PC.Draft(self.draft)

    def line_of(self, needle):
        for n, ln in enumerate(self.d().lines, 1):
            if needle in ln:
                return n
        raise AssertionError("no line holds %r" % needle)

    def envelope(self, inst, kind="agent"):
        return {"schema": PC.SCHEMA_AUDIT, "instrument": inst, "draft_sha256": self.d().sha,
                "reader": {"kind": kind, "model": "test-model"}, "findings": []}

    def voice(self, inst="voice"):
        ctx = self.ctx()
        files = sorted(e["file"] for e in self.store.eligible_corpus() if e["file"] != "pair-soak.own.md")
        cw = ["corpus:%s#I keep two stones by the sink" % files[1],
              "corpus:%s#The cheapest fix I know" % files[0]]
        line = self.line_of("I soak the stone")
        a = self.envelope(inst, "external" if inst == "external" else "agent")
        a["findings"] = [{"id": ("x" if inst == "external" else "v") + "001", "code": "VOICE-READ",
                          "severity": "warn", "line": line, "excerpt": "I soak the stone in water",
                          "message": "The author names the bucket, not the water.", "evidence": [self.dev_pair["id"]],
                          "fix": "I soak the stone in a bucket", "status": "open"}]
        a["dispositions"] = [{"candidate": c["id"], "verdict": "ok", "why": "It lands the time on its own.",
                              "evidence": []} for c in ctx.candidates()]
        a["paragraphs"] = [{"para": p, "read": True, "would_author_write_it": "yes", "compared_with": list(cw),
                            "why": "Both passages join the reason to the step the same way."}
                           for p in ctx.draft.voice_paragraphs(ctx.brief)]
        a["overall"] = {"answer": "yes", "confidence": "medium",
                        "reasons": ["The steps carry their reasons the way the sink-stone notes do."], "corpus_gap": ""}
        if inst == "external":
            a["status"] = "ok"
            a["detail"] = ""
        return a

    def external(self, with_corpus=False):
        a = self.voice("external")
        if not with_corpus:
            for p in a["paragraphs"]:
                p["compared_with"] = []
        return a

    # Which fact a unit of the kit draft states, by a word of its text. Anything else rests on F1.
    FACT_WORDS = (("soak", "F2"), ("fifteen degrees", "F3"), ("6000", "F4"), ("Polish", "F4"))

    def facts(self):
        a = self.envelope("facts")
        a["map"] = []
        d = self.d()
        title = d.title_unit()
        for u in d.map_units():
            if title is not None and u.n == title.n:
                # The draft's title, its first H1, names the piece and carries no fact.
                a["map"].append({"unit": u.n, "text_sha": PC.text_sha(u.text), "facts": [], "class": "title"})
                continue
            fid = next((f for w, f in self.FACT_WORDS if w in u.text), "F1")
            a["map"].append({"unit": u.n, "text_sha": PC.text_sha(u.text), "facts": [fid], "class": "supported"})
        return a

    def requirements(self):
        a = self.envelope("requirements")
        a["requirements"] = [{"id": "Q1", "met": True, "where": [self.line_of("1000 grit whetstone")],
                              "why": "It names the 1000 grit stone."},
                             {"id": "Q2", "met": True, "where": [self.line_of("![The blade")],
                              "why": "The image shows the angle."}]
        a["assets"] = [{"id": "A1", "referenced_at": self.line_of("<!-- A1 -->"), "file_exists": True},
                       {"id": "A2", "referenced_at": self.line_of("<!-- A2 -->"), "file_exists": True}]
        title = self.d().title_unit()
        if title is not None:
            a["title"] = {"line": title.line, "held_to_brief": True,
                          "why": "It names the working title's subject in the same words."}
        return a

    def coldread(self):
        a = self.envelope("coldread")
        a["reader_profile"] = "A home cook with a pull-through sharpener and one good knife."
        a["answers"] = {"what_is_it_about": "Sharpening a knife on a stone in ten minutes.",
                        "what_i_learned": ["Soak the stone first."], "what_worked": ["The ten minutes."],
                        "where_i_stopped_caring": [],
                        "what_i_did_not_believe": [], "could_not_restate": [], "would_i_act": "yes",
                        "why": "Ten minutes and one stone is cheap enough to try.", "objections": []}
        return a

    def artifact(self, inst):
        return copy.deepcopy(getattr(self, inst)())

    def check_json(self):
        from plainvoice import check as C
        if self.piece is not None:
            # As pv check --json reads a draft of a piece: the way the gate reads it.
            return PC.check_for_cli(str(self.draft), self.store).to_json()
        text, sha = C.read_draft(self.draft)
        return C.check_with_voice(text, self.store, path=str(self.draft), source_sha=sha).to_json()

    def ingest_all(self):
        t = _TEMPLATES.get(os.getpid()) if self._slot else None
        pristine = t is not None and tree_digest(self.tmp) == t["digest"]
        if pristine and t["ingested"] is not None:
            # The same bytes in, so the same bytes out: take the copy of the template with everything ingested.
            shutil.rmtree(self.tmp)
            shutil.copytree(t["ingested"], self.tmp, symlinks=True)
            os.chdir(self.root)
            return
        PC.ingest("check", self.check_json(), str(self.draft))
        for inst in PC.READERS:
            PC.ingest(inst, self.artifact(inst), str(self.draft))
        if pristine:
            tdir = helpers.SANDBOX / ("kit-ingested-%d" % os.getpid())
            shutil.rmtree(tdir, ignore_errors=True)
            shutil.copytree(self.tmp, tdir, symlinks=True)
            t["ingested"] = tdir

    def ingest_external(self, art):
        """Validate and store an external artifact the way pv external run does after a reply."""
        from plainvoice import external as X
        ctx = PC.Ctx(self.piece, self.d())
        problems, _ = PC.validate_artifact("external", art, ctx)
        if problems:
            raise PC.Rejected("external", "(in memory)", problems)
        return X._store(self.piece, ctx, art)

    def log_events(self):
        return [json.loads(x) for x in self.piece.log_file.read_text(encoding="utf-8").splitlines()]
