"""Inputs built from a pattern's own parse tree, for the regex audit in test_linear.

sample(pattern, rnd) walks the tree that the re module parses a pattern
into and returns a string the pattern is meant to match. Lookarounds and
anchors produce nothing, so a sample is close to a match rather than
always one. That is enough here, because the audit cares about how long the
engine spends on text shaped like the pattern, matched or nearly matched.

pumped(pattern) turns a few samples into the audit's inputs. Each sample
and each near miss (cut short, last character changed, first character
dropped) is repeated to SIZE characters with every one of SEPARATORS
between the copies, with and without a tail that matches nothing.

bodies(pattern) drives each repeat on its own, wherever it is buried. For
every repeat it builds the text that reaches it (taking the branches that
lead there), then the repeat's own body over and over, once for each branch
of the alternations inside the body and as little and as much of it as the
body allows, then a tail: nothing, a character no pattern matches, or what
the pattern wants after the repeat. Alternation in a repeat body is where a
backtracking engine goes exponential. A random sample of a pattern with
many branches rarely lands on the one that does.
"""

import random
import zlib

try:  # Python 3.11 and later
    from re import _constants as C
    from re import _parser as P
except ImportError:  # Python 3.10
    import sre_constants as C
    import sre_parse as P

SIZE = 20000
SAMPLES = 4
SEPARATORS = ("", " ", ", ", "\n", " - ")
TAIL = "\x07"  # a bell matches no pattern the checker has

POOL = (" \t\n\u00a0aeinostAEZqxz019_.,;:!?-'\"()[]{}<>/\\|*#`~@&%^+=$\u2014\u2013\u2026\u2018\u2019"
        "\u201c\u201d\u200b\u00ad\u2060\ue000\ue001\u6f22\u3042\u00e9\u00df")


def _cat(cat, ch):
    name = str(cat)
    neg = "NOT_" in name
    if "DIGIT" in name:
        ok = ch.isdecimal()
    elif "SPACE" in name:
        ok = ch.isspace()
    elif "LINEBREAK" in name:
        ok = ch == "\n"
    else:
        ok = ch.isalnum() or ch == "_"
    return ok != neg


def _in_set(items, ch):
    neg = False
    hit = False
    for op, av in items:
        if op is C.NEGATE:
            neg = True
        elif op is C.LITERAL:
            hit = hit or ord(ch) == av
        elif op is C.RANGE:
            hit = hit or av[0] <= ord(ch) <= av[1]
        elif op is C.CATEGORY:
            hit = hit or _cat(av, ch)
    return hit != neg


def _pick_in(items, rnd):
    fits = [c for c in POOL if _in_set(items, c)]
    if fits:
        return rnd.choice(fits)
    for op, av in items:
        if op is C.LITERAL:
            return chr(av)
        if op is C.RANGE:
            return chr(rnd.randint(av[0], av[1]))
    return "a"


def _count(lo, hi, rnd, mode):
    hi = lo + 6 if hi == C.MAXREPEAT else min(hi, lo + 6)
    if mode == "most":
        return min(hi, lo + 3) if hi > lo else lo
    if mode == "least":
        return lo
    return rnd.choice(sorted({lo, min(lo + 1, hi), min(lo + 2, hi), hi}))


REPEATS = (C.MAX_REPEAT, C.MIN_REPEAT)
MARK = "\x00"  # stands for the repeat that bodies() pumps
MAX_BRANCHES = 12


def _is_repeat(op):
    return op in REPEATS or str(op) == "POSSESSIVE_REPEAT"


def _children(op, av):
    """The subtrees under one node."""
    if _is_repeat(op):
        return [av[2]]
    if op is C.BRANCH:
        return list(av[1])
    if op is C.SUBPATTERN:
        return [av[3]]
    if str(op) == "ATOMIC_GROUP":
        return [av]
    if op in (C.ASSERT, C.ASSERT_NOT):
        return [av[1]]
    if op is C.GROUPREF_EXISTS:
        return [t for t in av[1:] if t is not None]
    return []


def _repeats(tree, out):
    for op, av in tree:
        if _is_repeat(op) and av[1] > 1:
            out.append(av[2])
        for sub in _children(op, av):
            _repeats(sub, out)
    return out


def _contains(tree, target):
    for op, av in tree:
        for sub in _children(op, av):
            if sub is target or _contains(sub, target):
                return True
    return False


def _branches(tree):
    """The most branches of any alternation in tree, counting nested ones."""
    most = 1
    for op, av in tree:
        if op is C.BRANCH:
            most = max(most, len(av[1]))
        for sub in _children(op, av):
            most = max(most, _branches(sub))
    return most


