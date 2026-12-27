#!/usr/bin/env python3
"""Check that a repair round changed only what its findings point at.

Usage: scope_check.py DRAFT_BEFORE DRAFT_AFTER FINDINGS.json [--brief BRIEF.json]
           [--stance PLAN FACTS_ARTIFACT.json DROPPED.txt]

DRAFT_BEFORE is the copy of the draft taken before the writer's round and
DRAFT_AFTER the draft after it. Both are segmented with `pv segment --json`.
FINDINGS is the file the writer was given, `pv findings --json` or
`pv check --json`, an object whose `findings` list has rows that carry the `line` and `excerpt` of the draft before the round.

One rule. Every block of the draft before the round that no finding points
at is in the draft after it, byte for byte and in the same order. A block
is a unit of `pv segment` (a sentence, heading, list item, table cell,
caption or quoted block, with its heading level or list marker) or a piece
read from the raw lines that segment leaves out: a fenced code block (in a
piece draft always a code asset, whose text is the brief's), an HTML
comment such as an asset marker, an image line, a table rule and a link
definition. A paragraph break counts as a block of its own, so a split or
a merge of paragraphs is a change.

A finding points at the units its `line` falls inside and the units its
`excerpt` runs on into. A protected unit is pointed at only by a finding
whose excerpt quotes that unit. A unit is protected when it carries a
stance item (the facts map gives it an O id) or, with --stance, when it
holds a keep string of the plan, the angle's included. A code block is never pointed at, since a code asset's text is the
brief's and no repair changes it. A paragraph break may change only beside a
unit a finding points at. New blocks may go in only beside a block a finding points at,
or anywhere when a finding has no line, such as a missing must fact.

With --brief, a code asset the round places is in scope wherever it goes:
a new marker <!-- A6 --> with the fenced block right after it, when an
open finding asks for that asset by its id (in its evidence or its
message) and the block is the asset's content in BRIEF exactly, as the
gate compares it. The one new paragraph right above such a marker is in
scope with it, so the round can lead into the code it places. Any other
new code block is refused.

With --stance the plan's keep lines are checked too. PLAN is the writer's
plan file. It holds one line per stance item and one for the brief's angle,
in exactly this form, starting at the first column:

    keep: O2 | mesh sieve | drum sieve | pillowcase | two winters
    keep: angle | a stand by the window | the truing gauge never does

or the single line `keep: none` when the brief has neither. Strings are
compared with runs of white space read as one space, so a line break the
round moved does not count. A stance string the draft held before the
round and lost in it fails the round, unless DROPPED names it. An angle
string is never dropped, so losing one always fails the round. DROPPED holds one string per line, either bare or as the
writer returns it: dropped: "<string>" (O2) because <reason>. It is empty
when the writer dropped nothing.

Exit 0 prints "scope: every change sits where a finding points".
Exit 1 prints one line per change no finding allows, naming the unit.
Exit 2 prints one line saying why the round cannot be checked: a missing
or unreadable file, a plan with no keep line or one that does not parse.
Exit 2 is never a scope failure. The skill stops and reports it.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys

FENCE = re.compile(r"^\s{0,3}(```|~~~)")
COMMENT_START = re.compile(r"^\s*<!--")
IMAGE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
LINK_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s")
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s")
LIST_MARK = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
QUOTE_MARK = re.compile(r"^\s*((?:>\s*)+)")
KEEP_LINE = re.compile(r"^keep: (O\d+|angle) \| (.+)$")
DROPPED_LINE = re.compile(r'^dropped: "(.+?)"')
SPACE = re.compile(r"\s+")
MARKER_ID = re.compile(r"^\s*<!--\s*(A\d+)\s*-->\s*$")


class CannotCheck(Exception):
    pass


def pv_command():
    found = shutil.which("pv")
    if found:
        return [found]
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin", "pv")
    if os.path.exists(here):
        return [here] if os.access(here, os.X_OK) else [sys.executable, here]
    raise CannotCheck("pv is not on PATH and not in this plugin's bin directory")


def need(path, what):
    if not os.path.isfile(path):
        raise CannotCheck("no %s at %s" % (what, path))


def load_json(path, what):
    need(path, what)
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        raise CannotCheck("the %s %s is not readable JSON (%s)" % (what, path, e))


def segment(path):
    need(path, "draft")
    out = subprocess.run(pv_command() + ["segment", "--json", path], capture_output=True, text=True)
    if out.returncode != 0:
        raise CannotCheck("pv segment failed on %s: %s" % (path, (out.stderr or out.stdout).strip()))
    try:
        units = json.loads(out.stdout)
    except ValueError:
        raise CannotCheck("pv segment printed no JSON for %s" % path)
    return units


def raw_blocks(lines):
    """Pieces of the raw text that pv segment leaves out, each with its first and last line."""
    out, i, n = [], 0, len(lines)
    if n and lines[0].strip() == "---":
        j = 1
        while j < n and lines[j].strip() != "---":
            j += 1
        if j < n:
            out.append(("front matter", 1, j + 1, "".join(lines[: j + 1])))
            i = j + 1
    while i < n:
        line = lines[i]
        if FENCE.match(line):
            mark = FENCE.match(line).group(1)
            j = i + 1
            while j < n and not lines[j].strip().startswith(mark):
                j += 1
            j = min(j, n - 1)
            out.append(("code block", i + 1, j + 1, "".join(lines[i: j + 1])))
            i = j + 1
            continue
        if COMMENT_START.match(line):
            j = i
            while j < n and "-->" not in lines[j]:
                j += 1
            j = min(j, n - 1)
            out.append(("marker", i + 1, j + 1, "".join(lines[i: j + 1])))
            i = j + 1
            continue
        if IMAGE.match(line):
            out.append(("image", i + 1, i + 1, line))
        elif TABLE_RULE.match(line) and "-" in line:
            out.append(("table rule", i + 1, i + 1, line))
        elif LINK_DEF.match(line):
            out.append(("link definition", i + 1, i + 1, line))
        i += 1
    return out


def decor(unit, lines):
    """The markup that belongs to a unit but not to its text: heading level, list marker, quote marks."""
    raw = lines[unit["line"] - 1] if 0 < unit["line"] <= len(lines) else ""
    kind = unit.get("kind")
    if kind == "heading":
        m = HEADING.match(raw)
        return m.group(1) if m else "setext"
    if kind == "list-item":
        m = LIST_MARK.match(QUOTE_MARK.sub("", raw))
        mark = m.group(1) if m else ""
        mark = re.sub(r"\d+", "N", mark)
        return mark + "@" + str(len(raw) - len(raw.lstrip()))
    if kind == "blockquote":
        m = QUOTE_MARK.match(raw)
        return SPACE.sub("", m.group(1)) if m else ""
    return ""


def blocks(path):
    need(path, "draft")
    with open(path) as fh:
        lines = fh.readlines()
    units = segment(path)
    seq = []
    for u in units:
        seq.append({"type": "unit", "kind": u.get("kind", "sentence"), "line": u["line"],
                    "end": u.get("end_line", u["line"]), "para": u.get("para"), "text": u["text"],
                    "sha": u.get("text_sha"), "key": ("unit", u.get("kind"), u["text"], decor(u, lines))})
    for kind, a, b, text in raw_blocks(lines):
        seq.append({"type": "raw", "kind": kind, "line": a, "end": b, "para": None, "text": text,
                    "key": ("raw", kind, text)})
    seq.sort(key=lambda x: (x["line"], 0 if x["type"] == "raw" else 1))
    out, last_para = [], None
    for blk in seq:
        if blk["type"] == "unit":
            if last_para is not None and blk["para"] != last_para:
                out.append({"type": "break", "kind": "paragraph break", "line": blk["line"], "end": blk["line"],
                            "text": "", "key": ("break",)})
            last_para = blk["para"]
        out.append(blk)
    return out


def norm(s):
    return SPACE.sub(" ", (s or "").replace("...", " ").replace("…", " ")).strip().lower()


def quotes(excerpt, text):
    """True when a finding's excerpt quotes this unit's text, or the unit quotes the excerpt."""
    e, t = norm(excerpt), norm(text)
    if not e or not t:
        return False
    head = e[:40]
    return head in t or t[:40] in e


def is_protected(b, stance_shas, keep):
    if b["type"] != "unit":
        return False
    if b.get("sha") in stance_shas:
        return True
    t = flat(b.get("text"))
    return any(flat(k) in t for _, k in keep)


def flat(s):
    return SPACE.sub(" ", s or "").strip()


def pointed(before, rows, stance_shas, keep=()):
    """Indexes of the blocks of the old draft that a finding points at, with a flag for a finding with no line."""
    hit, lineless = set(), False
    units = [i for i, b in enumerate(before) if b["type"] != "break"]
    for r in rows:
        line, excerpt = r.get("line"), r.get("excerpt")
        if not isinstance(line, int):
            lineless = True
            continue
        inside = [i for i in units if before[i]["line"] <= line <= before[i]["end"]]
        for i in inside:
            b = before[i]
            if b["kind"] == "code block":
                continue
            if is_protected(b, stance_shas, keep) and not quotes(excerpt, b["text"]):
                continue
            hit.add(i)
        rest = norm(excerpt)
        start = next((i for i in inside if before[i]["type"] == "unit" and quotes(excerpt, before[i]["text"])), None)
        if start is None or not rest:
            continue
        k = units.index(start)
        rest = rest[len(norm(before[start]["text"])):].strip() if rest.startswith(norm(before[start]["text"])) else ""
        while rest and k + 1 < len(units):
            k += 1
            nxt = before[units[k]]
            t = norm(nxt.get("text"))
            if nxt["type"] != "unit" or not t or not (rest.startswith(t[:40]) or t.startswith(rest[:40])):
                break
            hit.add(units[k])
            rest = rest[len(t):].strip()
    return hit, lineless


def describe(b):
    text = SPACE.sub(" ", b.get("text") or "").strip()
    short = text if len(text) <= 90 else text[:87] + "..."
    where = "line %d" % b["line"] if b["line"] == b["end"] else "lines %d-%d" % (b["line"], b["end"])
    kind = b["kind"].replace("-", " ")
    return "%s at %s" % (kind, where), short


def fence_body(text):
    """The lines inside a fenced block, each with trailing space cut, trailing blank lines dropped."""
    lines = text.replace("\r\n", "\n").split("\n")
    body = lines[1:]
    if body and FENCE.match(body[-1] or ""):
        body = body[:-1]
    elif len(body) > 1 and body[-1] == "" and FENCE.match(body[-2]):
        body = body[:-2]
    body = [x.rstrip() for x in body]
    while body and not body[-1]:
        body.pop()
    return body


def content_lines(content):
    body = [x.rstrip() for x in (content or "").replace("\r\n", "\n").split("\n")]
    while body and not body[-1]:
        body.pop()
    return body


def asked_assets(rows):
    """The asset ids an open finding asks for, by its evidence or its message."""
    out = set()
    for r in rows:
        if r.get("status", "open") != "open":
            continue
        for e in r.get("evidence") or []:
            m = re.match(r"^(A\d+)\b", str(e))
            if m:
                out.add(m.group(1))
        out.update(re.findall(r"\b(A\d+)\b", str(r.get("message") or "")))
    return out


def placed_assets(after, j1, j2, before, rows, brief):
    """Indexes of after[j1:j2] that are a requested code asset placed as the brief holds it."""
    ok = set()
    if not isinstance(brief, dict):
        return ok
    assets = {a.get("id"): a for a in brief.get("assets") or [] if isinstance(a, dict)}
    asked = asked_assets(rows)
    had = {MARKER_ID.match(b["text"]).group(1) for b in before
           if b["kind"] == "marker" and MARKER_ID.match(b["text"])}
    for j in range(j1, j2 - 1):
        m = MARKER_ID.match(after[j]["text"]) if after[j]["kind"] == "marker" else None
        nxt = after[j + 1]
        if not m or nxt["kind"] != "code block" or nxt["line"] != after[j]["end"] + 1:
            continue
        aid = m.group(1)
        asset = assets.get(aid)
        if aid in had or aid not in asked or not asset or not isinstance(asset.get("content"), str):
            continue
        if fence_body(nxt["text"]) == content_lines(asset["content"]):
            ok.update((j, j + 1))
            ok.update(lead_in(after, j1, j2, j))
    return ok


def lead_in(after, j1, j2, marker):
    """Indexes in after[j1:j2] of the one new paragraph right above a placed marker and the breaks around the asset."""
    out = set()
    k = marker - 1
    if k >= j1 and after[k]["type"] == "break":
        out.add(k)
        k -= 1
    while k >= j1 and after[k]["type"] == "unit" and after[k]["kind"] == "sentence":
        out.add(k)
        k -= 1
    if k >= j1 and after[k]["type"] == "break" and k + 1 in out:
        out.add(k)
    if marker + 2 < j2 and after[marker + 2]["type"] == "break":
        out.add(marker + 2)
    return out


def scope_problems(before, after, rows, stance_shas, keep=(), brief=None):
    hit, lineless = pointed(before, rows, stance_shas, keep)

    def allowed_break(i):
        near = [j for j in (i - 1, i + 1) if 0 <= j < len(before)]
        return any(j in hit for j in near)

    out = []
    sm = difflib.SequenceMatcher(a=[b["key"] for b in before], b=[b["key"] for b in after], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        old = list(range(i1, i2))
        old_units = [i for i in old if before[i]["type"] == "unit"]
        new_units = [j for j in range(j1, j2) if after[j]["type"] == "unit"]
        for i in old:
            b = before[i]
            if b["type"] == "break":
                if not allowed_break(i):
                    out.append("paragraph break before line %d removed with no finding beside it, "
                               "so two paragraphs merged or one moved" % b["line"])
                continue
            if i in hit:
                continue
            what, text = describe(b)
            if b["kind"] == "code block":
                out.append("%s %s, which no round may do, since a code asset's text is the brief's: %s" % (
                    what, "removed" if op == "delete" else "changed", text))
                continue
            if op == "delete":
                verb = "removed or moved"
            elif len(old_units) == 1 and len(new_units) > 1 and b["type"] == "unit":
                verb = "split into %d" % len(new_units)
            elif len(old_units) > 1 and len(new_units) == 1 and b["type"] == "unit":
                verb = "merged with its neighbor"
            else:
                verb = "changed"
            out.append("%s %s with no finding on it: %s" % (what, verb, text))
        if op == "insert":
            border = [k for k in (i1 - 1, i1) if 0 <= k < len(before)] + old
            ok = any(k in hit for k in border)
            has_unit = any(after[j]["type"] != "break" for j in range(j1, j2))
            placed = placed_assets(after, j1, j2, before, rows, brief)
            for j in range(j1, j2):
                a = after[j]
                if j in placed:
                    continue
                if a["kind"] == "code block":
                    what, text = describe(a)
                    out.append("new %s of the new draft is no code asset a finding asks for, placed as the brief "
                               "holds it under its marker: %s" % (what, text))
                    continue
                if ok or (lineless and has_unit):
                    continue
                if a["type"] == "break":
                    out.append("paragraph break added before line %d of the new draft with no finding beside it, "
                               "which splits a paragraph" % a["line"])
                else:
                    what, text = describe(a)
                    out.append("new %s of the new draft added with no finding beside it: %s" % (what, text))
    seen, uniq = set(), []
    for line in out:
        if line not in seen:
            seen.add(line)
            uniq.append(line)
    return uniq


def read_keep(plan):
    need(plan, "plan file")
    keep, found = [], False
    with open(plan) as fh:
        for n, line in enumerate(fh, 1):
            s = line.rstrip("\n")
            if "keep:" not in s.lower():
                continue
            if s.strip() == "keep: none" and s.startswith("keep:"):
                found = True
                continue
            m = KEEP_LINE.match(s)
            if not m:
                raise CannotCheck("plan line %d does not parse as a keep line: %s (the form is "
                                  "\"keep: O1 | <string> | <string>\" or \"keep: angle | <string>\" at the first column, or "
                                  "\"keep: none\")" % (n, s.strip()))
            parts = [p.strip() for p in m.group(2).split(" | ")]
            if not all(parts):
                raise CannotCheck("plan line %d holds an empty keep string" % n)
            keep += [(m.group(1), p) for p in parts]
            found = True
    if not found:
        raise CannotCheck("the plan %s has no keep line; it needs one \"keep: O1 | ...\" line per stance item "
                          "and one \"keep: angle | ...\" for the angle, or \"keep: none\"" % plan)
    return keep


def read_dropped(path):
    need(path, "dropped file")
    out = set()
    with open(path) as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            m = DROPPED_LINE.match(s)
            out.add(m.group(1) if m else s)
    return out


def main(argv):
    stance, brief_path = None, None
    if "--brief" in argv:
        i = argv.index("--brief")
        if i + 1 >= len(argv):
            sys.stderr.write(__doc__)
            return 2
        brief_path, argv = argv[i + 1], argv[:i] + argv[i + 2:]
    if "--stance" in argv:
        i = argv.index("--stance")
        stance, argv = argv[i + 1:], argv[:i]
        if len(stance) != 3:
            sys.stderr.write(__doc__)
            return 2
    if len(argv) != 4:
        sys.stderr.write(__doc__)
        return 2
    try:
        draft_before, draft_after = argv[1], argv[2]
        found = load_json(argv[3], "findings file")
        rows = found.get("findings") if isinstance(found, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise CannotCheck("the findings file %s is not pv findings output, an object with a findings list" % argv[3])
        stance_shas, keep, dropped = set(), [], set()
        if stance:
            keep = read_keep(stance[0])
            art = load_json(stance[1], "facts artifact")
            stance_shas = {r.get("text_sha") for r in (art.get("map", []) if isinstance(art, dict) else [])
                           if any(str(x).startswith("O") for x in r.get("facts", []))}
            dropped = read_dropped(stance[2])
        brief = load_json(brief_path, "brief") if brief_path else None
        before, after = blocks(draft_before), blocks(draft_after)
        old_text, new_text = open(draft_before).read(), open(draft_after).read()
    except CannotCheck as e:
        print("scope_check: cannot check: %s" % e)
        return 2
    out = scope_problems(before, after, rows, stance_shas, keep, brief)
    old_flat, new_flat, gone = flat(old_text), flat(new_text), {flat(d) for d in dropped}
    for sid, k in keep:
        if flat(k) not in old_flat or flat(k) in new_flat:
            continue
        if sid == "angle":
            out.append("the angle lost \"%s\", which no round may drop" % k)
        elif flat(k) not in gone:
            out.append("%s lost \"%s\" and the writer's return does not name it as dropped" % (sid, k))
    if not out:
        print("scope: every change sits where a finding points")
        return 0
    for line in out:
        print(line)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
