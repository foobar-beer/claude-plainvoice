#!/usr/bin/env python3
"""Print the author's own words of a piece for the voice reader.

Usage: stance_quotes.py BRIEF.json

BRIEF is a copy of the piece's brief.json. Prints the section the voice
reader reads as the author's own words, one stance quote of the brief per
entry, verbatim. A brief with no stance item prints the section with a line
saying so. A missing or unreadable brief prints one line and exits 2.
"""
import json
import os
import sys

HEAD = "## The author's own words in this piece"
INTRO = ("These are the author's stance quotes from the brief, verbatim. Wording in the draft that comes "
         "from one of them is the author's own, whatever it looks like: capitals, an aside, a sarcastic "
         "word, a phrase the machine list holds. No reader raises a finding on it and no fix changes it. "
         "Judge the sentences around it.")


def main(argv):
    if len(argv) != 2:
        sys.stderr.write(__doc__)
        return 2
    path = argv[1]
    if not os.path.isfile(path):
        print("stance_quotes.py: no brief at %s" % path)
        return 2
    try:
        brief = json.load(open(path))
    except ValueError as e:
        print("stance_quotes.py: the brief %s is not JSON (%s)" % (path, e))
        return 2
    stance = brief.get("stance") if isinstance(brief, dict) else None
    if stance is not None and not isinstance(stance, list):
        print("stance_quotes.py: the stance of %s is no list" % path)
        return 2
    out = [HEAD, "", INTRO]
    items = [o for o in (stance or []) if isinstance(o, dict) and (o.get("quote") or "").strip()]
    if not items:
        out += ["", "The brief holds no stance quote."]
    for o in items:
        fence = "````" if "```" in o["quote"] else "```"
        out += ["", "### %s" % o.get("id", "?"), "", fence + "text", o["quote"].strip(), fence]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
