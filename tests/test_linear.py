"""Every pattern the checker runs stays linear on inputs built from the pattern itself.

The audit collects every compiled pattern reachable from the library
modules (module globals and the containers they hold), the lexicon, the
shipped voice rules, the banned-phrase builder and the span finder. For
each one regex_gen builds inputs from the pattern's own parse tree: samples
it matches and near misses, each repeated to 20,000 characters, plus the
body of every repeat repeated on its own, once per branch (see regex_gen). A
pattern fails when search and finditer take more than LIMIT seconds of CPU
on any input. Each input also runs under a hard wall-clock limit in a
worker process, so an exponential pattern fails the test in seconds instead
of hanging it.

Sampling can never prove a backtracking engine linear. pv does not depend
on this test for that; every read a pv command makes runs under a time
limit (see bound). This test keeps the patterns from getting worse.
"""

import ast
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

import regex_gen
from helpers import ROOT, slack

from plainvoice import bound, check, cli, detect, evalx, metrics, segment, voice
from plainvoice.check import default_rules

LIMIT = 0.25
HARD = 5.0  # wall seconds one input may take before its worker is killed
MODULES = (segment, detect, metrics, check, voice, evalx, cli, bound)

# Code that compiles a pattern at run time, keyed by file, qualified function name and the line of the
# call counted from the function's def line. Each entry says why it is safe.
DYNAMIC_OK = {
    # A lexicon entry with its word boundaries. Every compiled lexicon pattern is audited.
    ("detect.py", "_wb", 2): "lexicon entry",
    # A machine entry of the lexicon, compiled when a draft first needs it and audited through
    # load_lexicon().machine.
    ("detect.py", "Lexicon.machine_rx", 4): "machine entry",
    # The signpost alternation, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 16): "signposts",
    # The animate-verb alternation, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 19): "animate verbs",
    # Animate verbs after an auxiliary, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 22): "animate verbs after an auxiliary",
    # One pattern per verdict word, audited through load_lexicon().
    ("detect.py", "Lexicon.__init__", 29): "verdicts",
    # One escaped literal searched without case, which reads the text once.
    ("detect.py", "_copies", 11): "literal copies",
    ("detect.py", "has_any", 4): "literal presence",
    # One escaped phrase of floor.banned_phrases, audited with sample phrases.
    ("detect.py", "banned_pattern", 5): "banned phrase",
    # A voice rule pattern, compiled exactly as the author wrote it. The shipped ones are audited; an
    # author's own run under check_text_bounded.
    ("detect.py", "rule_pattern", 8): "voice rule",
    # Escaped words joined by RE_FIND_SEP, audited with a sample.
    ("segment.py", "find_span", 13): "span finder",
    # Compiles an author's pattern only to report whether it compiles.
    ("voice.py", "validate_rule", 38): "rule validation",
    # Checks that an author's pattern does not match empty text, which is one match on "".
    ("voice.py", "validate_rule", 42): "rule validation, empty match",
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
    lex = detect.load_lexicon()
    for v in vars(lex).values():
        _walk(v, found)
    found.extend(rx for rx, _ in lex.machine)  # compiled on demand, so not among the attributes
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


WORKER = Path(__file__).resolve().with_name("regex_worker.py")


def _feed(stream, text):
    try:
        stream.write(text)
        stream.close()
    except (OSError, ValueError):
        pass  # the worker was killed


def _read_lines(slot, stream, q):
    """Pass a worker's lines on, noting in slot when each input starts and ends as the line arrives."""
    for line in iter(stream.readline, ""):
        line = line.rstrip("\n")
        if line.startswith("start "):
            slot[2], slot[3] = int(line[6:]), time.monotonic()
        elif line == "ok" or line.startswith("end "):
            slot[2] = None
        else:
            q.put((slot, line))
    q.put((slot, None))


def audit(patterns, workers, hard=HARD):
    """Messages for the patterns that are slow or hang, with the input that showed it.

    Each worker is a fresh interpreter (tests/regex_worker.py), so the audit
    runs the same way on every platform. A worker that spends more than hard
    wall seconds on one input is killed and its remaining patterns go to a
    new worker.
    """
    pats = list(patterns)
    queues = [list(range(len(pats)))[k::workers] for k in range(workers)]
    q = queue.Queue()
    running = []  # one slot per worker: [process, indexes left, index in progress, started]
    slow = []

    def spawn(indexes_left):
        proc = subprocess.Popen([sys.executable, str(WORKER), str(LIMIT)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                cwd=str(WORKER.parent))
        slot = [proc, indexes_left, None, 0.0]
        running.append(slot)
        threading.Thread(target=_read_lines, args=(slot, proc.stdout, q), daemon=True).start()
        jobs = "".join(json.dumps([i, pats[i].pattern, pats[i].flags]) + "\n" for i in indexes_left)
        # Written from a thread, since the worker takes its patterns only as fast as it audits them.
        threading.Thread(target=_feed, args=(proc.stdin, jobs), daemon=True).start()

    for k in range(workers):
        if queues[k]:
            spawn(queues[k])
    while running:
        try:
            slot, line = q.get(timeout=0.2)
        except queue.Empty:
            slot, line = None, None
        if slot is not None and slot in running:
            if line is None:
                slot[0].wait()
                slot[0].stdout.close()
                running.remove(slot)
            elif line.startswith("slow "):
                i, msg = line[5:].split("\t", 1)
                slow.append("%s: %s" % (msg, pats[int(i)].pattern[:120]))
        now = time.monotonic()
        for slot in list(running):
            proc, indexes_left, i, started = slot
            if i is not None and now - started > hard:
                proc.kill()
                proc.wait()
                proc.stdout.close()
                running.remove(slot)
                slow.append("killed after %.0fs on one input: %s" % (hard, pats[i].pattern[:120]))
                rest = indexes_left[indexes_left.index(i) + 1:]
                if rest:
                    spawn(rest)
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


class RegexAudit(unittest.TestCase):
    def test_every_pattern_is_linear_on_inputs_built_from_it(self):
        pats = collect_patterns()
        self.assertGreater(len(pats), 400)
        workers = max(1, min(8, (os.cpu_count() or 2) - 1))
        slow = audit(pats, workers)
        self.assertEqual(slow, [], "\n".join(slow))

    def test_the_generator_builds_inputs_for_every_pattern(self):
        empty = [p.pattern[:80] for p in collect_patterns() if next(regex_gen.pumped(p), None) is None]
        self.assertEqual(empty, [])

    def test_the_audit_catches_quadratic_and_exponential_patterns(self):
        ten = "alpha|beta|gamma|delta|epsilon|zeta|eta|theta|iota|kappa"
        planted = [
            re.compile(r"[ \t]*,"),
            re.compile(r"^(?:<b(?:\s[^<>]*)?/?>)+$"),
            # An exponential branch buried among ten words, then one behind sixteen letters.
            re.compile(r"(?:" + ten + r"|(?:q\w?)+!)"),
            re.compile(r"(?:" + "|".join("abcdefghijklmnop") + r"|(?:z|zz)+$)"),
            re.compile(r"\bok\b"),
        ]
        room = slack()
        started = time.monotonic()
        slow = audit(planted, 5, hard=2.0)
        self.assertLess(time.monotonic() - started, 30 + 5 * room)
        self.assertEqual(len(slow), 4, slow)
        for part in ("[ \\t]*,", "<b", "(?:q\\w?)+!", "(?:z|zz)+$"):
            self.assertTrue(any(part in s for s in slow), (part, slow))

    def test_each_branch_of_a_repeat_is_driven_on_its_own(self):
        rx = re.compile(r"(?:" + "|".join("abcdefghijklmnop") + r"|(?:z|zz)+$)")
        texts = [t for _, t in regex_gen.bodies(rx)]
        self.assertTrue(any(t.startswith("zzzzzzzz") and t.endswith(regex_gen.TAIL) for t in texts))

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
