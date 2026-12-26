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


def _gen(tree, rnd, groups, depth=0, mode="random", k=0):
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
            out.append(_gen(av[1][k % len(av[1])] if mode != "random" else rnd.choice(av[1]), rnd, groups, depth + 1, mode, k))
        elif op is C.SUBPATTERN:
            text = _gen(av[3], rnd, groups, depth + 1, mode, k)
            if av[0]:
                groups[av[0]] = text
            out.append(text)
        elif op in (C.MAX_REPEAT, C.MIN_REPEAT) or str(op) == "POSSESSIVE_REPEAT":
            lo, hi, sub = av
            n = _count(lo, hi, rnd, mode) if depth < 8 else lo
            out.extend(_gen(sub, rnd, groups, depth + 1, mode, k) for _ in range(n))
        elif str(op) == "ATOMIC_GROUP":
            out.append(_gen(av, rnd, groups, depth + 1, mode, k))
        elif op is C.GROUPREF:
            out.append(groups.get(av, ""))
        elif op is C.GROUPREF_EXISTS:
            out.append(_gen(av[1], rnd, groups, depth + 1, mode, k))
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
