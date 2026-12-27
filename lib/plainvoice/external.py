"""The external reader, a model from another vendor that reads the voice pack.

pv builds the external pack, runs the configured command with it, takes the
first JSON object of the reply and validates it exactly as pv audit ingest
would. A refusal, a timeout, a reply with no usable object or a command that
cannot run is stored as inconclusive or unavailable with the raw reply beside
it. pv never fills in a verdict the reader did not give.

For grok the run bills the signed-in subscription only. It refuses when
XAI_API_KEY is set and any token of the command names grok, since that would
bill metered API credits. It checks the login with `grok models` first, the
way craftline's grok-review does. Whatever the command, XAI_API_KEY never
reaches the child process.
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
from .safetext import shown_path
from .voice import PvError

# grok's headless flags. --single cannot be combined with --prompt-file. A
# pack holding a corpus is longer than one command line argument may be, so the
# pack always goes in a prompt file.
GROK_FLAGS = (("--output-format", "plain"), ("--max-turns", "4"), ("--permission-mode", "plan"),
              ("--disable-web-search", None), ("--no-subagents", None), ("--no-memory", None))
GROK_DROP = ("--single", "-p")
PROMPT_TOKEN = "{prompt_file}"
PROBE_ATTEMPTS = 3
RAW_NAME = "external.raw.txt"


SECRET_ENV = ("XAI_API_KEY",)


def is_grok(cmd):
    """Whether any token of the command names grok, so env grok and a grok-review wrapper count too."""
    return any(isinstance(a, str) and Path(a).name.startswith("grok") for a in cmd or [])


def grok_exe(cmd):
    """Whether the program itself is grok, so the grok flags and the login probe apply."""
    return bool(cmd) and Path(cmd[0]).name == "grok"


def child_env(env):
    return {k: v for k, v in env.items() if k not in SECRET_ENV}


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


def stated_model(cmd):
    """The model the command names with -m or --model, or None."""
    for i, a in enumerate(cmd):
        if a in ("-m", "--model") and i + 1 < len(cmd):
            return cmd[i + 1]
        if a.startswith("--model="):
            return a.split("=", 1)[1] or None
    return None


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


def _store(piece, ctx, art, raw_name=None, ran=None):
    """Store an external artifact with the record of what ran: the command, the argv pv built, the binary and the
    model if the reply or the command states one."""
    art = dict(art)
    ran = dict(ran or {})
    cmd = (ctx.store.dials().get("external") or {}).get("command") if ctx.store else None
    art["pv"] = dict(PC.pv_block(piece, ctx, PC.EXTERNAL_SOURCE), raw_reply=raw_name,
                     external_fingerprint=PC.external_fingerprint(ctx.store), command=cmd,
                     argv=ran.get("argv"), prompt_file=ran.get("prompt_file"), binary=ran.get("binary"),
                     model=ran.get("model"), model_requested=stated_model(cmd or []))
    return PC._store_artifact(piece, ctx.draft, "external", art, PC.EXTERNAL_SOURCE)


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
        raise PvError("the draft %s does not exist" % shown_path(piece.draft_rel))
    timeout = timeout or ext.get("timeout_s") or 600
    model = model_name(cmd)
    adir = piece.audit_dir(draft.sha)
    raw_path = adir / RAW_NAME
    ctx = PC.Ctx(piece, draft, store, include_corpus=bool(ext.get("include_corpus")))
    # A raw reply left by an earlier run must never pass for this run's.
    try:
        raw_path.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        raise PvError("cannot remove the stale %s (%s)" % (shown_path(raw_path), e.strerror or e))

    ran = {"argv": None, "prompt_file": None, "binary": None, "model": stated_model(cmd)}

    def settle(status, detail, raw=None, **extra):
        # The detail and the problems quote the reader's own output, which may hold anything. pv stores them as
        # one printable line each and keeps the exact reply in the raw file beside the artifact.
        detail = PC.printable(detail)
        if "problems" in extra:
            extra["problems"] = [PC.printable(x, 400) for x in extra["problems"]]
        raw_name = None
        if raw is not None:
            PC._write(raw_path, raw)
            raw_name = raw_path.name
        path = _store(piece, ctx, _artifact(draft, model, status, detail, **extra), raw_name, ran)
        return status, detail, path

    if is_grok(cmd) and env.get("XAI_API_KEY"):
        return settle("unavailable", "refused to run grok because XAI_API_KEY is set, which would bill metered "
                                     "API credits. Unset it and rely on the signed-in grok session")
    grok = grok_exe(cmd)
    env = child_env(env)
    exe = cmd[0] if os.sep in cmd[0] else shutil.which(cmd[0], path=env.get("PATH"))
    if not exe or not os.access(exe, os.X_OK):
        return settle("unavailable", "the command %s was not found or is not executable" % cmd[0])
    ran["binary"] = os.path.realpath(exe)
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
        ran.update(argv=list(argv), prompt_file=str(pf))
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
    problems, _ = PC.validate_artifact("external", art, ctx)
    if problems:
        return settle("inconclusive", "the reply did not pass ingest with %s, the first is %s"
                      % (PC._plural(len(problems), "problem"), problems[0]), raw, problems=problems)
    # The model the reply names is recorded only once the reply has passed ingest.
    if PC._nonempty(rd.get("model")):
        ran["model"] = rd["model"]
    PC._write(raw_path, raw)
    path = _store(piece, ctx, art, raw_path.name, ran)
    return "ok", "%s" % PC._plural(len(art.get("findings") or []), "finding"), path


def cmd_external_run(args):
    piece = PC.get_piece(args.piece)
    if PC.fs_resolve(args.draft, "the draft") != piece.draft_path:
        raise PvError("%s is not the draft of piece %s, which is %s" % (
            shown_path(args.draft), piece.slug, shown_path(piece.draft_rel)))
    status, detail, path = run(piece, timeout=args.timeout)
    out = sys.stdout.write
    out("external reader %s\n" % status)
    out("%s\n" % PC.printable(detail, PC.DETAIL_LIMIT))
    out("stored %s\n" % path)
    try:
        raw_name = (json.loads(PC.read_text_capped(path, "the stored reply")).get("pv") or {}).get("raw_reply")
    except (PvError, ValueError, AttributeError):
        raw_name = None
    if isinstance(raw_name, str) and PC.fs_is_file(path.parent / raw_name):
        out("raw reply %s\n" % (path.parent / raw_name))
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
