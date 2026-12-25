"""Every pattern the checker runs stays linear, whoever adds it.

The audit collects every compiled pattern reachable from the segment,
detect and metrics modules (module globals and the containers they hold),
the lexicon, the shipped voice rules, the banned-phrase builder and the
span finder. It runs each one against a battery of repeated inputs and fails
any that takes more than LIMIT seconds on any of them. A second test makes
sure no pattern hides from the audit inside a function body.
"""

import ast
import gc
import multiprocessing
import os
import re
import time
import unittest

from helpers import ROOT

from plainvoice import detect, metrics, segment
from plainvoice.check import default_rules

LIMIT = 0.25
SIZE = 20000
ATOMS = [" ", "\t", "\u00a0", "\n", "a", "A", "-", "\u2014", ",", ":", "(", "[", "`", "|", ">", "*", "_", '"',
         "'", "!", "\u200b", "\u6f22", "a ", "a, ", "a: ", ". ", "x. ", "not "]

# Functions allowed to compile a pattern at run time, each with the reason it is safe.
DYNAMIC_OK = {
    ("detect.py", "_wb"): "lexicon entries; the audit runs every compiled lexicon pattern",
    ("detect.py", "__init__"): "the Lexicon's own patterns; audited through load_lexicon()",
    ("detect.py", "banned_pattern"): "one escaped phrase; audited with sample phrases",
    ("detect.py", "rule_pattern"): "voice rule patterns; the shipped ones are audited",
    ("segment.py", "find_span"): "escaped words joined by RE_FIND_SEP; audited with a sample",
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
    for mod in (segment, detect, metrics):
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


def battery():
    for atom in ATOMS:
        body = (atom * (SIZE // len(atom) + 1))[:SIZE]
        for name, text in (("alone", body), ("x first", "x" + body), ("x last", body + "x"),
                           ("x both", "x" + body + "x")):
            yield "%r %s" % (atom, name), text


def _cost(p, text):
    """CPU seconds for search, then finditer over every match.

    When search finds nothing, finditer would repeat the very same scan and
    find nothing too, so it is skipped.
    """
    clock = time.process_time
    t = clock()
    if p.search(text) is not None:
        for _ in p.finditer(text):
            pass
    return clock() - t


_PATS = []
_INPUTS = []


def _audit(indexes):
    """The patterns among indexes that are slow on some input, as messages."""
    gc.disable()
    slow = []
    for i in indexes:
        p = _PATS[i]
        for name, text in _INPUTS:
            took = _cost(p, text)
            if took > LIMIT:
                # A busy machine gets two more tries; the fastest counts.
                took = min(took, _cost(p, text), _cost(p, text))
            if took > LIMIT:
                slow.append("%.2fs on %s: %s" % (took, name, p.pattern[:120]))
                break
    return slow


class RegexAudit(unittest.TestCase):
    def test_every_pattern_is_linear_on_the_battery(self):
        _PATS[:] = collect_patterns()
        _INPUTS[:] = list(battery())
        self.assertGreater(len(_PATS), 400)
        workers = max(1, min(8, (os.cpu_count() or 2) - 1))
        try:
            ctx = multiprocessing.get_context("fork")
        except ValueError:
            ctx = None
        if ctx is None or workers == 1:
            slow = _audit(range(len(_PATS)))
        else:
            parts = [list(range(k, len(_PATS), workers)) for k in range(workers)]
            with ctx.Pool(workers) as pool:
                slow = [msg for part in pool.map(_audit, parts) for msg in part]
        self.assertEqual(slow, [], "\n".join(slow))

    def test_no_pattern_is_compiled_inside_a_function(self):
        funcs = {"compile", "search", "match", "fullmatch", "finditer", "findall", "sub", "subn", "split"}
        bad = []
        for name in ("segment.py", "detect.py", "metrics.py"):
            path = ROOT / "lib" / "plainvoice" / name
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(fn):
                    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr in funcs and isinstance(node.func.value, ast.Name)
                            and node.func.value.id == "re"):
                        continue
                    literal = bool(node.args) and isinstance(node.args[0], ast.Constant)
                    if literal or (name, fn.name) not in DYNAMIC_OK:
                        bad.append("%s:%d in %s" % (name, node.lineno, fn.name))
        self.assertEqual(bad, [], "move these patterns to module level, where the audit finds them")


if __name__ == "__main__":
    unittest.main()
