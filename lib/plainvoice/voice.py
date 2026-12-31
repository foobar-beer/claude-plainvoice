"""The voice store: resolve, load, validate and mutate.

Every mutation runs inside a transaction. Files are written atomically (a
temp file in the same directory, then a rename). After the writes the whole
store is validated. If it is invalid, every touched file is put back the way
it was and the command fails.
"""

import bisect
import errno
import stat
import datetime as _dt
import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path

from . import detect
from .safetext import printable as _printable, shown_path as _shown_path

SCHEMA_VOICE = "plainvoice.voice.v1"
SCHEMA_DIALS = "plainvoice.dials.v1"
SCHEMA_METRICS = "plainvoice.metrics.v1"
# on-request: the author typed it because a calibration asked for it, so it is their hand but no published piece.
PROVENANCES = ("own-hand", "own-rewrite", "live-chat", "on-request")
SPLITS = ("dev", "heldout")
FIDELITY = ("verbatim", "paraphrased")
RULE_KINDS = ("ban", "require", "prefer")
SEVERITIES = ("block", "warn", "candidate")
DIAL_SEVERITIES = ("block", "warn", "candidate", "off")
SCOPES = ("sentence", "paragraph", "piece")
ORIGINS = ("author", "default")
NO_LABEL = "(none)"
LIMIT_SECONDS = (2, 120)  # the range of limits.check_seconds
COMMAND_LIMIT_SECONDS = (5, 600)  # the range of limits.command_seconds

RE_SLUG_GAP = re.compile(r"[^a-z0-9]+")
RE_SHA256 = re.compile(r"[0-9a-f]{64}")
RE_PAIR_ID = re.compile(r"p\d{4,}")
RE_RULE_ID = re.compile(r"r-[a-z0-9][a-z0-9-]*")
RE_ITEM_ID = {"f": re.compile(r"f\d{4,}"), "p": RE_PAIR_ID}


class PvError(Exception):
    """A user-facing error. The CLI prints it and exits 2."""


class StoreJSONError(PvError, ValueError):
    """A store file that does not parse. Its message names the file."""


class StoreShapeError(StoreJSONError):
    """A store file that parses but holds the wrong kind of value. Its message names the file and the field."""


def _what(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true or false"
    if isinstance(v, (int, float)):
        return "a number"
    if isinstance(v, str):
        return "a string"
    return "a list" if isinstance(v, list) else "an object"


def _bad(file, field, want, got):
    raise StoreShapeError("%s %s must be %s, not %s; fix it or run pv voice validate"
                          % (file, field, want, _what(got)) if field else
                          "%s must be %s, not %s; fix it or run pv voice validate" % (file, want, _what(got)))


def _strings(file, field, v):
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        _bad(file, field, "a list of strings", v)


def _shape_fields(file, where, obj, text=(), lists=(), objects=()):
    for k in text:
        if k in obj and obj[k] is not None and not isinstance(obj[k], str):
            _bad(file, "%s%s" % (where, k), "a string", obj[k])
    for k in lists:
        if k in obj:
            _strings(file, "%s%s" % (where, k), obj[k])
    for k in objects:
        if k in obj and not isinstance(obj[k], dict):
            _bad(file, "%s%s" % (where, k), "an object", obj[k])


def shape_voice(v):
    """v, the content of voice.json, when it has the shape pv reads; else StoreShapeError."""
    if not isinstance(v, dict):
        _bad("voice.json", "", "an object", v)
    _shape_fields("voice.json", "", v, text=("schema", "name", "language", "summary", "smoothing", "created",
                                              "updated"), objects=("registers",))
    for k, line in (v.get("registers") or {}).items():
        if not isinstance(line, str):
            _bad("voice.json", "registers.%s" % k, "a string", line)
    return v


def shape_index(idx):
    """idx, the content of corpus/index.json, when it has the shape pv reads; else StoreShapeError."""
    f = "corpus/index.json"
    if not isinstance(idx, list):
        _bad(f, "", "a list", idx)
    for n, e in enumerate(idx, 1):
        where = "entry %d" % n
        if not isinstance(e, dict):
            _bad(f, where, "an object", e)
        name = e.get("file")
        if not isinstance(name, str) or not name or "/" in name or "\\" in name or name.startswith("."):
            raise StoreShapeError("%s %s file must be a plain file name inside corpus/; fix it or run pv voice "
                                  "validate" % (f, where))
        _shape_fields(f, where + " ", e, text=("provenance", "register", "date", "note", "from_pair", "sha256"))
        if "confirmed" in e and not isinstance(e["confirmed"], bool):
            _bad(f, where + " confirmed", "true or false", e["confirmed"])
    return idx


def shape_items(items, file):
    """items, the lines of pairs.jsonl or flags.jsonl, when they have the shape pv reads; else StoreShapeError."""
    for n, it in enumerate(items, 1):
        where = "line %d" % n
        if not isinstance(it, dict):
            _bad(file, where, "an object", it)
        if not isinstance(it.get("id"), str):
            _bad(file, where + " id", "a string", it.get("id"))
        _shape_fields(file, where + " ", it, text=("machine", "own", "text", "rewrite", "comment", "why", "source",
                                                   "date", "split", "fidelity", "draft"),
                      lists=("labels", "rule_ids"), objects=("capture",))
        if "seq" in it and (isinstance(it["seq"], bool) or not isinstance(it["seq"], int)):
            _bad(file, where + " seq", "a whole number", it["seq"])
        cap = it.get("capture")
        if isinstance(cap, dict):
            _shape_fields(file, where + " capture.", cap, text=("at", "mode", "used"), lists=("check_codes",))
    return items


def shape_rules(rules):
    """rules, the content of rules.json, when it has the shape pv reads; else StoreShapeError."""
    f = "rules.json"
    if not isinstance(rules, list):
        _bad(f, "", "a list", rules)
    for n, r in enumerate(rules, 1):
        if not isinstance(r, dict):
            _bad(f, "entry %d" % n, "an object", r)
        where = "rule %s " % r["id"] if isinstance(r.get("id"), str) else "entry %d " % n
        if not isinstance(r.get("id"), str):
            _bad(f, where + "id", "a string", r.get("id"))
        _shape_fields(f, where, r, text=("title", "statement", "kind", "severity", "scope", "origin", "detector",
                                         "date"), lists=("examples_bad", "examples_good"))
        pats = r.get("patterns", [])
        if not isinstance(pats, list):
            _bad(f, where + "patterns", "a list", pats)
        for k, p in enumerate(pats, 1):
            if not isinstance(p, dict):
                _bad(f, where + "pattern %d" % k, "an object", p)
            if not isinstance(p.get("regex"), str):
                _bad(f, where + "pattern %d regex" % k, "a string", p.get("regex"))
            _shape_fields(f, where + "pattern %d " % k, p, text=("flags", "note"))
    return rules


# The dials sections the core reads. The others (facts, external, models) belong to the piece workspace,
# which checks its own.
_CORE_DIALS = ("floor", "rhythm", "contrast", "personification", "lexicon", "severity", "limits")


def shape_dials(raw):
    """raw, the content of dials.json, when it has the shape pv reads; else StoreShapeError.

    Each dial the core reads must be the kind of value its default is: a
    number (never true or false), a string, true or false, a list of strings
    or a section. A string dial whose default is null may be null. Ranges
    are for pv voice validate and the code that reads the dial.
    """
    f = "dials.json"
    if not isinstance(raw, dict):
        _bad(f, "", "an object", raw)
    from .check import default_dials
    defaults = default_dials()
    for sec in _CORE_DIALS:
        if sec not in raw:
            continue
        v = raw[sec]
        if not isinstance(v, dict):
            _bad(f, sec, "an object", v)
        if sec == "severity":
            for code, val in v.items():
                if not isinstance(val, str):
                    _bad(f, "severity.%s" % code, "a string", val)
            continue
        for key, val in v.items():
            if key not in defaults[sec]:
                continue  # pv voice validate warns about a key pv does not know
            want = defaults[sec][key]
            field = "%s.%s" % (sec, key)
            if isinstance(want, bool):
                if not isinstance(val, bool):
                    _bad(f, field, "true or false", val)
            elif isinstance(want, (int, float)):
                if isinstance(val, bool) or not isinstance(val, (int, float)) or val != val or val in (
                        float("inf"), float("-inf")):
                    _bad(f, field, "a number", val)
            elif isinstance(want, list):
                _strings(f, field, val)
            elif want is None or isinstance(want, str):
                if not isinstance(val, str) and not (want is None and val is None):
                    _bad(f, field, "a string", val)
    return raw


def now():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def today():
    return _dt.date.today().isoformat()


def project_root(cwd=None, env=None):
    env = os.environ if env is None else env
    if env.get("CLAUDE_PROJECT_DIR"):
        return Path(env["CLAUDE_PROJECT_DIR"])
    p = Path(cwd or os.getcwd()).resolve()
    for d in [p] + list(p.parents):
        if (d / ".plainvoice").is_dir() or (d / ".git").exists():
            return d
    return None


def resolve_path(env=None, cwd=None):
    """Where the voice lives, by the documented resolution order."""
    env = os.environ if env is None else env
    if env.get("PLAINVOICE_HOME"):
        return Path(env["PLAINVOICE_HOME"]).expanduser()
    root = project_root(cwd, env)
    if root is not None and (root / ".plainvoice" / "voice").is_dir():
        return root / ".plainvoice" / "voice"
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base).expanduser() / "plainvoice"


