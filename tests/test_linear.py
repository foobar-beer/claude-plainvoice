"""Every pattern the checker runs stays linear on inputs built from the pattern itself.

The audit collects every compiled pattern reachable from the library
modules (module globals and the containers they hold), the lexicon, the
shipped voice rules, the banned-phrase builder and the span finder. For
each one regex_gen builds inputs from the pattern's own parse tree: samples
it matches and near misses, each repeated to 20,000 characters. A pattern
fails when search and finditer take more than LIMIT seconds of CPU on any
input. Each input also runs under a hard wall-clock limit in a worker
process, so an exponential pattern fails the test in seconds instead of
hanging it.

Sampling can never prove a backtracking engine linear. pv check does not
depend on this test for that; it runs every read under a time bound (see
check.check_text_bounded). This test keeps the patterns from getting worse.
"""

import ast
import gc
import mmap
import os
import re
import select
import signal
import struct
import time
import unittest

import regex_gen
import timing
from helpers import ROOT

from plainvoice import check, cli, detect, evalx, metrics, segment, voice
from plainvoice.check import default_rules

LIMIT = 0.25
HARD = 5.0  # wall seconds one input may take before its worker is killed
MODULES = (segment, detect, metrics, check, voice, evalx, cli)

# Code that compiles a pattern at run time, keyed by file, qualified function name and the line of the
# call counted from the function's def line. Each entry says why it is safe.
DYNAMIC_OK = {
    # A lexicon entry anchored at the start of a unit. Every compiled lexicon pattern is audited.
    ("detect.py", "_wb", 3): "lexicon entry, anchored",
    # A lexicon entry anywhere in a unit, audited the same way.
    ("detect.py", "_wb", 4): "lexicon entry",
    # The signpost alternation, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 9): "signposts",
    # The animate-verb alternation, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 12): "animate verbs",
    # Animate verbs after an auxiliary, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 15): "animate verbs after an auxiliary",
    # One pattern per verdict word, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 22): "verdicts",
    # One escaped phrase of floor.banned_phrases, audited with sample phrases.
    ("detect.py", "banned_pattern", 5): "banned phrase",
    # A voice rule pattern. The shipped ones are audited; an author's own run under check_text_bounded.
    ("detect.py", "rule_pattern", 8): "voice rule",
    # Escaped words joined by RE_FIND_SEP, audited with a sample.
    ("segment.py", "find_span", 13): "span finder",
    # Compiles an author's pattern only to report whether it compiles.
    ("voice.py", "validate_rule", 37): "rule validation",
    # Checks that an author's pattern does not match empty text, which is one match on "".
    ("voice.py", "validate_rule", 41): "rule validation, empty match",
}


def _walk(obj, out, depth=0):
    if isinstance(obj, re.Pattern):
        out.append(obj)
    elif depth < 3 and isinstance(obj, (list, tuple, set, frozenset)):
        for x in obj:
            _walk(x, out, depth + 1)
    elif depth < 3 and isinstance(obj, dict):
        for x in obj.values():
            _walk(x, out, depth + 1)


def collect_patterns():
    found = []
    for mod in MODULES:
        for v in vars(mod).values():
            _walk(v, found)
    for v in vars(detect.load_lexicon()).values():
        _walk(v, found)
    for r in default_rules():
        for p in r.get("patterns") or []:
            rx = detect.rule_pattern(p)
            if rx is not None:
                found.append(rx)
    for phrase in ("going forward", "synergy", "at the end of the day"):
        found.append(detect.banned_pattern(phrase))
    found.append(re.compile(segment.RE_FIND_SEP.join(re.escape(w) for w in ("the", "parser", "reads"))))
    out, seen = [], set()
    for p in found:
        if id(p) not in seen:
            seen.add(id(p))
            out.append(p)
    return out


def _cost(p, text):
    """CPU seconds for search, then finditer over every match.

    When search finds nothing, finditer would repeat the same scan and find
    nothing too, so it is skipped.
    """
    clock = time.process_time
    t = clock()
    if p.search(text) is not None:
        for _ in p.finditer(text):
            pass
    return clock() - t


_PATS = []
_SLOT = struct.Struct("dq")  # the start time of the current input and the pattern it belongs to


def _worker(fd, slot, indexes_left):
    """Audit the patterns at the indexes in indexes_left, reporting each slow one on fd. Never returns."""
    try:
        gc.disable()
        for i in indexes_left:
            p = _PATS[i]
            for name, text in regex_gen.pumped(p):
                _SLOT.pack_into(slot[0], slot[1], time.monotonic(), i)
                took = _cost(p, text)
                if took > LIMIT:
                    # A busy machine gets two more tries; the fastest counts.
                    took = min(took, _cost(p, text), _cost(p, text))
                if took > LIMIT:
                    os.write(fd, ("%d\t%.2fs on %s\n" % (i, took, name)).encode("utf-8", "replace"))
                    break
            _SLOT.pack_into(slot[0], slot[1], 0.0, i)
        os.write(fd, b"done\n")
    finally:
        os._exit(0)


