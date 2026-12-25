"""The external reader, a model from another vendor that reads the voice pack.

pv builds the external pack, runs the configured command with it, takes the
first JSON object of the reply and validates it exactly as pv audit ingest
would. A refusal, a timeout, a reply with no usable object or a command that
cannot run is stored as inconclusive or unavailable with the raw reply beside
it. pv never fills in a verdict the reader did not give.

For grok the run bills the signed-in subscription only. It refuses when
XAI_API_KEY is set, since that would bill metered API credits. It checks
the login with `grok models` first, the way craftline's grok-review does.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import pack as PK
from . import piece as PC
from .voice import PvError, atomic_write, now

# grok's headless flags. --single cannot be combined with --prompt-file. A
# pack holding a corpus is longer than one command line argument may be, so the
# pack always goes in a prompt file.
GROK_FLAGS = (("--output-format", "plain"), ("--max-turns", "4"), ("--permission-mode", "plan"),
              ("--disable-web-search", None), ("--no-subagents", None), ("--no-memory", None))
GROK_DROP = ("--single", "-p")
PROMPT_TOKEN = "{prompt_file}"
PROBE_ATTEMPTS = 3


def is_grok(cmd):
    return bool(cmd) and Path(cmd[0]).name == "grok"


def grok_argv(cmd, prompt_file):
    out, skip = [cmd[0]], False
    for i, a in enumerate(cmd[1:], 1):
        if skip:
            skip = False
            continue
        if a in GROK_DROP:
            # An inline prompt after --single would become the session prompt, so it goes too.
            nxt = cmd[i + 1] if i + 1 < len(cmd) else None
            skip = nxt is not None and not nxt.startswith("-")
            continue
        out.append(a)
    out += ["--prompt-file", str(prompt_file)]
    for flag, val in GROK_FLAGS:
        if flag not in out:
            out += [flag] + ([val] if val is not None else [])
    return out


def generic_argv(cmd, prompt_file):
    """The command with {prompt_file} filled in, plus whether the pack still goes on stdin."""
    if any(PROMPT_TOKEN in a for a in cmd):
        return [a.replace(PROMPT_TOKEN, str(prompt_file)) for a in cmd], False
    return list(cmd), True


def model_name(cmd):
    for i, a in enumerate(cmd):
        if a in ("-m", "--model") and i + 1 < len(cmd):
            return "%s %s" % (Path(cmd[0]).name, cmd[i + 1])
    return Path(cmd[0]).name if cmd else "external"


def session_is_live(rc, out):
    if rc != 0:
        return False
    low = (out or "").lower()
    return "logged in with" in low and "not logged in" not in low


def probe_session(exe, env, sleep=time.sleep, attempts=PROBE_ATTEMPTS):
    """Whether `grok models` shows a signed-in session. A lone negative is retried before it is believed."""
    for i in range(attempts):
        try:
            p = subprocess.run([exe, "models"], capture_output=True, text=True, timeout=30, env=env,
                               stdin=subprocess.DEVNULL)
            if session_is_live(p.returncode, p.stdout):
                return True
        except (OSError, subprocess.SubprocessError):
            pass
        if i + 1 < attempts:
            sleep(1.0)
    return False


def run_command(argv, stdin_text, cwd, timeout, env):
    """(returncode, stdout, stderr, timed_out). On timeout the whole process group is killed."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin_text is not None
                            else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    try:
        out, err = proc.communicate(stdin_text.encode("utf-8") if stdin_text is not None else None,
                                    timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        out, err = proc.communicate()
        timed_out = True
    except BrokenPipeError:
        out, err = proc.communicate()
        timed_out = False
    dec = lambda b: (b or b"").decode("utf-8", errors="replace")
    return proc.returncode, dec(out), dec(err), timed_out


def first_json_object(text):
    """The first JSON object in a reply that carries the audit schema, else the first object at all."""
    dec = json.JSONDecoder()
    first = None
    i = text.find("{")
    while i >= 0:
        try:
            obj, _ = dec.raw_decode(text, i)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            if obj.get("schema") == PC.SCHEMA_AUDIT:
                return obj
            if first is None:
                first = obj
        i = text.find("{", i + 1)
    return first


def _artifact(draft, model, status, detail, **extra):
    a = {"schema": PC.SCHEMA_AUDIT, "instrument": "external", "draft_sha256": draft.sha,
         "reader": {"kind": "external", "model": model}, "findings": [], "status": status, "detail": detail}
    a.update(extra)
    return a


def _store(piece, draft, art, raw_name=None):
    art = dict(art)
    art["pv"] = {"ingested_at": now(), "source": "pv external run", "draft": piece.draft_rel,
                 "raw_reply": raw_name}
    return PC._store_artifact(piece, draft, "external", art, "pv external run")


def run(piece, store=None, timeout=None, env=None, sleep=time.sleep):
    """Run the external reader on the piece's current draft. Returns (status, detail, artifact path)."""
    env = dict(os.environ if env is None else env)
    store = PC.resolve_store(store)
    if store is None:
        raise PvError("no plainvoice 2 voice resolves, so there is no external pack to build")
    ext = store.dials().get("external") or {}
    cmd = ext.get("command") or []
    if not cmd or not all(isinstance(a, str) and a for a in cmd):
        raise PvError("external.command is empty; set it with pv dials set external.command '[\"grok\"]'")
    draft = PC.Draft(piece.draft_path)
    if not draft.exists:
        raise PvError("the draft %s does not exist" % piece.draft_rel)
    timeout = timeout or ext.get("timeout_s") or 600
    model = model_name(cmd)
    adir = piece.audit_dir(draft.sha)
    raw_path = adir / "external.raw.txt"

    def settle(status, detail, raw=None, **extra):
        raw_name = None
        if raw is not None:
            adir.mkdir(parents=True, exist_ok=True)
            atomic_write(raw_path, raw)
            raw_name = raw_path.name
        path = _store(piece, draft, _artifact(draft, model, status, detail, **extra), raw_name)
        return status, detail, path

    grok = is_grok(cmd)
    if grok and env.get("XAI_API_KEY"):
        return settle("unavailable", "refused to run grok because XAI_API_KEY is set, which would bill metered "
                                     "API credits. Unset it and rely on the signed-in grok session")
    exe = cmd[0] if os.sep in cmd[0] else shutil.which(cmd[0], path=env.get("PATH"))
    if not exe or not os.access(exe, os.X_OK):
        return settle("unavailable", "the command %s was not found or is not executable" % cmd[0])
    if grok and not probe_session(exe, env, sleep):
        return settle("unavailable", "grok reports no signed-in session after %d checks; run grok login so "
                                     "the reader bills the subscription" % PROBE_ATTEMPTS)

    prompt = PK.reader_pack("external", str(draft.path), piece, store)
    work = tempfile.mkdtemp(prefix="pv-external-")
    try:
        pf = Path(work) / "prompt.md"
        pf.write_text(prompt, encoding="utf-8")
        if grok:
            argv, stdin_text = grok_argv([exe] + cmd[1:], pf), None
        else:
            argv, use_stdin = generic_argv([exe] + cmd[1:], pf)
            stdin_text = prompt if use_stdin else None
        # The reader runs in an empty directory so nothing of the project is in reach.
        rc, out, err, timed_out = run_command(argv, stdin_text, work, timeout, env)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    raw = out if not err.strip() else out + "\n--- stderr ---\n" + err
    if timed_out:
        return settle("inconclusive", "the reader timed out after %ss" % timeout, raw)
    if rc != 0:
        return settle("inconclusive", 'the reader exited %d and wrote "%s"' % (rc, PC._short(err or out, 200)), raw)
    obj = first_json_object(out)
    if obj is None:
        return settle("inconclusive", "the reply holds no JSON object (it begins \"%s\")"
                      % PC._short(out, 120) if out.strip() else "the reply was empty", raw)
    now_draft = PC.Draft(piece.draft_path)
    if now_draft.sha != draft.sha:
        return settle("inconclusive", "the draft changed while the reader ran", raw)
    art = dict(obj)
    rd = art.get("reader") if isinstance(art.get("reader"), dict) else {}
    art.update({"schema": PC.SCHEMA_AUDIT, "instrument": "external", "draft_sha256": draft.sha,
                "reader": {"kind": "external", "model": rd.get("model") if PC._nonempty(rd.get("model"))
                           else model},
                "status": "ok", "detail": ""})
    ctx = PC.Ctx(piece, draft, store)
    ctx.include_corpus = bool(ext.get("include_corpus"))
    problems, computed = PC.validate_artifact("external", art, ctx)
    if problems:
        return settle("inconclusive", "the reply did not pass ingest with %s, first %s"
                      % (PC._plural(len(problems), "problem"), problems[0]), raw, problems=problems)
    adir.mkdir(parents=True, exist_ok=True)
    atomic_write(raw_path, raw)
    if computed.get("dispositions"):
        art["dispositions"] = computed["dispositions"]
    path = _store(piece, draft, art, raw_path.name)
    return "ok", "%s" % PC._plural(len(art.get("findings") or []), "finding"), path


def cmd_external_run(args):
    piece = PC.get_piece(args.piece)
    if Path(args.draft).resolve() != piece.draft_path:
        raise PvError("%s is not the draft of piece %s, which is %s" % (args.draft, piece.slug, piece.draft_rel))
    status, detail, path = run(piece, timeout=args.timeout)
    out = sys.stdout.write
    out("external reader %s\n" % status)
    out("%s\n" % detail)
    out("stored %s\n" % path)
    if (path.parent / "external.raw.txt").is_file():
        out("raw reply %s\n" % (path.parent / "external.raw.txt"))
    out("%s\n" % status)
    return 0


def register_cli(sub):
    p = sub.add_parser("external", help="the reader from another model vendor")
    es = p.add_subparsers(dest="external_cmd", metavar="<subcommand>")
    es.required = True
    a = es.add_parser("run", help="run the external reader on a piece's draft and store its artifact")
    a.add_argument("--piece", required=True, metavar="SLUG")
    a.add_argument("--draft", required=True, metavar="PATH")
    a.add_argument("--timeout", type=int, metavar="SECONDS", help="overrides external.timeout_s")
    a.set_defaults(func=cmd_external_run)