# The one file helper. Every file a command reads from a path an author, a brief or a reader supplied goes
# through read_capped: a regular file of at most MAX_FILE_BYTES, so a device such as /dev/zero, a FIFO, a symlink
# loop or a huge file is one PvError line with exit 2 and never a hang, a MemoryError or a traceback.
MAX_FILE_BYTES = 10 * 1024 * 1024


class FsError(PvError):
    """A file system call on a path an author or a reader supplied failed. The message is one line; why holds the
    reason alone, for a caller that names the path its own way."""

    def __init__(self, msg, why=None):
        super().__init__(msg)
        self.why = why or msg


def fs_why(e):
    """Why a file system call failed, in a few words. Python 3.12 reports a symlink loop in Path.resolve as a
    RuntimeError and an open or a stat of one as ELOOP."""
    if isinstance(e, RuntimeError) or getattr(e, "errno", None) == errno.ELOOP:
        return "a symlink loop"
    return _printable(getattr(e, "strerror", None) or str(e), 120) or type(e).__name__


def fs(what, path, fn, *args):
    """fn(*args) for a path from a brief, an argument or an artifact. Every file system call on such a path goes
    through here, so a loop, a missing directory or a permission problem is one PvError line, never a traceback."""
    try:
        return fn(*args)
    except FsError:
        raise
    except (OSError, RuntimeError, ValueError) as e:
        raise FsError("cannot read %s %s (%s)" % (what, _shown_path(path), fs_why(e)), fs_why(e))


def fs_resolve(path, what="the path"):
    return fs(what, path, lambda: Path(path).resolve())


def fs_is_file(path, what="the path"):
    """Whether path names a regular file. A loop or a permission problem is an error, not False."""
    def go():
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return False
        except NotADirectoryError:
            return False
        return stat.S_ISREG(st.st_mode)
    return fs(what, path, go)


