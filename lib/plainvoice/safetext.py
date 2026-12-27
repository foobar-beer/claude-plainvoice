"""Text that is safe to print on one terminal line.

Author quotes, brief values, reader fields, external replies and error
messages all pass through printable() before they reach a terminal. JSON
output keeps the stored values and escapes these characters instead.
"""

import re

# C0 controls, DEL and C1 controls (ESC opens a terminal escape sequence).
_CONTROLS = list(range(0x00, 0x20)) + [0x7F] + list(range(0x80, 0xA0))
# The Unicode line and paragraph separators, which some terminals and editors break a line on.
_SEPARATORS = [0x2028, 0x2029]
# Bidi controls, which reorder what the reader sees.
_BIDI = [0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))
# Zero-width and invisible format characters, which hide text or make two strings look alike: zero-width
# space, non-joiner and joiner, word joiner, byte order mark, soft hyphen, the deprecated format
# characters and the tag characters.
_INVISIBLE = ([0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD] + list(range(0x206A, 0x2070))
              + list(range(0xE0000, 0xE0080)))
# Characters that render as nothing or as a blank yet are not whitespace: the invisible math operators,
# the Mongolian vowel separator, the interlinear annotation marks, the combining grapheme joiner, the
# Hangul fillers and the variation selectors.
_BLANK = ([0x2061, 0x2062, 0x2063, 0x2064, 0x180E, 0xFFF9, 0xFFFA, 0xFFFB, 0x034F, 0x115F, 0x1160, 0x3164,
           0xFFA0] + list(range(0xFE00, 0xFE10)) + list(range(0xE0100, 0xE01F0)))

# Lone surrogates. JSON can spell one as an escape such as \\ud800, but it is half of a pair and no character,
# so it cannot be printed or written as UTF-8. pv treats it like a control character. It is refused where an
# author or a reader supplies text and becomes a space where a stored value reaches a terminal.
_SURROGATES = list(range(0xD800, 0xE000))

UNPRINTABLE = frozenset(_CONTROLS + _SEPARATORS + _BIDI + _INVISIBLE + _BLANK + _SURROGATES)


def char_class(points):
    """A regex character class matching exactly the code points given, written as ranges."""
    ranges, pts = [], sorted(points)
    for p in pts:
        if ranges and ranges[-1][1] == p - 1:
            ranges[-1][1] = p
        else:
            ranges.append([p, p])
    return "[" + "".join("\\U%08X" % a if a == b else "\\U%08X-\\U%08X" % (a, b) for a, b in ranges) + "]"


# The same set as a compiled class, so a long value is scanned at the speed of the regex engine.
RE_UNPRINTABLE = re.compile(char_class(UNPRINTABLE))
RE_UNPRINTABLE_BUT_TAB = re.compile(char_class(UNPRINTABLE - {0x09}))
RE_UNPRINTABLE_BUT_NL = re.compile(char_class(UNPRINTABLE - {0x0A}))
RE_UNPRINTABLE_BUT_TAB_NL = re.compile(char_class(UNPRINTABLE - {0x09, 0x0A}))


def visible(text):
    """Text with every control, bidi or invisible character written as <U+XXXX>, so output shows what a file
    holds and never reorders or hides it. Tabs and line breaks stay."""
    return RE_UNPRINTABLE_BUT_TAB_NL.sub(lambda m: "<U+%04X>" % ord(m.group(0)), str(text))


def json_escape(ch):
    """A character as JSON writes it escaped. One beyond U+FFFF, such as a tag character, is a surrogate pair."""
    cp = ord(ch)
    if cp <= 0xFFFF:
        return "\\u%04x" % cp
    cp -= 0x10000
    return "\\u%04x\\u%04x" % (0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF))


def json_safe(text):
    """Output text with every control, bidi or invisible character but the tab and the newline written as a
    JSON escape. Inside a JSON document that is the same value, so a reader of the JSON gets the exact text;
    on a text line the escape is visible where the character would hide or reorder what follows."""
    return RE_UNPRINTABLE_BUT_TAB_NL.sub(lambda m: json_escape(m.group(0)), str(text))


# A message that echoes a path shows at most this much of it. The reader has to be able to use the path,
# so the cut sits far above any path a real project has.
PATH_SHOWN = 1024


def printable(text, limit=None):
    """Text safe to print on one line of a terminal.

    Every control character, line or paragraph separator, bidi control and
    invisible format character becomes a space, runs of whitespace collapse to
    one and the result is cut at limit characters with " ..." when it is
    longer.
    """
    if text is None:
        return ""
    t = " ".join(RE_UNPRINTABLE.sub(" ", str(text)).split())
    if limit and len(t) > limit:
        t = t[:max(1, limit - 4)].rstrip() + " ..."
    return t


def control_chars(text, allow=""):
    """The unprintable characters in text other than those in allow, as U+XXXX names."""
    return sorted({"U+%04X" % ord(ch) for ch in set(RE_UNPRINTABLE.findall(text)) if ch not in allow})


def bad_chars_phrase(bad):
    """How an error names unprintable characters, as control_chars lists them. A lone surrogate is named as one."""
    sur = [b for b in bad if 0xD800 <= int(b[2:], 16) <= 0xDFFF]
    shown = ", ".join(bad[:4]) + (" and more" if len(bad) > 4 else "")
    if sur and len(sur) == len(bad):
        return "%s (%s), half of a character pair with no character of its own" % (
            "a lone surrogate escape" if len(bad) == 1 else "lone surrogate escapes", shown)
    return "%s (%s)" % ("a control or invisible character" if len(bad) == 1 else "control or invisible characters",
                        shown)


def printable_block(text, limit=20000):
    """Multi-line text safe to print inside a fenced block.

    Lines are kept, so a quoted code step keeps its shape. A CR, alone or
    before LF, ends a line like LF does. A tab stays. Every other control,
    separator, bidi or invisible character becomes a space, trailing
    whitespace goes and the text is cut at limit characters with " ...".
    """
    if text is None:
        return ""
    t = str(text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [RE_UNPRINTABLE_BUT_TAB.sub(" ", ln).rstrip() for ln in t.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    t = "\n".join(lines)
    if limit and len(t) > limit:
        t = t[:max(1, limit - 4)].rstrip() + " ..."
    return t


def shown_path(path):
    """A path for an error message, printable and cut at PATH_SHOWN characters."""
    return printable(path, PATH_SHOWN)
