"""Text that is safe to print on one terminal line.

Author quotes, brief values, reader fields, external replies and error
messages all pass through printable() before they reach a terminal. JSON
output keeps the stored values and escapes these characters instead.
"""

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

UNPRINTABLE = frozenset(_CONTROLS + _SEPARATORS + _BIDI + _INVISIBLE)


def printable(text, limit=None):
    """Text safe to print on one line of a terminal.

    Every control character, line or paragraph separator, bidi control and
    invisible format character becomes a space, runs of whitespace collapse to
    one and the result is cut at limit characters with " ..." when it is
    longer.
    """
    if text is None:
        return ""
    t = "".join(" " if ord(ch) in UNPRINTABLE else ch for ch in str(text))
    t = " ".join(t.split())
    if limit and len(t) > limit:
        t = t[:max(1, limit - 4)].rstrip() + " ..."
    return t


def control_chars(text, allow=""):
    """The unprintable characters in text other than those in allow, as U+XXXX names."""
    return sorted({"U+%04X" % ord(ch) for ch in text if ord(ch) in UNPRINTABLE and ch not in allow})
