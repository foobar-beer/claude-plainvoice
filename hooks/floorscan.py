"""The writing floor read cheaply: the voice's floor settings and a screen for text that cannot hit.

floor_guard runs on every Write, Edit and commit message, so it may not pay
for the full check. The floor is a handful of codes (F-DASH, F-ATTR and
the ones the voice raises to block) and most text holds nothing any of
them could match. So the guard first screens the text with plain patterns
here. Each screen is looser than the detector it stands for: it matches
whenever the detector could, on any part of the floor view the library
builds (code and URLs masked, joiners dropped, blank runs folded). When no
screen matches, no floor finding is possible and the library is never
loaded. When one does, the guard runs the library's own floor detectors
through check_text with only those codes, so the result is the same as
pv check gives for them (tests/test_hooks_r6.py compares the two).

The voice is read here as pv reads it (plainvoice.voice.resolve_path and
Store.dials) from its JSON files, without loading the voice store, the
corpus or the lexicon's patterns. The tests hold these copies to the
library's own functions.

Standard library only.
"""

import json
import os
import re
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent / "lib"
DEFAULTS = Path(__file__).resolve().parent.parent / "defaults"
SCHEMA_VOICE = "plainvoice.voice.v1"

# The characters plainvoice.detect.RE_DASH matches, one per hit.
DASHES = "\u2012\u2013\u2014\u2015\u2e3a\u2e3b\ufe58\ufe31\ufe32"
RE_DASH = re.compile("[" + DASHES + "]")
# segment.normalize drops these and turns a zero width space into a space before any detector reads the text.
_JOINERS = "­‌‍⁠﻿"
_FOLD = {ord(c): None for c in _JOINERS}
_FOLD[0x200B] = " "

# Every F-ATTR pattern needs one of these words. The screen has no word boundaries, except a letter may not
# come right before ai, so it matches wherever the detector could.
RE_ATTR_SCREEN = re.compile(r"(?i)claude|chatgpt|gpt|openai|copilot|gemini|grok|anthropic|llm|bard|llama|mistral|"
                            r"language\s+model|assistant|\U0001F916|(?<![^\W\d_])ai")
RE_COMMA_AND_SCREEN = re.compile(r"(?i),\s*and")
RE_AND_NEG_SCREEN = re.compile(r"(?i)and\s+(?:not|no|never|nothing|none|neither|nor|nobody|nowhere)")
# Codes with a screen. Any other blocking code (F-SPELL, F-NUM, F-COLON-DASH, V-RULE) always runs the detector.
SCREENED = ("F-DASH", "F-ATTR", "F-COMMA-AND", "F-AND-NEG", "F-BANNED")


def fold(text):
    return text.translate(_FOLD)


def banned_screen(phrase):
    words = [re.escape(w) for w in str(phrase).split()]
    return re.compile(r"(?i)" + r"\s+".join(words)) if words else None


def possible(text, regions, codes, dials):
    """The blocking codes that could have a finding on the regions of text. Empty means none can.

    F-DASH hits one dash character, so only the new text is screened for
    it. The other screens read the whole text, since a finding that reaches
    into the new text may start before it.
    """
    out = []
    folded = None
    for code in codes:
        if code == "F-DASH":
            if any(RE_DASH.search(text, a, b) for a, b in regions):
                out.append(code)
            continue
        if code not in SCREENED:
            out.append(code)
            continue
        if folded is None:
            folded = fold(text)
        if code == "F-ATTR":
            hit = RE_ATTR_SCREEN.search(folded)
        elif code == "F-COMMA-AND":
            hit = RE_COMMA_AND_SCREEN.search(folded)
        elif code == "F-AND-NEG":
            hit = RE_AND_NEG_SCREEN.search(folded)
        else:
            phrases = (dials.get("floor", {}) or {}).get("banned_phrases") or []
            hit = any(rx.search(folded) for rx in (banned_screen(p) for p in phrases) if rx is not None)
        if hit:
            out.append(code)
    return out


# The voice, read from its files ----------------------------------------------------------

def project_root(cwd=None, env=None):
    """plainvoice.voice.project_root."""
    env = os.environ if env is None else env
    if env.get("CLAUDE_PROJECT_DIR"):
        return Path(env["CLAUDE_PROJECT_DIR"])
    p = Path(cwd or os.getcwd()).resolve()
    for d in [p] + list(p.parents):
        if (d / ".plainvoice").is_dir() or (d / ".git").exists():
            return d
    return None


def voice_path(cwd=None, env=None):
    """plainvoice.voice.resolve_path."""
    env = os.environ if env is None else env
    if env.get("PLAINVOICE_HOME"):
        return Path(env["PLAINVOICE_HOME"]).expanduser()
    root = project_root(cwd, env)
    if root is not None and (root / ".plainvoice" / "voice").is_dir():
        return root / ".plainvoice" / "voice"
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base).expanduser() / "plainvoice"


def deep_merge(base, over):
    """plainvoice.check.deep_merge."""
    import copy
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _json(path, default=None):
    """The JSON in path, default when it does not exist. ValueError names the file when it cannot be read."""
    if not Path(path).exists():
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        raise ValueError("%s: %s" % (path, e)) from None


class Floor:
    """The floor settings of a plainvoice 2 voice: its path, its dials over the defaults and its rules."""

    def __init__(self, path, override, rules):
        self.path = path
        self.override = override
        self.dials = deep_merge(_json(DEFAULTS / "dials.json", {}), override)
        self.rules = rules if isinstance(rules, list) else []


def load_floor(cwd=None, env=None):
    """The Floor of the voice that resolves here, or None without a plainvoice 2 voice. Raises on bad JSON."""
    path = voice_path(cwd, env)
    voice_file = path / "voice.json"
    try:
        if not voice_file.is_file() or (_json(voice_file, {}) or {}).get("schema") != SCHEMA_VOICE:
            return None
    except (ValueError, OSError, AttributeError):
        return None
    override = _json(path / "dials.json", {}) or {}
    if not isinstance(override, dict):
        raise ValueError("%s: not a JSON object" % (path / "dials.json"))
    override = dict(override)
    override.pop("schema", None)
    return Floor(path, override, _json(path / "rules.json", []))


# The exact read -----------------------------------------------------------------------------

_LEX = []


def light_lexicon():
    """The shipped lexicon with only what the floor detectors read, so none of its patterns compile.

    The full Lexicon compiles hundreds of patterns for the prose detectors,
    which is most of what the old guard spent on a small Write.
    """
    if _LEX:
        return _LEX[0]
    from plainvoice import detect

    class FloorLexicon(detect.Lexicon):
        def __init__(self, data):  # noqa: D401 (a cut down Lexicon.__init__, kept equal by a test)
            self.data = data
            self.persons = set(data.get("person_nouns", []))
            self.abstractions = set(data.get("abstractions", []))
            self.number_words = set(data.get("number_words", []))
            spell = data.get("spelling", {})
            uk = dict(spell.get("uk_to_us", {}))
            for stem in spell.get("ise_stems", []):
                for suf in spell.get("ise_suffixes", []):
                    uk.setdefault(stem + suf, stem + suf.replace("is", "iz", 1))
            uk.pop("analyses", None)
            self.uk_to_us = uk
            self.us_to_uk = {v: k for k, v in uk.items()}

    _LEX.append(FloorLexicon(detect.load_json(detect.DEFAULTS_DIR / "lexicon.json")))
    return _LEX[0]