def audit(indexes, workers, hard=HARD):
    """Messages for the patterns among indexes that are slow or hang, with the input that showed it."""
    shared = mmap.mmap(-1, _SLOT.size * workers)
    queues = [list(indexes[k::workers]) for k in range(workers)]
    running = {}
    slow = []

    def spawn(k, indexes_left):
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r)
            _worker(w, (shared, k * _SLOT.size), indexes_left)
        os.close(w)
        running[k] = (pid, r, indexes_left, b"")

    for k in range(workers):
        if queues[k]:
            spawn(k, queues[k])
    while running:
        fds = {v[1]: k for k, v in running.items()}
        ready, _, _ = select.select(list(fds), [], [], 0.2)
        for fd in ready:
            k = fds[fd]
            pid, r, indexes_left, buf = running[k]
            chunk = os.read(r, 65536)
            buf += chunk
            *lines, buf = buf.split(b"\n")
            running[k] = (pid, r, indexes_left, buf)
            for line in lines:
                if line and line != b"done":
                    i, msg = line.decode("utf-8").split("\t", 1)
                    slow.append("%s: %s" % (msg, _PATS[int(i)].pattern[:120]))
            if not chunk:
                os.waitpid(pid, 0)
                os.close(r)
                del running[k]
        now = time.monotonic()
        for k, (pid, r, indexes_left, buf) in list(running.items()):
            started, i = _SLOT.unpack_from(shared, k * _SLOT.size)
            if started and now - started > hard:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                os.close(r)
                del running[k]
                slow.append("killed after %.0fs on one input: %s" % (hard, _PATS[i].pattern[:120]))
                rest = indexes_left[indexes_left.index(i) + 1:]
                _SLOT.pack_into(shared, k * _SLOT.size, 0.0, -1)
                if rest:
                    spawn(k, rest)
    shared.close()
    return slow


def _qualified_defs(tree):
    """(qualified name, def node) for every function in a module tree."""
    out = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((prefix + child.name, child))
                visit(child, prefix + child.name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + ".")
    visit(tree, "")
    return out


@unittest.skipUnless(hasattr(os, "fork"), "the audit forks its workers")
class RegexAudit(unittest.TestCase):
    def test_every_pattern_is_linear_on_inputs_built_from_it(self):
        _PATS[:] = collect_patterns()
        self.assertGreater(len(_PATS), 400)
        workers = max(1, min(8, (os.cpu_count() or 2) - 1))
        slow = audit(list(range(len(_PATS))), workers)
        self.assertEqual(slow, [], "\n".join(slow))

    def test_the_generator_builds_inputs_for_every_pattern(self):
        empty = [p.pattern[:80] for p in collect_patterns() if next(regex_gen.pumped(p), None) is None]
        self.assertEqual(empty, [])

    def test_the_audit_catches_a_quadratic_and_an_exponential_pattern(self):
        _PATS[:] = [re.compile(r"[ \t]*,"), re.compile(r"^(?:<b(?:\s[^<>]*)?/?>)+$"), re.compile(r"\bok\b")]
        started = time.monotonic()
        slow = audit([0, 1, 2], 3, hard=2.0)
        self.assertLess(time.monotonic() - started, timing.deadline(30))
        self.assertEqual(len(slow), 2, slow)
        self.assertTrue(any("[ \\t]*," in s for s in slow))
        self.assertTrue(any("<b" in s for s in slow))

    def test_no_pattern_is_compiled_inside_a_function(self):
        funcs = {"compile", "search", "match", "fullmatch", "finditer", "findall", "sub", "subn", "split"}
        bad, used = [], set()
        for mod in MODULES:
            name = os.path.basename(mod.__file__)
            tree = ast.parse((ROOT / "lib" / "plainvoice" / name).read_text(encoding="utf-8"))
            for qual, fn in _qualified_defs(tree):
                for node in ast.walk(fn):
                    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr in funcs and isinstance(node.func.value, ast.Name)
                            and node.func.value.id == "re"):
                        continue
                    if any(node in ast.walk(inner) for q, inner in _qualified_defs(fn) if inner is not fn):
                        continue  # reported under the inner function
                    key = (name, qual, node.lineno - fn.lineno)
                    literal = bool(node.args) and isinstance(node.args[0], ast.Constant)
                    if literal or key not in DYNAMIC_OK:
                        bad.append("%s:%d in %s (key %r)" % (name, node.lineno, qual, key))
                    else:
                        used.add(key)
        self.assertEqual(bad, [], "move these patterns to module level, where the audit finds them")
        self.assertEqual(sorted(set(DYNAMIC_OK) - used), [], "allowlist entries that match no call")


if __name__ == "__main__":
    unittest.main()