def _gen(tree, rnd, groups, depth=0, mode="random", k=0, target=None):
    out = []
    for op, av in tree:
        if op is C.LITERAL:
            out.append(chr(av))
        elif op is C.NOT_LITERAL:
            out.append(rnd.choice([c for c in POOL if ord(c) != av]))
        elif op is C.ANY:
            out.append(rnd.choice(POOL.replace("\n", "")))
        elif op is C.IN:
            out.append(_pick_in(av, rnd))
        elif op is C.CATEGORY:
            out.append(_pick_in([(C.CATEGORY, av)], rnd))
        elif op is C.BRANCH:
            lead = [b for b in av[1] if target is not None and _contains_or_is(b, target)]
            if lead:
                pick = lead[0]
            else:
                pick = av[1][k % len(av[1])] if mode != "random" else rnd.choice(av[1])
            out.append(_gen(pick, rnd, groups, depth + 1, mode, k, target))
        elif op is C.SUBPATTERN:
            text = _gen(av[3], rnd, groups, depth + 1, mode, k, target)
            if av[0]:
                groups[av[0]] = text
            out.append(text)
        elif _is_repeat(op):
            lo, hi, sub = av
            if sub is target:
                out.append(MARK)
                continue
            n = _count(lo, hi, rnd, mode) if depth < 8 else lo
            if target is not None and _contains(sub, target):
                n = max(n, 1)
            out.extend(_gen(sub, rnd, groups, depth + 1, mode, k, target) for _ in range(n))
        elif str(op) == "ATOMIC_GROUP":
            out.append(_gen(av, rnd, groups, depth + 1, mode, k, target))
        elif op is C.GROUPREF:
            out.append(groups.get(av, ""))
        elif op is C.GROUPREF_EXISTS:
            out.append(_gen(av[1], rnd, groups, depth + 1, mode, k, target))
        # AT, ASSERT, ASSERT_NOT, FAILURE and SUCCESS produce nothing.
    return "".join(out)


def sample(pattern, rnd, k=0):
    """One string shaped like a match of pattern (a compiled re.Pattern).

    Sample 0 takes every optional part and repeats each part a few times,
    sample 1 takes as little as it can and later samples choose at random.
    The first two take the k-th branch of each alternation.
    """
    tree = P.parse(pattern.pattern, pattern.flags)
    mode = ("most", "least")[k] if k < 2 else "random"
    return _gen(tree, rnd, {}, 0, mode, k)


def _near_misses(s):
    yield "match", s
    if len(s) > 1:
        yield "cut", s[:-1]
        yield "first dropped", s[1:]
    last = s[-1]
    yield "last changed", s[:-1] + ("!" if last.isalnum() else "a")
    if len(s) > 3:
        yield "half", s[:len(s) // 2]


def pumped(pattern):
    """(name, text) inputs for one pattern, the same on every run."""
    rnd = random.Random(zlib.crc32(pattern.pattern.encode("utf-8", "surrogatepass")) ^ pattern.flags)
    seen = set()
    for k in range(SAMPLES):
        try:
            s = sample(pattern, rnd, k)
        except Exception:  # noqa: BLE001, a construct the walker does not know still gets the others
            continue
        if not s:
            continue
        for kind, unit in _near_misses(s):
            for sep in SEPARATORS:
                piece = unit + sep
                body = (piece * (SIZE // len(piece) + 1))[:SIZE]
                for tail in ("", TAIL):
                    text = body + tail
                    if text in seen:
                        continue
                    seen.add(text)
                    yield "%s of %r, joined by %r%s" % (kind, unit[:40], sep, " + tail" if tail else ""), text


def _contains_or_is(tree, target):
    return tree is target or _contains(tree, target)


def bodies(pattern):
    """(name, text) inputs that repeat each repeat's own body, the same on every run (see the module docstring)."""
    tree = P.parse(pattern.pattern, pattern.flags)
    rnd = random.Random(zlib.crc32(pattern.pattern.encode("utf-8", "surrogatepass")) ^ pattern.flags ^ 0x5A5A)
    seen_shapes, seen = set(), set()
    for sub in _repeats(tree, []):
        shape = str(list(sub))
        if shape in seen_shapes:
            continue
        seen_shapes.add(shape)
        try:
            frame = _gen(tree, rnd, {}, 0, "most", 0, target=sub)
        except Exception:  # noqa: BLE001, a construct the walker does not know
            continue
        if MARK not in frame:
            continue  # the repeat sits in a lookaround, which produces no text
        prefix, _, suffix = frame.partition(MARK)
        suffix = suffix.replace(MARK, "")
        found = set()
        for k in range(min(_branches(sub), MAX_BRANCHES)):
            for mode in ("least", "most"):
                try:
                    b = _gen(sub, rnd, {}, 1, mode, k)
                except Exception:  # noqa: BLE001
                    continue
                if b:
                    found.add(b)
        for body in sorted(found):
            run = (body * (SIZE // len(body) + 1))[:SIZE]
            for tail in ("", TAIL, suffix):
                text = prefix + run + tail
                if text in seen:
                    continue
                seen.add(text)
                yield "body %r repeated after %r, then %r" % (body[:20], prefix[:20], tail[:20]), text


def inputs(pattern):
    """Every input the audit runs for pattern, the pumped samples first and the pumped repeat bodies after."""
    yield from pumped(pattern)
    yield from bodies(pattern)