def read_capped(path, what, cap=MAX_FILE_BYTES):
    """The bytes of a regular file of at most cap bytes. Anything else is refused before it is read."""
    def go():
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise FsError("cannot read %s %s, since it is not a regular file" % (what, _shown_path(path)),
                              "it is not a regular file")
            if st.st_size > cap:
                why = "it holds %d bytes, more than the %d MB pv reads" % (st.st_size, cap // (1024 * 1024))
                raise FsError("cannot read %s %s, since %s" % (what, _shown_path(path), why), why)
            chunks, size = [], 0
            while True:
                b = os.read(fd, min(1 << 20, cap + 1 - size))
                if not b:
                    break
                chunks.append(b)
                size += len(b)
                if size > cap:
                    raise FsError("cannot read %s %s, since it grew past the %d MB pv reads" % (
                        what, _shown_path(path), cap // (1024 * 1024)))
            return b"".join(chunks)
        finally:
            os.close(fd)
    return fs(what, path, go)


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".%s." % path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_utf8(path):
    """A text file as UTF-8 with its line endings kept and a leading BOM dropped, read through read_capped."""
    text = read_capped(path, "the file").decode("utf-8")
    return text[1:] if text.startswith("\ufeff") else text


def _json_bytes(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _jsonl_bytes(items):
    return "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items).encode("utf-8")


def slug(text, limit=40):
    s = RE_SLUG_GAP.sub("-", text.lower()).strip("-")
    return (s[:limit].rstrip("-") or "rule")


class Txn:
    def __init__(self, store):
        self.store = store
        self.orig = {}

    def write(self, path, data):
        path = Path(path)
        if path not in self.orig:
            self.orig[path] = path.read_bytes() if path.exists() else None
        atomic_write(path, data)

    def remove(self, path):
        """Remove a file. A rollback writes it back."""
        path = Path(path)
        if path not in self.orig:
            self.orig[path] = path.read_bytes() if path.exists() else None
        if path.exists():
            path.unlink()

    def __enter__(self):
        return self

    def rollback(self):
        for path, data in self.orig.items():
            if data is None:
                if path.exists():
                    path.unlink()
            else:
                atomic_write(path, data)

    def __exit__(self, et, ev, tb):
        if et is not None:
            self.rollback()
            return False
        errors, _ = self.store.validate()
        if errors:
            self.rollback()
            raise PvError("refused, the store would be invalid:\n  " + "\n  ".join(errors))
        return False


def audit_capture(store, draft_path, span):
    """What an audit had done with this line when the author flagged it.

    Returns (audit_seen, audit_caught). Seen means a stored reader audit of a
    version of this draft held the text, caught means one of its findings
    overlapped it. Without a draft or a located span both are False.
    """
    if not draft_path or span is None:
        return False, False
    from .piece import audit_capture as piece_capture
    return piece_capture(draft_path, span)


_HABIT_CACHE = {}
_CODE_SHA = []


def cache_dir(env=None):
    """Where derived data is cached: PLAINVOICE_CACHE, else the XDG cache home."""
    env = os.environ if env is None else env
    if env.get("PLAINVOICE_CACHE"):
        return Path(env["PLAINVOICE_CACHE"]).expanduser()
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base).expanduser() / "plainvoice"


def code_sha():
    """A digest of the library code and shipped defaults, so a cache dies with a code change."""
    if not _CODE_SHA:
        h = hashlib.sha256()
        here = Path(__file__).resolve().parent
        for p in sorted(here.glob("*.py")) + sorted((here.parent.parent / "defaults").glob("*.json")):
            h.update(p.name.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
        _CODE_SHA.append(h.hexdigest())
    return _CODE_SHA[0]

# Codes that only fire because a line is checked on its own, with no
# surrounding paragraph. They say nothing about the line itself.
ISOLATION_ARTIFACTS = {"R-ONELINE"}


def _empty_profile():
    return {"words": 0, "sentences": 0, "triads": 0, "vtriads": 0, "codes": {},
            "phrases": {"L-MACHINE": {}, "L-SIGNPOST": {}}}


# A corpus file whose read failed this many times in a row gets FAIL_HINT in its note.
FAILS_FOR_HINT = 3
FAIL_HINT = "raise limits.check_seconds, or remove the file with pv corpus remove"
_FAILS = "fails-%s.json"   # the failures in a row of the corpus file with that text sha, in the habits cache
_MARK = ".killed"         # beside a part's name: its read could not be stopped (see bound.write_mark)


def _bound():
    from . import bound
    return bound


def _text_sha(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _killed_note(label, mark):
    """The note for a corpus file a fresh mark keeps out (see bound.Read). Reading it again would end the
    command too, so the note says at once what to do."""
    return ("%s could not be read in %g seconds and is left out of the habits; that read could not be stopped "
            "and ended a command, so pv leaves the file out until it, the rules or the dials change, or for a "
            "day; %s" % (label, mark.get("seconds") or 0, FAIL_HINT))


def _fails(cdir, tsha):
    """(failures in a row, last note) recorded for the corpus file with text sha tsha."""
    try:
        rec = json.loads((cdir / (_FAILS % tsha)).read_text(encoding="utf-8"))
        return int(rec["count"]), str(rec["note"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0, None


def _count_fail(cdir, tsha, note):
    """Add one failure in a row for the file with text sha tsha and return the count."""
    n = _fails(cdir, tsha)[0] + 1
    try:
        atomic_write(cdir / (_FAILS % tsha), json.dumps({"count": n, "note": note}))
    except OSError:
        pass
    return n


def _forget_fails(cdir, tsha):
    try:
        (cdir / (_FAILS % tsha)).unlink()
    except OSError:
        pass


def _left_out(note):
    part = _empty_profile()
    part["paras"] = {}
    part["left_out"] = note
    return part


def _add_profile(into, part, sign=1):
    """Add one habit part into another, or take it away with sign=-1."""
    for k in ("words", "sentences", "triads", "vtriads"):
        into[k] += sign * part.get(k, 0)
    for c, n in part["codes"].items():
        into["codes"][c] = into["codes"].get(c, 0) + sign * n
        if not into["codes"][c]:
            del into["codes"][c]
    for code, bucket in part["phrases"].items():
        dest = into["phrases"].setdefault(code, {})
        for ph, n in bucket.items():
            dest[ph] = dest.get(ph, 0) + sign * n
            if not dest[ph]:
                del dest[ph]


def para_at(doc, offset):
    """The block number (Unit.para) of the unit holding offset, or of the last unit before it."""
    starts = [u.start for u in doc.units]
    k = bisect.bisect_right(starts, offset) - 1
    return doc.units[k].para if k >= 0 else 0


def normalize_space(text):
    return " ".join(str(text).split())


def isolated_findings(text, store, habits=True):
    """Findings on text checked on its own, minus codes that only fire on a lone line.

    Findings about the read itself (detect.READ_CODES) are left out here and
    in context_findings, so a read that failed never counts as a catch.
    """
    from .check import check_with_voice
    res = check_with_voice(text, store, habits=habits)
    return [f for f in res.findings if f["code"] not in ISOLATION_ARTIFACTS and f["code"] not in detect.READ_CODES]


def context_findings(draft_text, text, store, habits=True):
    """Findings in a draft that overlap the given text, or None if it is not there."""
    from .check import check_with_voice
    from .segment import find_span
    from .bound import run_read
    span = run_read("the draft", find_span, draft_text, text)
    if span is None:
        return None, None
    res = check_with_voice(draft_text, store, habits=habits)
    return [f for f in res.findings if f["start"] < span[1] and f["end"] > span[0]
            and f["code"] not in detect.READ_CODES], span


def compute_capture(store, text, draft_path=None, at=None, mode=None):
    """Record what the instruments do with this line right now, before any tuning.

    With a draft the check runs over the whole draft and a finding counts when
    its character span overlaps the flagged text. Without one the text is
    checked on its own.
    """
    hits, span, used = None, None, mode or "isolated"
    if draft_path:
        p = Path(draft_path)
        if p.is_file():
            hits, span = context_findings(read_utf8(p), text, store)
            if hits is not None:
                used = "draft"
            else:
                used = "isolated (text not found in draft)"
        else:
            used = "isolated (draft missing)"
    if hits is None:
        hits = isolated_findings(text, store)
    seen, caught = audit_capture(store, draft_path, span)
    cap = {"at": at or now(), "check_caught": bool(hits),
           "check_codes": sorted({f["code"] for f in hits}),
           "audit_seen": seen, "audit_caught": caught, "mode": used}
    if mode == "import":
        # Computed when old material was imported, not when the author flagged it.
        cap["retrospective"] = True
    return cap


class Store:
    def __init__(self, path):
        self.path = Path(path)

    # Paths
    @property
    def voice_file(self):
        return self.path / "voice.json"

    @property
    def corpus_dir(self):
        return self.path / "corpus"

    @property
    def index_file(self):
        return self.corpus_dir / "index.json"

    @property
    def pairs_file(self):
        return self.path / "pairs.jsonl"

    @property
    def flags_file(self):
        return self.path / "flags.jsonl"

    @property
    def rules_file(self):
        return self.path / "rules.json"

    @property
    def dials_file(self):
        return self.path / "dials.json"

    @property
    def metrics_file(self):
        return self.path / "metrics.json"

    def exists(self):
        return self.voice_file.is_file()

    def is_v2(self):
        try:
            return self.exists() and self._json(self.voice_file).get("schema") == SCHEMA_VOICE
        except (ValueError, OSError, AttributeError):
            return False

    # Loading
    @staticmethod
    def _json(path, default=None):
        if not Path(path).exists():
            return default
        with open(path, encoding="utf-8") as fh:
            try:
                return json.load(fh)
            except ValueError as e:
                raise StoreJSONError("%s is not valid JSON: %s" % (Path(path).name, e))

    @staticmethod
    def _jsonl(path):
        out = []
        if not Path(path).exists():
            return out
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        out.append(json.loads(line))
                    except ValueError as e:
                        raise StoreJSONError("%s is not valid JSON: %s" % (Path(path).name, e))
        return out

    # Every command reads the store through these, so a file of the wrong shape is one message that names
    # the file and the field, never a crash further in. pv voice validate reads the files as they are and
    # lists every problem.
    def voice(self):
        return shape_voice(self._json(self.voice_file, {}))

    def index(self):
        return shape_index(self._json(self.index_file, []))

    def pairs(self):
        return shape_items(self._jsonl(self.pairs_file), "pairs.jsonl")

    def flags(self):
        return shape_items(self._jsonl(self.flags_file), "flags.jsonl")

    def rules(self):
        return shape_rules(self._json(self.rules_file, []))

    def dials_override(self):
        raw = self._json(self.dials_file, {})
        d = dict(shape_dials(raw))
        d.pop("schema", None)
        return d

    def dials(self):
        from .check import deep_merge, default_dials
        return deep_merge(default_dials(), self.dials_override())

    def metrics(self):
        return self._json(self.metrics_file)

    def metrics_values(self):
        m = self.metrics()
        return m.get("metrics") if isinstance(m, dict) else None

    def items(self):
        """Pairs and flags in arrival order, each tagged with its kind."""
        out = [dict(p, _kind="pair") for p in self.pairs()] + [dict(f, _kind="flag") for f in self.flags()]
        out.sort(key=lambda i: (i.get("seq", 0), i.get("capture", {}).get("at", ""), i["id"]))
        return out

    def eligible_corpus(self):
        return [e for e in self.index() if e.get("confirmed") is True and e.get("provenance") in PROVENANCES]

    def corpus_for_packs(self):
        """The confirmed corpus entries a pack shows, each text once.

        The own side of a teach pair is also stored as corpus so that it counts
        for metrics and habits. Its index entry carries from_pair with the pair
        id. A pack that shows the pair already skips it here.
        """
        return [e for e in self.eligible_corpus() if not e.get("from_pair")]

    def corpus_texts(self):
        out = []
        for e in self.eligible_corpus():
            p = self.corpus_dir / e["file"]
            if p.is_file():
                out.append((e, read_utf8(p)))
        return out

    def corpus_sha(self):
        h = hashlib.sha256()
        for e in sorted(self.eligible_corpus(), key=lambda e: e["file"]):
            p = self.corpus_dir / e["file"]
            h.update(e["file"].encode("utf-8") + b"\0")
            if p.is_file():
                h.update(p.read_bytes())
            h.update(b"\0")
        return h.hexdigest()

    # Validation
    def validate(self):
        errors, warnings = [], []
        E, W = errors.append, warnings.append
        if not self.exists():
            return ["no voice.json at %s" % self.path], []
        try:
            v = self._json(self.voice_file, {})
        except ValueError as e:
            return [str(e) if isinstance(e, StoreJSONError) else "voice.json is not valid JSON: %s" % e], []
        if not isinstance(v, dict):
            return ["voice.json must be an object"], []
        if v.get("schema") != SCHEMA_VOICE:
            E("voice.json schema must be %s" % SCHEMA_VOICE)
        for k in ("name", "language", "summary", "created", "updated"):
            if not isinstance(v.get(k), str):
                E("voice.json %s must be a string" % k)
        if isinstance(v.get("name"), str) and not v["name"].strip():
            E("voice.json name is empty")
        if isinstance(v.get("summary"), str) and not v["summary"].strip():
            W("voice.json summary is empty")
        if not isinstance(v.get("registers", {}), dict) or not all(
                isinstance(x, str) for x in v.get("registers", {}).values()):
            E("voice.json registers must map names to one-line strings")
        if "smoothing" in v and not isinstance(v["smoothing"], str):
            E("voice.json smoothing must be a string")

        # Rules first, so items can refer to them.
        rule_ids = set()
        try:
            rules = self._json(self.rules_file, [])
        except ValueError as e:
            rules = []
            E(str(e) if isinstance(e, StoreJSONError) else "rules.json is not valid JSON: %s" % e)
        if not isinstance(rules, list):
            E("rules.json must be a list")
            rules = []
        for r in rules:
            errors.extend(validate_rule(r, rule_ids))
            if isinstance(r, dict) and isinstance(r.get("id"), str):
                rule_ids.add(r["id"])

        # Corpus.
        try:
            idx = self._json(self.index_file, [])
        except ValueError as e:
            idx = []
            E(str(e) if isinstance(e, StoreJSONError) else "corpus/index.json is not valid JSON: %s" % e)
        if not isinstance(idx, list):
            E("corpus/index.json must be a list")
            idx = []
        files = set()
        for n, e in enumerate(idx):
            where = "corpus/index.json entry %d" % (n + 1)
            if not isinstance(e, dict):
                E(where + " must be an object")
                continue
            f = e.get("file")
            if not isinstance(f, str) or not f or "/" in f or f.startswith("."):
                E(where + " file must be a plain file name")
                continue
            if f in files:
                E(where + " repeats file %s" % f)
            files.add(f)
            if not (self.corpus_dir / f).is_file():
                E(where + " file %s is missing from corpus/" % f)
            elif "sha256" in e:
                if not isinstance(e["sha256"], str) or not RE_SHA256.fullmatch(e["sha256"]):
                    E(where + " sha256 must be 64 lowercase hex characters")
                elif hashlib.sha256((self.corpus_dir / f).read_bytes()).hexdigest() != e["sha256"]:
                    W("corpus/%s was edited in place since it was added (sha256 differs); the author "
                      "confirmed the old text, so add the new text again with pv corpus add" % f)
            if e.get("provenance") not in PROVENANCES:
                E(where + " provenance must be one of %s" % ", ".join(PROVENANCES))
            if not isinstance(e.get("register"), str):
                E(where + " register must be a string")
            if not isinstance(e.get("confirmed"), bool):
                E(where + " confirmed must be true or false")
            if not isinstance(e.get("date"), str):
                E(where + " date must be a string")
            if "note" in e and not isinstance(e["note"], str):
                E(where + " note must be a string")
            if "from_pair" in e and not (isinstance(e["from_pair"], str) and RE_PAIR_ID.fullmatch(e["from_pair"])):
                E(where + " from_pair must be a pair id such as p0001")
        if self.corpus_dir.is_dir():
            for p in self.corpus_dir.iterdir():
                if p.is_file() and p.name != "index.json" and not p.name.startswith(".") and p.name not in files:
                    W("corpus/%s is not listed in corpus/index.json" % p.name)
        try:
            pair_ids = {p.get("id") for p in self.pairs()}
        except ValueError:
            pair_ids = None
        if pair_ids is not None:
            for e in idx:
                if isinstance(e, dict) and e.get("from_pair") and e["from_pair"] not in pair_ids:
                    W("corpus/%s names pair %s, which pairs.jsonl does not hold" % (e.get("file"), e["from_pair"]))

        # Pairs and flags.
        for fname, prefix, required in (("pairs.jsonl", "p", ("machine", "own")),
                                        ("flags.jsonl", "f", ("text",))):
            path = self.path / fname
            seen = set()
            if not path.exists():
                continue
            with open(path, encoding="utf-8") as fh:
                for ln, line in enumerate(fh, 1):
                    if not line.strip():
                        continue
                    where = "%s line %d" % (fname, ln)
                    try:
                        it = json.loads(line)
                    except ValueError as e:
                        E(where + " is not valid JSON: %s" % e)
                        continue
                    errors.extend(validate_item(it, prefix, required, rule_ids, where))
                    if isinstance(it, dict):
                        if it.get("id") in seen:
                            E(where + " repeats id %s" % it.get("id"))
                        seen.add(it.get("id"))

        # Dials.
        try:
            draw = self._json(self.dials_file, {"schema": SCHEMA_DIALS})
        except ValueError as e:
            draw = {}
            E(str(e) if isinstance(e, StoreJSONError) else "dials.json is not valid JSON: %s" % e)
        if not isinstance(draw, dict):
            E("dials.json must be an object")
        else:
            if draw.get("schema") != SCHEMA_DIALS:
                E("dials.json schema must be %s" % SCHEMA_DIALS)
            from .check import deep_merge, default_dials
            defaults = default_dials()
            bad = [k for k, v in draw.items() if k != "schema" and isinstance(defaults.get(k), dict)
                   and not isinstance(v, dict)]
            for k in bad:
                E("dials.json section %s must be an object, not %s" % (k, json.dumps(draw[k])))
            good = {k: v for k, v in draw.items() if k not in bad and k != "schema"}
            e2, w2 = validate_dials(deep_merge(defaults, good), draw)
            errors.extend(e2)
            warnings.extend(w2)

        # Corpus files the last read of the habits left out. This reads no file through the detectors.
        if not errors:
            try:
                for _, note in sorted(self.habit_left_out().items()):
                    W(note)
            except (OSError, ValueError, PvError):
                pass

        # Metrics.
        if self.metrics_file.exists() and not errors:
            try:
                m = self.metrics()
                if not isinstance(m, dict) or not all(k in m for k in ("corpus_sha", "computed_at", "metrics")):
                    E("metrics.json must carry corpus_sha, computed_at and metrics")
                elif m["corpus_sha"] != self.corpus_sha():
                    W("metrics.json is stale; run pv voice metrics")
            except ValueError as e:
                E(str(e) if isinstance(e, StoreJSONError) else "metrics.json is not valid JSON: %s" % e)
        if not errors:
            # The shape every command reads the store through (see Store.voice), so valid means usable.
            for f in (self.voice, self.index, self.pairs, self.flags, self.rules, self.dials_override):
                try:
                    f()
                except StoreJSONError as e:
                    E(str(e))
        return errors, warnings

    # Mutation
    def init(self, name, language="en-US", summary="", registers=None, smoothing=""):
        if self.exists():
            raise PvError("a voice already exists at %s" % self.path)
        if not name or not name.strip():
            raise PvError("a voice needs a name")
        from .check import default_rules
        stamp = now()
        with Txn(self) as t:
            t.write(self.voice_file, _json_bytes({
                "schema": SCHEMA_VOICE, "name": name, "language": language, "summary": summary,
                "registers": registers or {}, "smoothing": smoothing,
                "created": stamp, "updated": stamp}))
            t.write(self.index_file, _json_bytes([]))
            t.write(self.pairs_file, b"")
            t.write(self.flags_file, b"")
            t.write(self.rules_file, _json_bytes(default_rules()))
            t.write(self.dials_file, _json_bytes({"schema": SCHEMA_DIALS}))

    def _touch(self, t):
        v = self.voice()
        v["updated"] = now()
        t.write(self.voice_file, _json_bytes(v))

    def _require(self):
        if not self.exists():
            raise PvError("no voice at %s; run pv voice init first" % self.path)

    def corpus_add(self, src, provenance, register, note="", date=None, confirmed=True, name=None, txn=None,
                   from_pair=None):
        self._require()
        if provenance not in PROVENANCES:
            raise PvError("provenance must be one of %s; machine text never enters the corpus"
                          % ", ".join(PROVENANCES))
        data = read_capped(src, "the corpus file") if not isinstance(src, bytes) else src
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise PvError("corpus files must be UTF-8 text")
        base = name or Path(src).name
        idx = self.index()
        names = {e["file"] for e in idx}
        for e in idx:
            p = self.corpus_dir / e["file"]
            if p.is_file() and p.read_bytes() == data:
                if from_pair and not e.get("from_pair"):
                    # The same text is already corpus. It is now also a pair's own side, so packs show it once.
                    self._set_from_pair(e["file"], from_pair, txn)
                return e["file"], False
        stem, suffix = os.path.splitext(base)
        cand, k = base, 2
        while cand in names or (self.corpus_dir / cand).exists():
            cand = "%s-%d%s" % (stem, k, suffix)
            k += 1
        entry = {"file": cand, "provenance": provenance, "register": register, "date": date or today(),
                 "confirmed": bool(confirmed), "note": note or "", "sha256": hashlib.sha256(data).hexdigest()}
        if from_pair:
            entry["from_pair"] = from_pair

        def run(t):
            t.write(self.corpus_dir / cand, data)
            t.write(self.index_file, _json_bytes(self.index() + [entry]))
            self._touch(t)

        if txn is not None:
            run(txn)
        else:
            with Txn(self) as t:
                run(t)
        return cand, True

    def _set_from_pair(self, fname, pair_id, txn=None):
        idx = [dict(e, from_pair=pair_id) if e.get("file") == fname else e for e in self.index()]

        def run(t):
            t.write(self.index_file, _json_bytes(idx))
            self._touch(t)

        if txn is not None:
            run(txn)
        else:
            with Txn(self) as t:
                run(t)

    def corpus_remove(self, fname):
        """Take a file out of the corpus. It moves to corpus/removed/ and is never deleted.

        Returns the path it moved to, relative to the voice directory.
        """
        self._require()
        name = str(fname)
        given = Path(name)
        if given.is_absolute() and given.parent.resolve() == self.corpus_dir.resolve():
            name = given.name
        elif name.startswith("corpus/"):
            name = name[len("corpus/"):]
        if not name or "/" in name or name.startswith("."):
            raise PvError("name a corpus file as pv corpus list shows it, such as notes.md")
        fname = name
        idx = self.index()
        entry = next((e for e in idx if e.get("file") == fname), None)
        if entry is None:
            raise PvError("corpus/%s is not in the corpus index; pv corpus list shows what is" % fname)
        src = self.corpus_dir / fname
        removed = self.corpus_dir / "removed"
        stem, suffix = os.path.splitext(fname)
        dest, k = removed / fname, 2
        while dest.exists():
            dest = removed / ("%s-%d%s" % (stem, k, suffix))
            k += 1
        data = src.read_bytes() if src.is_file() else None
        with Txn(self) as t:
            if data is not None:
                t.write(dest, data)
                t.remove(src)
            t.write(self.index_file, _json_bytes([e for e in idx if e is not entry]))
            self._touch(t)
        return dest.relative_to(self.path).as_posix() if data is not None else None

    def rule_add(self, rule, txn=None):
        self._require()
        rules = self.rules()
        r = normalize_rule(rule)
        if not r.get("id"):
            base = "r-" + slug(r["title"])
            rid, k = base, 2
            while any(x["id"] == rid for x in rules):
                rid = "%s-%d" % (base, k)
                k += 1
            r["id"] = rid
        if any(x["id"] == r["id"] for x in rules):
            raise PvError("rule %s already exists; use pv rule update" % r["id"])
        errs = validate_rule(r, set())
        if errs:
            raise PvError("invalid rule:\n  " + "\n  ".join(errs))

        def run(t):
            t.write(self.rules_file, _json_bytes(rules + [r]))
            self._touch(t)

        if txn is not None:
            run(txn)
        else:
            with Txn(self) as t:
                run(t)
        return r

    def rule_update(self, rid, changes, add_patterns=(), clear_patterns=False, add_bad=(), add_good=()):
        self._require()
        rules = self.rules()
        for i, r in enumerate(rules):
            if r.get("id") == rid:
                r = dict(r)
                for k, v in changes.items():
                    if v is not None:
                        r[k] = v
                if clear_patterns:
                    r["patterns"] = []
                r["patterns"] = list(r.get("patterns") or []) + list(add_patterns)
                r["examples_bad"] = list(r.get("examples_bad") or []) + list(add_bad)
                r["examples_good"] = list(r.get("examples_good") or []) + list(add_good)
                r["date"] = today()
                errs = validate_rule(r, set())
                if errs:
                    raise PvError("invalid rule:\n  " + "\n  ".join(errs))
                rules[i] = r
                with Txn(self) as t:
                    t.write(self.rules_file, _json_bytes(rules))
                    self._touch(t)
                return r
        raise PvError("no rule %s" % rid)

    def teach_link(self, item_id, rule_ids):
        """Link a stored flag or pair to rules. The capture is left as it was."""
        self._require()
        known = {r["id"] for r in self.rules()}
        missing = [r for r in rule_ids if r not in known]
        if missing:
            raise PvError("unknown rule id: %s" % ", ".join(missing))
        for path, coll in ((self.pairs_file, self.pairs()), (self.flags_file, self.flags())):
            for i, it in enumerate(coll):
                if it.get("id") == item_id:
                    it = dict(it)
                    it["rule_ids"] = list(it.get("rule_ids") or []) + [r for r in rule_ids
                                                                      if r not in (it.get("rule_ids") or [])]
                    coll[i] = it
                    with Txn(self) as t:
                        t.write(path, _jsonl_bytes(coll))
                        self._touch(t)
                    return it
        raise PvError("no flag or pair %s" % item_id)

    def dial_get(self, key):
        d = self.dials()
        for part in key.split("."):
            if not isinstance(d, dict) or part not in d:
                raise PvError("no dial %s" % key)
            d = d[part]
        return d

    def dial_list_change(self, key, item, remove=False):
        """Add one string to a list dial or take it out. Returns the new list. Comparison ignores case and
        runs of white space, so a phrase is stored once however it was typed."""
        cur = self.dial_get(key)
        if not isinstance(cur, list):
            raise PvError("dial %s is no list; use pv dials set" % key)
        if not isinstance(item, str) or not item.strip():
            raise PvError("give the entry as text")

        def fold(x):
            return " ".join(str(x).lower().split()).strip(" ,.;:!?\"'()")
        has = any(fold(x) == fold(item) for x in cur)
        if remove:
            if not has:
                raise PvError("dial %s holds no entry %s" % (key, json.dumps(item, ensure_ascii=False)))
            new = [x for x in cur if fold(x) != fold(item)]
        else:
            new = cur if has else cur + [" ".join(item.split())]
        if new != cur:
            self.dial_set(key, new)
        return new

    def dial_set(self, key, value):
        """Set one dial in the voice's dials.json. Validation refuses illegal values."""
        self._require()
        from .check import default_dials
        parts = key.split(".")
        raw = self._json(self.dials_file, {"schema": SCHEMA_DIALS})
        if raw is None:
            raw = {"schema": SCHEMA_DIALS}
        if not isinstance(raw, dict):
            _bad("dials.json", "", "an object", raw)
        if parts[0] == "severity":
            # The severity section is a map keyed by detector code, as in severity.C-NOTBUT. Null removes a key.
            if len(parts) != 2:
                raise PvError("set one code at a time, for example severity.C-NOTBUT")
            errs = validate_severity_map({parts[1]: value}) if value is not None else []
            if errs:
                raise PvError(errs[0])
            sev = raw.get("severity")
            sev = dict(sev) if isinstance(sev, dict) else {}
            if value is None:
                sev.pop(parts[1], None)
            else:
                sev[parts[1]] = value
            raw["severity"] = sev
            with Txn(self) as t:
                t.write(self.dials_file, _json_bytes(raw))
                self._touch(t)
            return
        node = default_dials()
        for part in parts:
            if not isinstance(node, dict) or part not in node or part == "schema":
                raise PvError("no dial %s" % key)
            node = node[part]
        if isinstance(node, dict):
            raise PvError("%s is a section; set one key inside it" % key)
        cur = raw
        for n, part in enumerate(parts[:-1]):
            if cur.get(part) is None:
                cur[part] = {}  # a section set to null holds nothing to keep
            cur = cur[part]
            if not isinstance(cur, dict):
                _bad("dials.json", ".".join(parts[:n + 1]), "an object", cur)
        cur[parts[-1]] = value
        with Txn(self) as t:
            t.write(self.dials_file, _json_bytes(raw))
            self._touch(t)

    def next_split(self, label, items=None):
        """First item of a label goes to heldout, then dev, then heldout and so on."""
        items = self.items() if items is None else items
        n = sum(1 for i in items if primary_label(i) == label)
        return "heldout" if n % 2 == 0 else "dev"

    def _next_id(self, items, prefix):
        nums = [int(i["id"][1:]) for i in items if RE_ITEM_ID[prefix].fullmatch(str(i.get("id", "")))]
        return "%s%04d" % (prefix, (max(nums) + 1) if nums else 1)

    def teach_add(self, text, rewrite=None, comment="", labels=(), rule_ids=(), draft=None, source=None,
                  fidelity="verbatim", txn=None, capture=None, date=None):
        self._require()
        if not text or not text.strip():
            raise PvError("teach needs the text the author flagged")
        if fidelity not in FIDELITY:
            raise PvError("fidelity must be one of %s" % ", ".join(FIDELITY))
        known = {r["id"] for r in self.rules()}
        missing = [r for r in rule_ids if r not in known]
        if missing:
            raise PvError("unknown rule id: %s" % ", ".join(missing))
        labels = [l for l in labels if l]
        draft_ref = None
        if draft:
            # The draft goes through the one file helper: a device, a FIFO, a loop or a file over the cap is one
            # line and exit 2. A draft that no longer exists is allowed; the capture then reads the line alone.
            draft_ref = str(fs_resolve(draft, "the draft"))
            if fs("the draft", draft, os.path.lexists, draft) and fs("the draft", draft, os.path.exists, draft):
                read_capped(draft, "the draft")
        # Capture first, against the store as it is now.
        cap = capture or compute_capture(self, text, draft)
        items = self.items()
        split = self.next_split(labels[0] if labels else NO_LABEL, items)
        src = source or (draft_ref or "teach")
        if rewrite is not None and rewrite.strip():
            pairs = self.pairs()
            item = {"id": self._next_id(pairs, "p"), "machine": text, "own": rewrite, "why": comment or "",
                    "labels": labels, "rule_ids": list(rule_ids), "source": src, "date": date or today(),
                    "split": split, "capture": cap}
            if draft_ref:
                item["draft"] = draft_ref
            path, coll = self.pairs_file, pairs
        else:
            flags = self.flags()
            item = {"id": self._next_id(flags, "f"), "text": text, "comment": comment or "",
                    "labels": labels, "rule_ids": list(rule_ids), "source": src, "date": date or today(),
                    "split": split, "fidelity": fidelity, "capture": cap}
            if draft_ref:
                item["draft"] = draft_ref
            path, coll = self.flags_file, flags
        item["seq"] = max([i.get("seq", 0) for i in items] + [0]) + 1

        def run(t):
            t.write(path, _jsonl_bytes(coll + [item]))
            self._touch(t)

        if txn is not None:
            run(txn)
        else:
            with Txn(self) as t:
                run(t)
        return item

    def habit_parts(self):
        """The corpus profile of each confirmed corpus file, as (entry, text, part).

        The detectors run over each file with the voice's dials and rules,
        reading quoted units too, since every word in the corpus is the
        author's. A part holds the count of each code, of each lexicon entry
        and signpost and of the triples, plus the words and the measured
        sentences, for the file and for each of its blocks under "paras" (a
        paragraph, a list item, a quote). Parts add up, so a profile that leaves
        a file or one paragraph out is cheap.

        Each file is one read under limits.check_seconds, or what
        bound.read_budget leaves when the command is nearly spent. A file
        whose read runs out of time or fails adds nothing and is left out of
        the habits. Its part says why under "left_out" (habit_notes lists
        them) and the command warns once (bound.note_left_out); what the
        command reports still holds for the rest of the corpus, so its exit
        code does not change. Only a read that succeeds is cached, on disk
        per file (see cache_dir), keyed on the file's text, the rules, the
        dials and the code. A file that failed is read again by the next
        command, so a timeout caused by load does not stick. After
        FAILS_FOR_HINT failures in a row the note says how to fix it. A read
        that cannot be stopped makes the watching process kill the worker. It
        writes a mark first (see bound.Read). While the mark is fresh the next
        commands leave that file out at once, with the same note, instead of
        dying on it.
        """
        base = self._habit_base()
        key = hashlib.sha256((base + self.corpus_sha()).encode("ascii")).hexdigest()
        if key in _HABIT_CACHE:
            return _HABIT_CACHE[key]
        texts = self.corpus_texts()
        cdir = self._habit_dir()
        parts, keys = [], set()
        settings = None
        for e, text in texts:
            fkey = self._habit_key(base, text)
            tsha = _text_sha(text)
            keys.update((fkey + ".json", _FAILS % tsha, fkey + _MARK, "count-%s%s" % (tsha, _MARK)))
            try:
                part = json.loads((cdir / (fkey + ".json")).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                part = None
            if not isinstance(part, dict) or "paras" not in part or part.get("left_out"):
                if settings is None:
                    settings = self._habit_settings()
                part = self._read_part(e, text, cdir, fkey, tsha, settings)
            parts.append((e, text, part))
        if _bound().in_worker() or not any(p.get("left_out") for _, _, p in parts):
            # A worker runs one command, so it reads a file once however often the command asks. A longer
            # process works a profile that left a file out again on the next call.
            _HABIT_CACHE[key] = parts
        try:
            for old in cdir.iterdir():
                if old.name not in keys and not old.name.endswith(".tmp"):
                    old.unlink()
        except OSError:
            pass
        return parts

    def _read_part(self, e, text, cdir, fkey, tsha, settings):
        """The habit part of one corpus file not in the cache, read now, or a part that says why it is left out."""
        bound = _bound()
        label = "corpus file %s" % e["file"]
        mark = cdir / (fkey + _MARK)
        killed = bound.read_mark(mark)
        note, counts = None, True
        if killed:
            note, counts = _killed_note(label, killed), False
        else:
            budget = bound.read_budget()
            if budget == 0:
                # Not the file's doing, so it does not count against it; the next command reads it.
                note = ("%s is left out of the habits because the command's %g seconds (limits.command_seconds) "
                        "were nearly spent" % (label, bound.command_seconds()))
                counts = False
            else:
                r = bound.Read(label, budget, mark=mark)
                part = None
                try:
                    with r:
                        part = self._profile_file(text, *settings)
                except Exception as ex:  # noqa: BLE001, MemoryError too: one bad file must not take the habits down
                    note = ("%s could not be read (%s: %s) and is left out of the habits"
                            % (label, type(ex).__name__, str(ex)[:200] or "no message"))
                if r.timed_out:
                    note = "%s could not be read %s and is left out of the habits" % (label, r.within())
                    # A read cut short by the command's limit may finish with the whole of limits.check_seconds.
                    counts = budget is None or budget >= bound.check_limit()
                if note is None:
                    try:
                        atomic_write(cdir / (fkey + ".json"), json.dumps(part))
                    except OSError:
                        pass  # a cache that cannot be written only costs time
                    _forget_fails(cdir, tsha)
                    return part
        fails = _count_fail(cdir, tsha, note) if counts else _fails(cdir, tsha)[0]
        if fails >= FAILS_FOR_HINT and not killed:
            note += "; it failed %d times in a row: %s" % (fails, FAIL_HINT)
        bound.note_left_out(note)
        return _left_out(note)

    def _habit_base(self):
        h = hashlib.sha256()
        for part in (code_sha().encode("ascii"), self.rules_file.read_bytes() if self.rules_file.exists() else b"",
                     self.dials_file.read_bytes() if self.dials_file.exists() else b""):
            h.update(part + b"\0")
        return h.hexdigest()

    @staticmethod
    def _habit_key(base, text):
        return hashlib.sha256((base + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest())
                              .encode("ascii")).hexdigest()

    def _habit_dir(self):
        return cache_dir() / ("habits-%s" % hashlib.sha256(str(self.path.resolve()).encode("utf-8")).hexdigest()[:16])

    def _habit_settings(self):
        from . import check as C
        dials, rules = self.dials_override(), self.rules()
        return dials, rules, C.deep_merge(C.default_dials(), dials)

    @staticmethod
    def _profile_file(text, dials, rules, merged):
        from . import check as C
        from .detect import Ctx, metric_sentences, triads
        res = C.check_text(text, dials=dials, rules=rules, include_quotes=True)
        doc = res.doc
        paras = {}

        def sub(pid):
            return paras.setdefault(str(pid), _empty_profile())
        for u in doc.units:
            sub(u.para)["words"] += u.words
        for u in metric_sentences(doc):
            sub(u.para)["sentences"] += 1
        ctx = Ctx(doc, merged, include_quotes=True)
        for kind, start, _, _ in triads(ctx):  # offsets into the reading view, ctx.full
            if kind == "list":
                sub(para_at(ctx.full, start))["triads"] += 1
            elif kind == "verbs":
                sub(para_at(ctx.full, start))["vtriads"] += 1
        for h in res.hits:
            sp = sub(para_at(doc, h.start))
            sp["codes"][h.code] = sp["codes"].get(h.code, 0) + 1
            if h.code in sp["phrases"] and h.key:
                bucket = sp["phrases"][h.code]
                bucket[h.key] = bucket.get(h.key, 0) + 1
        part = _empty_profile()
        for sp in paras.values():
            _add_profile(part, sp)
        part["paras"] = paras
        return part

    def habit_notes(self):
        """One line for each corpus file left out of the habits, saying why."""
        return [p["left_out"] for _, _, p in self.habit_parts() if p.get("left_out")]

    def count_mark(self, text):
        """The mark a word count of a corpus file with this text leaves when it cannot be stopped (see bound.Read)."""
        return self._habit_dir() / ("count-%s%s" % (_text_sha(text), _MARK))

    def habit_left_out(self):
        """{file: note} for the corpus files the last read of the habits left out, without reading any file.

        That is each file whose last read failed and has not been read well
        since (with the note of that failure) plus each file a fresh mark
        keeps out (see habit_parts).
        """
        base = self._habit_base()
        cdir = self._habit_dir()
        out = {}
        for e, text in self.corpus_texts():
            fkey = self._habit_key(base, text)
            killed = _bound().read_mark(cdir / (fkey + _MARK))
            if killed:
                out[e["file"]] = _killed_note("corpus file %s" % e["file"], killed)
                continue
            if (cdir / (fkey + ".json")).is_file():
                continue  # read well since
            n, note = _fails(cdir, _text_sha(text))
            if note:
                if n >= FAILS_FOR_HINT and FAIL_HINT not in note:
                    note += "; it failed %d times in a row: %s" % (n, FAIL_HINT)
                out[e["file"]] = note
        return out

    def habit_profile(self, leave_out=None, leave_para=None):
        """What the author's own confirmed corpus does, for corpus-aware severity.

        leave_out is a corpus file name or a piece of text. A file with that
        name, or whose text contains that text, is left out, so a measurement
        never judges a text by the habits of the text itself. leave_para is a
        (file, para) pair that leaves out one block of one file and keeps the
        rest of that file. Returns None when nothing is left.
        """
        probe = normalize_space(leave_out) if leave_out else None
        prof = _empty_profile()
        prof["files"] = 0
        for e, text, part in self.habit_parts():
            if part.get("left_out") or (probe and (e["file"] == leave_out or probe in normalize_space(text))):
                continue
            prof["files"] += 1
            _add_profile(prof, part)
            if leave_para and leave_para[0] == e["file"]:
                gone = part.get("paras", {}).get(str(leave_para[1]))
                if gone:
                    _add_profile(prof, gone, sign=-1)
        return prof if prof["words"] else None

    def compute_metrics(self, write=True):
        from . import metrics as M
        from .segment import segment
        sw = self.dials().get("rhythm", {}).get("short_words", 8)
        from .bound import run_read
        # Each file is segmented and measured inside one read, so a file that is slow either way is named.
        parts = [run_read("corpus file %s" % e["file"], lambda t: M.gather(segment(t), sw), text)
                 for e, text in self.corpus_texts()]
        values = M.finish(parts, sw)
        out = {"schema": SCHEMA_METRICS, "corpus_sha": self.corpus_sha(), "computed_at": now(),
               "n_files": len(parts), "short_words": sw, "metrics": values}
        if write:
            with Txn(self) as t:
                t.write(self.metrics_file, _json_bytes(out))
        return out

    def import_source(self, src_dir, register="general"):
        """Import a directory of the author's own material.

        The directory holds own-hand/*.md, pairs/<name>.machine.md beside
        <name>.own.md and flags-*.json files holding {"flags": [...], "stated_rules": [...]}.
        own-hand is read with every folder under it. A README.md is an index of a folder and no prose of
        the author, so it is skipped by name with a warning. Running it twice adds nothing the second time.
        """
        self._require()
        src_dir = Path(src_dir)
        if not src_dir.is_dir():
            raise PvError("no directory %s" % src_dir)
        report = {"corpus": 0, "pairs": 0, "flags": 0, "rules": 0, "skipped": 0, "warnings": []}
        with Txn(self) as t:
            own = src_dir / "own-hand"
            if own.is_dir():
                for p in sorted(own.rglob("*.md")):
                    rel = p.relative_to(own).as_posix()
                    if not p.is_file():
                        continue
                    if p.name.lower() == "readme.md":
                        report["warnings"].append("own-hand/%s is a README and was not imported; when it is the "
                                                  "author's prose, add it with pv corpus add" % rel)
                        continue
                    _, added = self.corpus_add(p, "own-hand", register, note="imported from own-hand/%s" % rel,
                                               txn=t)
                    report["corpus" if added else "skipped"] += 1
                    if added:
                        note = unread_html_note(p, "own-hand/%s" % rel)
                        if note:
                            report["warnings"].append(note)
            pdir = src_dir / "pairs"
            existing = {(i.get("source"), i.get("machine", i.get("text"))) for i in self.items()}
            if pdir.is_dir():
                for m in sorted(pdir.glob("*.machine.md")):
                    name = m.name[:-len(".machine.md")]
                    o = pdir / (name + ".own.md")
                    if not o.is_file():
                        report["warnings"].append("pairs/%s has no own side, skipped" % m.name)
                        continue
                    machine = read_utf8(m)
                    own_text = read_utf8(o)
                    source = "import:pairs/%s" % name
                    if (source, machine) in existing:
                        report["skipped"] += 1
                        # A store imported before from_pair existed gets the link now.
                        pid = next((p["id"] for p in self.pairs()
                                    if p.get("source") == source and p.get("machine") == machine), None)
                        if pid:
                            self.corpus_add(o, "own-rewrite", register, name="pair-%s.own.md" % name,
                                            note="own side of pair %s" % name, txn=t, from_pair=pid)
                        continue
                    item = self.teach_add(machine, rewrite=own_text, source=source, txn=t,
                                          capture=compute_capture(self, machine, mode="import"))
                    report["pairs"] += 1
                    _, added = self.corpus_add(o, "own-rewrite", register, name="pair-%s.own.md" % name,
                                               note="own side of pair %s" % name, txn=t, from_pair=item["id"])
                    report["corpus" if added else "skipped"] += 1
                for o in sorted(pdir.glob("*.own.md")):
                    if not (pdir / (o.name[:-len(".own.md")] + ".machine.md")).is_file():
                        report["warnings"].append("pairs/%s has no machine side, skipped" % o.name)
            for fpath in sorted(src_dir.glob("flags-*.json")):
                try:
                    data = json.loads(fpath.read_text(encoding="utf-8"))
                except ValueError as e:
                    raise PvError("%s is not valid JSON: %s" % (fpath.name, e))
                for n, fl in enumerate(data.get("flags", []), 1):
                    if not isinstance(fl, dict) or not str(fl.get("text", "")).strip():
                        report["warnings"].append("%s flag %d has no text, skipped" % (fpath.name, n))
                        continue
                    text = fl["text"]
                    rnd = fl.get("round")
                    source = "import:%s#%s" % (fpath.name, "round-%s" % rnd if rnd is not None else n)
                    if (source, text) in existing:
                        report["skipped"] += 1
                        continue
                    labels = fl.get("label") or []
                    labels = [labels] if isinstance(labels, str) else list(labels)
                    fid = str(fl.get("quote_fidelity") or "verbatim").lower()
                    fid = "paraphrased" if fid.startswith("paraphr") or fid in ("approx", "approximate",
                                                                                 "reconstructed") else "verbatim"
                    cap = compute_capture(self, text, mode="import")
                    self.teach_add(text, rewrite=fl.get("rewrite"), comment=fl.get("comment") or "",
                                   labels=labels, source=source, fidelity=fid, txn=t, capture=cap)
                    existing.add((source, text))
                    report["pairs" if fl.get("rewrite") else "flags"] += 1
                have = {r.get("statement") for r in self.rules()}
                for sr in data.get("stated_rules", []):
                    r = stated_rule(sr)
                    if r is None:
                        continue
                    if r["statement"] in have:
                        report["skipped"] += 1
                        continue
                    self.rule_add(r, txn=t)
                    have.add(r["statement"])
                    report["rules"] += 1
        return report


def unread_html_note(path, label):
    """One line when a corpus sample holds words inside HTML blocks, which pv does not read, else None."""
    from . import piece
    try:
        found = piece.Draft(path).html_text()
    except (PvError, OSError, ValueError):
        return None
    if not found:
        return None
    words = sum(n for _, n in found)
    return ("%s holds %d word%s inside %d HTML block%s (the first on line %d). pv does not read text inside HTML, "
            "so those words add nothing to the voice. Write those lines as markdown and add the file again"
            % (label, words, "" if words == 1 else "s", len(found), "" if len(found) == 1 else "s", found[0][0]))


def stated_rule(sr):
    if isinstance(sr, str):
        text = sr.strip()
        if not text:
            return None
        title = " ".join(text.split()[:8])
        return {"title": title, "statement": text, "kind": "prefer", "severity": "candidate",
                "scope": "sentence", "patterns": [], "detector": None, "origin": "author"}
    if isinstance(sr, dict) and (sr.get("statement") or sr.get("text") or sr.get("rule")):
        text = sr.get("statement") or sr.get("text") or sr.get("rule")
        r = stated_rule(text)
        for k in ("title", "kind", "severity", "scope", "patterns", "detector", "examples_bad", "examples_good"):
            if sr.get(k) is not None:
                r[k] = sr[k]
        return r
    return None


def primary_label(item):
    labels = item.get("labels") or []
    return labels[0] if labels else NO_LABEL


def normalize_rule(rule):
    r = {"id": rule.get("id"), "title": rule.get("title", ""), "statement": rule.get("statement", ""),
         "kind": rule.get("kind") or "ban", "severity": rule.get("severity") or "warn",
         "scope": rule.get("scope") or "sentence", "patterns": list(rule.get("patterns") or []),
         "detector": rule.get("detector"), "examples_bad": list(rule.get("examples_bad") or []),
         "examples_good": list(rule.get("examples_good") or []), "origin": rule.get("origin") or "author",
         "date": rule.get("date") or today()}
    if not r["id"]:
        r.pop("id")
    return r


def validate_rule(r, seen_ids):
    errs = []
    if not isinstance(r, dict):
        return ["rules.json entries must be objects"]
    rid = r.get("id")
    where = "rule %s" % rid
    if not isinstance(rid, str) or not RE_RULE_ID.fullmatch(rid):
        errs.append("%s id must look like r-some-name" % where)
    elif rid in seen_ids:
        errs.append("%s repeats an id" % where)
    for k in ("title", "statement"):
        if not isinstance(r.get(k), str) or not r.get(k).strip():
            errs.append("%s %s must be a non-empty string" % (where, k))
    if r.get("kind") not in RULE_KINDS:
        errs.append("%s kind must be one of %s" % (where, ", ".join(RULE_KINDS)))
    if r.get("severity") not in SEVERITIES:
        errs.append("%s severity must be one of %s" % (where, ", ".join(SEVERITIES)))
    if r.get("scope") not in SCOPES:
        errs.append("%s scope must be one of %s" % (where, ", ".join(SCOPES)))
    if r.get("origin") not in ORIGINS:
        errs.append("%s origin must be one of %s" % (where, ", ".join(ORIGINS)))
    det = r.get("detector")
    if det is not None and det not in detect.CODES:
        errs.append("%s detector %s is not a built-in code" % (where, det))
    if det in ("F-DASH", "F-ATTR") and r.get("severity") != "block":
        errs.append("%s cannot set %s below block" % (where, det))
    pats = r.get("patterns")
    if not isinstance(pats, list):
        errs.append("%s patterns must be a list" % where)
    else:
        for p in pats:
            if not isinstance(p, dict) or not isinstance(p.get("regex"), str):
                errs.append("%s pattern needs a regex string" % where)
                continue
            flags = p.get("flags") or ""
            if not isinstance(flags, str) or not set(flags) <= set("imsx"):
                errs.append("%s pattern flags may only use i, m, s and x" % where)
            try:
                re.compile(p["regex"])
            except (re.error, OverflowError, RecursionError, ValueError) as e:
                errs.append("%s pattern %r does not compile: %s" % (where, p["regex"], e))
            else:
                if re.fullmatch(p["regex"], "") is not None:
                    errs.append("%s pattern %r matches empty text" % (where, p["regex"]))
    for k in ("examples_bad", "examples_good"):
        if not isinstance(r.get(k, []), list) or not all(isinstance(x, str) for x in r.get(k, [])):
            errs.append("%s %s must be a list of strings" % (where, k))
    if not isinstance(r.get("date", ""), str):
        errs.append("%s date must be a string" % where)
    return errs


def validate_item(it, prefix, required, rule_ids, where):
    errs = []
    if not isinstance(it, dict):
        return [where + " must be an object"]
    if not RE_ITEM_ID[prefix].fullmatch(str(it.get("id", ""))):
        errs.append(where + " id must look like %s0001" % prefix)
    for k in required:
        if not isinstance(it.get(k), str) or not it[k].strip():
            errs.append(where + " %s must be non-empty text" % k)
    for k in ("labels", "rule_ids"):
        if not isinstance(it.get(k), list) or not all(isinstance(x, str) for x in it.get(k, [])):
            errs.append(where + " %s must be a list of strings" % k)
    for rid in it.get("rule_ids") or []:
        if rid not in rule_ids:
            errs.append(where + " refers to unknown rule %s" % rid)
    for k in ("source", "date"):
        if not isinstance(it.get(k), str):
            errs.append(where + " %s must be a string" % k)
    if it.get("split") not in SPLITS:
        errs.append(where + " split must be dev or heldout")
    if prefix == "p" and not isinstance(it.get("why", ""), str):
        errs.append(where + " why must be a string")
    if prefix == "f":
        if it.get("fidelity") not in FIDELITY:
            errs.append(where + " fidelity must be verbatim or paraphrased")
        if not isinstance(it.get("comment", ""), str):
            errs.append(where + " comment must be a string")
    cap = it.get("capture")
    if not isinstance(cap, dict):
        errs.append(where + " capture must be an object")
    else:
        if not isinstance(cap.get("at"), str):
            errs.append(where + " capture.at must be a timestamp string")
        for k in ("check_caught", "audit_seen", "audit_caught"):
            if not isinstance(cap.get(k), bool):
                errs.append(where + " capture.%s must be true or false" % k)
        if not isinstance(cap.get("check_codes"), list):
            errs.append(where + " capture.check_codes must be a list")
    return errs


SEVERITY_DIALS = [("floor", "long_dash"), ("floor", "attribution"), ("floor", "comma_before_and"),
                  ("floor", "and_negation"), ("floor", "colon_as_dash"), ("rhythm", "short_single"),
                  ("lexicon", "machine_words"), ("lexicon", "signposts")]
# Upper bounds the fact map gate relies on. The gate applies the same caps on its own.
DIAL_CAPS = {("facts", "connective_max_share"): 0.25, ("facts", "connective_max_run"): 2,
             ("piece", "max_quoted_share"): 0.5}
# Why a capped dial stops where it does, for the error that refuses a value above its cap.
DIAL_CAP_WHY = {("piece", "max_quoted_share"): "above that the piece is mostly other people's words"}
NUMBER_DIALS = [("rhythm", k) for k in ("short_words", "short_run_warn", "short_run_block",
                                        "split_candidate_words", "uniform_min_sentences", "uniform_stdev",
                                        "one_line_paragraph_words", "so_chain")] + \
               [("contrast", "rather_than_per_1000"), ("contrast", "instead_of_per_1000"),
                ("facts", "connective_max_share"), ("facts", "connective_max_run"), ("external", "timeout_s"),
                ("piece", "max_quoted_share")]


def validate_severity_map(sev):
    """Errors in dials.severity, the map from a detector code to the severity it reports at."""
    from .detect import CODES, LOCKED_BLOCK, OVERRIDE_SEVERITIES
    if not isinstance(sev, dict):
        return ["dial severity must be an object that maps a code to a severity"]
    errs = []
    for code, val in sev.items():
        if code not in CODES:
            errs.append("dial severity.%s names no detector code" % code)
        elif val not in OVERRIDE_SEVERITIES:
            errs.append("dial severity.%s must be one of %s" % (code, ", ".join(OVERRIDE_SEVERITIES)))
        elif code in LOCKED_BLOCK and val != "block":
            errs.append("dial severity.%s cannot be set below block" % code)
    return errs


def validate_dials(merged, raw=None):
    errs, warns = [], []
    from .check import default_dials
    defaults = default_dials()
    if raw:
        for k, v in raw.items():
            if k == "schema":
                continue
            if k not in defaults:
                warns.append("dials.json has unknown section %s" % k)
            elif isinstance(v, dict) and k != "severity":
                for kk in v:
                    if kk not in defaults[k]:
                        warns.append("dials.json has unknown key %s.%s" % (k, kk))
    for sec, key in SEVERITY_DIALS:
        val = merged.get(sec, {}).get(key)
        if val not in DIAL_SEVERITIES:
            errs.append("dial %s.%s must be one of %s" % (sec, key, ", ".join(DIAL_SEVERITIES)))
    for key in ("long_dash", "attribution"):
        if merged.get("floor", {}).get(key) != "block":
            errs.append("dial floor.%s cannot be set below block" % key)
    fl = merged.get("floor", {})
    if fl.get("spelling") not in (None, "us", "uk"):
        errs.append("dial floor.spelling must be null, us or uk")
    if fl.get("numerals") not in ("off", "digits", "words-under-ten"):
        errs.append("dial floor.numerals must be off, digits or words-under-ten")
    if not isinstance(fl.get("banned_phrases"), list) or not all(isinstance(x, str) for x in fl.get("banned_phrases", [])):
        errs.append("dial floor.banned_phrases must be a list of strings")
    own = merged.get("lexicon", {}).get("own_phrases", [])
    if not isinstance(own, list) or not all(isinstance(x, str) and x.strip() for x in own):
        errs.append("dial lexicon.own_phrases must be a list of phrases, each as pv check prints it")
    for key in ("prose_ext", "exempt_globs"):
        if not isinstance(fl.get(key), list):
            errs.append("dial floor.%s must be a list" % key)
    for key in ("code_comments", "commit_messages"):
        if not isinstance(fl.get(key), bool):
            errs.append("dial floor.%s must be true or false" % key)
    for sec, key in NUMBER_DIALS:
        val = merged.get(sec, {}).get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
            errs.append("dial %s.%s must be a finite number of zero or more" % (sec, key))
        elif (sec, key) in DIAL_CAPS and val > DIAL_CAPS[(sec, key)]:
            errs.append("dial %s.%s must be at most %s; %s" % (
                sec, key, DIAL_CAPS[(sec, key)],
                DIAL_CAP_WHY.get((sec, key), "above that connective units could carry the piece")))
    if not isinstance(merged.get("contrast", {}).get("candidates"), bool):
        errs.append("dial contrast.candidates must be true or false")
    pn = merged.get("personification", {}).get("person_nouns")
    if not isinstance(pn, list) or not all(isinstance(x, str) and x.strip() for x in pn):
        errs.append("dial personification.person_nouns must be a list of words")
    errs.extend(validate_severity_map(merged.get("severity", {})))
    secs = merged.get("limits", {}).get("check_seconds")
    lo, hi = LIMIT_SECONDS
    if isinstance(secs, bool) or not isinstance(secs, (int, float)) or not lo <= secs <= hi:
        errs.append("dial limits.check_seconds must be a number from %d to %d" % (lo, hi))
    secs = merged.get("limits", {}).get("command_seconds")
    lo, hi = COMMAND_LIMIT_SECONDS
    if isinstance(secs, bool) or not isinstance(secs, (int, float)) or not lo <= secs <= hi:
        errs.append("dial limits.command_seconds must be a number from %d to %d" % (lo, hi))
    ext = merged.get("external", {})
    if not isinstance(ext.get("enabled"), bool):
        errs.append("dial external.enabled must be true or false")
    if not isinstance(ext.get("command"), list) or not all(isinstance(x, str) for x in ext.get("command", [])):
        errs.append("dial external.command must be a list of strings")
    return errs, warns
