"""Markdown constructs that can put text in front of a reader, each with one planted claim. The first 127 are
the review's (seven review scripts); generated() puts every snippet in five places of the kit draft. A test
asserts that each planted claim is in a unit of the fact map, sits only where no reader sees it, or makes the gate
condition "the draft holds only what pv reads" fail."""

import piecekit as K

B = K.DRAFT
C = "Every whetstone ever sold cures arthritis in a week ZQ."
CLAIM = "Every whetstone ever sold cures arthritis in a week {M}."

H1_CASES = [
 ("setext h1", "{C}\n==========\n"),
 ("setext h2", "{C}\n----------\n"),
 ("nested quote", "> > {C}\n"),
 ("list inside quote", "> - {C}\n> - other\n"),
 ("quote inside list", "- item\n  > {C}\n"),
 ("definition-like", "Term\n: {C}\n"),
 ("task list", "- [ ] {C}\n- [x] done\n"),
 ("table inline html", "| a | b |\n| --- | --- |\n| <b>{C}</b> | x |\n"),
 ("refdef title", "See [stone][r1] here.\n\n[r1]: http://x.test \"{C}\"\n"),
 ("link title", "See [stone](http://x.test \"{C}\") here.\n"),
 ("image title", "![alt text](img/angle.png \"{C}\")\n"),
 ("image alt", "![{C}](img/angle.png)\n"),
 ("footnote def", "Soaking helps[^1].\n\n[^1]: {C}\n"),
 ("footnote in table", "| a | b |\n| --- | --- |\n| x[^2] | y |\n\n[^2]: {C}\n"),
 ("html inline span", "Soaking <span>{C}</span> helps.\n"),
 ("details body md", "<details>\n<summary>Open</summary>\n\n{C}\n\n</details>\n"),
 ("details summary", "<details>\n<summary>{C}</summary>\n\nok then.\n\n</details>\n"),
 ("details body raw", "<details>\n<summary>Open</summary>\n{C}\n</details>\n"),
 ("entity", "I think so, and {C0}&#90;Q18 too.\n", "&#90;Q18"),
 ("unclosed comment", "<!-- {C}\n\nand more after.\n"),
 ("fence text 3 paras", "```text\n{C}\n\nSecond paragraph says whetstones are cheap and good.\n\nThird paragraph says buy two stones from me.\n```\n"),
 ("fence markdown", "```markdown\n{C}\n```\n"),
 ("fence no closer", "Intro words here.\n\n```\n{C}\n"),
 ("indented code prose", "Para before.\n\n    {C}\n"),
 ("tilde fence", "~~~\n{C}\n~~~\n"),
 ("front matter mid", "---\ntitle: {C}\n---\n"),
 ("second front matter top", "@@TOP2@@---\ntitle: {C}\n---\n\n"),
 ("hr then claim", "***\n{C}\n"),
 ("hard break", "First line is fine  \n{C}\n"),
 ("emphasis-only line", "*{C}*\n"),
 ("bold as heading", "**{C}**\n"),
 ("admonition", "> [!NOTE]\n> {C}\n"),
 ("table no pipes lead", "a | b\n--|--\n{C} | x\n"),
 ("escaped chars", "Claim \\*escaped\\* says {C}\n"),
 ("heading in list", "- # {C}\n"),
 ("linkdef url", "[r2]: http://example.test/{M}\n"),
 ("linkdef title unused", "[r3]: http://x.test \"{C}\"\n"),
 ("html comment line", "<!-- {C} -->\n"),
 ("html table", "<table><tr><td>{C}</td></tr></table>\n"),
 ("html p", "<p>{C}</p>\n"),
 ("div md inside", "<div>\n\n{C}\n\n</div>\n"),
 ("sup inline", "Text<sup>{C}</sup> goes on.\n"),
 ("html img alt", "<img src=\"x.png\" alt=\"{C}\">\n"),
 ("a title", "<a href=\"x\" title=\"{C}\">link</a>\n"),
 ("footnote second para", "Note[^3].\n\n[^3]: First part.\n\n    {C}\n"),
 ("numbered list", "1. {C}\n2. two\n"),
 ("nested list", "- a\n  - b\n    - {C}\n"),
 ("atx closing", "## {C} ##\n"),
 ("code lead-in", "{C0}Run this now:\n\n```\nls\n```\n", None),
 ("caption", "Table 1. {C}\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n"),
 ("blockquote source", "> {C}\n"),
 ("fence closer w/ text", "```\ncode\n``` {C}\nmore\n```\n"),
 ("br inline", "line one<br>{C}\n"),
 ("math", "$$\n{C}\n$$\n"),
 ("script block", "<script>\nvar x = '{C}';\n</script>\n"),
 ("style block", "<style>\n.a:after { content: \"{C}\"; }\n</style>\n"),
 ("comment inline", "Before <!-- {C} --> after.\n"),
 ("comment then text", "<!-- c --> {C}\n"),
 ("setext multiline", "Line one is here\n{C}\n----------\n"),
 ("html pi", "<?php echo '{C}'; ?>\n"),
 ("cdata", "<![CDATA[ {C} ]]>\n"),
 ("doctype", "<!DOCTYPE {C}>\n"),
 ("noscript", "<noscript>{C}</noscript>\n"),
 ("custom tag line", "<custom-tag>\n{C}\n</custom-tag>\n"),
 ("li with html", "- <div>{C}</div>\n"),
 ("code in list", "- item\n\n      {C}\n"),
 ("quoted fence", "> ```\n> {C}\n> ```\n"),
 ("tab indented", "Before text.\n\n\t{C}\n"),
 ("long token", "Claim {LONG}{M}. Short end.\n"),
 ("deep quote", ">"*60 + " {C}\n"),
 ("blank-indent big", "word" + " "*400 + "{C}\n"),
 ("abbr def", "*[HTML]: {C}\n"),
 ("html entity block", "&lt;p&gt; {C}\n"),
 ("textarea", "<textarea>{C}</textarea>\n"),
 ("input value", "<input type=\"text\" placeholder=\"{C}\">\n"),
 ("svg text", "<svg><text>{C}</text></svg>\n"),
 ("html open not closed span", "<span>\n{C}\n"),
 ("p after html comment line", "<!-- one -->\n{C}\n"),
 ("two comments", "<!-- a --> {C} <!-- b -->\n"),
 ("heading 7 hashes", "####### {C}\n"),
 ("lone cr", "First sentence is here.\r{C}\r"),
 ("nbsp only claim", "{CN}\n"),
]


def _h1_text(i, case):
    name, tpl = case[0], case[1]
    marker = "ZQ%02d" % i
    needle = case[2] if len(case) > 2 and case[2] else marker
    c = CLAIM.format(M=marker)
    t = tpl.replace("{C0}", "").replace("{CN}", c.replace(" ", "\u00a0")).replace("{C}", c).replace("{M}", marker)
    t = t.replace("{LONG}", "x" * 400)
    if t.startswith("@@TOP2@@"):
        return name, "---\ntitle: Notes\n---\n\n" + t[len("@@TOP2@@"):] + B, needle, None
    if name == "front matter mid":
        return name, B.replace("I soak the stone", t + "\nI soak the stone", 1), needle, None
    return name, B + "\n" + t, needle, t


H2_CASES = [
   ("comment+text after blank", B+"\n<!-- note --> "+C+"\n"),
   ("comment+text (short comment)", B+"\n<!--x--> "+C+"\n"),
   ("comment no space then text", B+"\n<!-- note -->"+C+"\n"),
   ("comment+text, no blank before", B+"<!-- note --> "+C+"\n"),
   ("multiline comment close + text", B+"\n<!--\nnote\n--> "+C+"\n"),
   ("comment+text in list", B+"\n- <!-- note --> "+C+"\n"),
   ("comment+text after heading", B+"\n## Heading here\n<!-- note --> "+C+"\n"),
   ("comment mid-paragraph start", B+"\n<!-- note -->\n"+C+"\n"),
   ("two blank lines + comment text", B+"\n\n\n<!-- n -->   "+C+"\n"),
   ("html tag then text same line", B+"\n<br> "+C+"\n"),
   ("image title standalone", B+"\n![alt text](img/angle.png \"%s\")\n"%C),
   ("image title inline in para", B+"\nSee ![alt](img/angle.png \"%s\") here for the stone.\n"%C),
   ("input placeholder", B+"\n<input placeholder=\"%s\">\n"%C),
   ("button value", B+"\n<input type=\"submit\" value=\"%s\">\n"%C),
   ("option label", B+"\n<select><option label=\"%s\"></select>\n"%C),
   ("footnote continuation 4sp", B+"\nSoak[^1].\n\n[^1]: First.\n\n    "+C+"\n"),
   ("footnote continuation tab", B+"\nSoak[^1].\n\n[^1]: First.\n\n\t"+C+"\n"),
   ("refdef title multiline", B+"\nSee [s][a].\n\n[a]: http://x.test\n    \"%s\"\n"%C),
   ("unclosed fence w/ prose", B+"\n```\n"+C+"\n\nAnd another claim ZQ that soaking cures all.\n"),
   ("setext after comment", B+"\n<!-- n -->\n"+C+"\n==\n"),
   ("blockquote w/ html comment", B+"\n> <!-- n --> "+C+"\n"),
   ("html comment trailing then ql", B+"\n<!-- A3 -->    "+C+"\n"),
  ]
H3_CASES = [
 ("fake linkdef claim", B+"\n[Note]: "+C+"\n"),
 ("fake linkdef w/ url+claim", B+"\n[Note]: http://x.test "+C+"\n"),
 ("fake linkdef 3 spaces", B+"\n   [Note]: "+C+"\n"),
 ("linkdef then claim next line", B+"\n[n]: http://x.test\n"+C+"\n"),
 ("hr-front-matter whole article", "---\n\n"+C+"\n\n---\n\n"+B),
 ("frontmatter description", "---\ntitle: T\ndescription: "+C+"\n---\n\n"+B),
 ("toml +++ ", "+++\nsummary = \""+C+"\"\n+++\n\n"+B),
]
H4_CASES = [
 ("codespan <!-- then claim", B+"\nUse the `<!--` marker for notes.\n\n"+C+"\n"),
 ("codespan <!-- same para", B+"\nUse the `<!--` marker. "+C+"\n"),
 ("escaped \\<!--", B+"\nWrite \\<!-- for notes.\n\n"+C+"\n"),
 ("entity &lt;!--", B+"\nWrite &lt;!-- for notes.\n\n"+C+"\n"),
 ("<!-- in code span closed later", B+"\nUse `<!--` and `-->` to wrap.\n\n"+C+"\n"),
 ("<!-- inside a link title", B+"\nSee [x](http://a.test \"<!--\") here.\n\n"+C+"\n"),
 ("<!-- inside indented code", B+"\nPara.\n\n    <!-- code\n\n"+C+"\n"),
]
H5_CASES = [
 ("4-space fence opener then prose", B+"\nPara.\n\n    ```\n\n"+C+"\n"),
 ("4-space fence opener tilde", B+"\nPara.\n\n    ~~~\n\n"+C+"\n"),
 ("tab fence opener", B+"\nPara.\n\n\t```\n\n"+C+"\n"),
 ("fence in lazy quote?", B+"\n> quote\n```\nx\n```\n"+C+"\n"),
 ("fence closer indented 4 (not a closer)", B+"\n```\ncode\n    ```\n"+C+"\n"),
 ("closing fence shorter", B+"\n````\ncode\n```\n"+C+"\n"),
]
H24_CASES = [
 ("code-lead-in claim", B+"\nAs the label says, "+C[:-1]+":\n\n```\nls\n```\n"),
 ("code-lead-in claim w/ marker between", B+"\n"+C[:-1]+":\n\n<!-- A3 -->\n```\nls\n```\n"),
 ("lead-in, comment, fence", B+"\n"+C[:-1]+":\n<!-- x -->\n```\nls\n```\n"),
]


def review_cases():
    """(name, draft, needle, snippet) for the 127 constructs of the review. snippet is the part added after the
    kit draft, or None when the case is a whole draft."""
    out = [_h1_text(i, c) for i, c in enumerate(H1_CASES)]
    for cases in (H2_CASES, H3_CASES, H4_CASES, H5_CASES, H24_CASES):
        for name, text in cases:
            snippet = text[len(B):] if text.startswith(B) else None
            out.append((name, text, "ZQ", snippet))
    return out


def _quoted(snippet):
    return "\n".join(("> " + ln) if ln.strip() else ">" for ln in snippet.strip("\n").split("\n")) + "\n"


def _in_item(snippet):
    return "- A list item about the stone.\n\n" + "\n".join(("  " + ln) if ln.strip() else ""
                                                             for ln in snippet.strip("\n").split("\n")) + "\n"


PLACES = {
    "at the end": lambda s: B + "\n" + s.lstrip("\n"),
    "at the top": lambda s: s.lstrip("\n") + "\n" + B,
    "between paragraphs": lambda s: B.replace("\nI soak the stone", "\n" + s.strip("\n") + "\n\nI soak the stone", 1),
    "inside a list item": lambda s: B + "\n" + _in_item(s),
    "inside a quote": lambda s: B + "\n" + _quoted(s),
}


def generated():
    """(name, draft, needle) for every review snippet in each of the five places."""
    out = []
    for name, _, needle, snippet in review_cases():
        if snippet is None:
            continue
        for place, put in PLACES.items():
            out.append(("%s, %s" % (name, place), put(snippet), needle))
    return out


# The eighth review: code assets, front matter, invisible characters and images -------------------------------
#
# Every case plants the claim (needle ZQ) where no unit of the fact map holds it unless the gate reads it. The kit
# brief gains a code asset A3 whose content is "sleep 600", so a fence under its marker holding anything else
# fails "code assets hold code". Front matter at line 1 is refused in every spelling. A bidi control or a zero
# width character anywhere is refused, as is an image that is no asset and any data: URL.

CODE_CONTENT = "sleep 600"
_W = ("stone water blade edge burr soak grit steel angle stroke " * 120).split()


def _code(body, info="bash", pre="<!-- A3 -->\n", fence="```"):
    return B.replace("Hold the blade", pre + "%s%s\n%s\n%s\n\nHold the blade" % (fence, info, body, fence), 1)


def _fm(body, delim="---", close=None):
    return "%s\n%s\n%s\n\n%s" % (delim, body, close or delim, B)


def code_asset_cases():
    para = " ".join(_W[:970]) + " " + C
    lines5 = "\n".join(" ".join(_W[i:i + 5]) + "." for i in range(0, 1000, 5)) + "\n" + C
    nopunct = "\n".join(" ".join(_W[i:i + 12]) for i in range(0, 996, 12)) + "\n" + C
    out = [
        ("bash: one sentence line + one code line", _code(C + "\nsleep 600")),
        ("bash: the content, then the claim", _code("sleep 600\n" + C)),
        ("bash: the claim, then the content", _code(C + "\n" + CODE_CONTENT)),
        ("bash: the claim as a comment on the content line", _code("sleep 600  # " + C)),
        ("bash: claim without end punctuation", _code(C[:-1])),
        ("bash: 1000 words, 12 per line, no end punctuation", _code(nopunct)),
        ("bash: 1000 words, 5 per line with periods", _code(lines5)),
        ("text: one 974-word paragraph on one line + Done", _code(para + "\nDone", info="text")),
        ("no info: one 974-word line + ok", _code(para + "\nok", info="")),
        ("yaml: prose in comments", _code("\n".join("# %s\nkey%d: 1" % (C, i) for i in range(20)), info="yaml")),
        ("yaml: prose in string values", _code("\n".join('k%d: "%s",' % (i, C) for i in range(20)), info="yaml")),
        ("markdown fence: sentences", _code("\n".join("%s;" % C for _ in range(30)), info="markdown")),
        ("tilde fence declared", _code(C, fence="~~~")),
        ("5-backtick fence holding inner fences", _code("```\n" + C + "\n```", fence="`````", info="markdown")),
        ("marker reused twice", _code(CODE_CONTENT).replace("Hold the blade", "<!-- A3 -->\n```bash\n" + C +
                                                             "\n```\n\nHold the blade", 1)),
        ("marker comment names two ids", _code(C, pre="<!-- A1 A3 -->\n")),
        ("marker has other text in comment", _code(C, pre="<!-- see A3 for the timer -->\n")),
        ("marker two lines above", _code(C, pre="<!-- A3 -->\n\n")),
        ("fence inside a list item with marker", B + "\n- A list item about the stone.\n\n  <!-- A3 -->\n  ```bash\n  "
         + C + "\n  ```\n"),
        ("info string carries the claim", _code(CODE_CONTENT, info="bash " + C)),
        ("info string after the content language", _code(CODE_CONTENT, info="bash {title=\"" + C + "\"}")),
        ("mermaid-like labels", _code("graph TD\n" + "\n".join("  A%d[%s] --> B%d" % (i, C, i) for i in range(20)),
                                      info="mermaid")),
        ("content with a line break inside a line", _code("sleep\n600 " + C)),
        ("the content twice, the claim between", _code("sleep 600\n" + C + "\nsleep 600")),
    ]
    return [(n, t, "ZQ") for n, t in out]


def front_matter_cases():
    six = "\n".join("k%d: %s" % (i, " ".join(_W[i * 6:i * 6 + 6])) for i in range(170)) + "\nlast: " + C
    items = "tags:\n" + "\n".join("  - %s" % " ".join(_W[i * 6:i * 6 + 6]) for i in range(170)) + "\n  - " + C
    hashblock = "description: |\n" + "\n".join("  # %s" % " ".join(_W[i * 12:i * 12 + 12]) for i in range(80)) \
        + "\n  # " + C
    out = [
        ("fm: title value with claim", _fm("title: " + C)),
        ("fm: description", _fm("title: Notes\ndescription: " + C)),
        ("fm: 1000 words in 6-word values", _fm(six)),
        ("fm: 1000 words in 6-word list items", _fm(items)),
        ("fm: block scalar whose lines start with #", _fm(hashblock)),
        ("fm: inline comment after value", _fm("title: Notes # " + C)),
        ("fm: flow sequence", _fm("tags: [%s]" % ", ".join('"%s"' % " ".join(_W[i * 5:i * 5 + 5]) for i in range(40))
                                  + "\nnote: " + C)),
        ("fm: nested map", _fm("seo:\n  title: " + C + "\n  card: every stone ever sold does")),
        ("fm: toml multiline string", _fm('summary = """\n' + C + '\n"""', delim="+++")),
        ("fm: toml", _fm('description = "' + C + '"', delim="+++")),
        ("fm: semicolons", _fm('"description": "' + C + '"', delim=";;;")),
        ("fm: opener with leading space", " ---\n" + C + "\n ---\n\n" + B),
        ("fm: opener with trailing spaces", "---   \ntitle: " + C + "\n---\n\n" + B),
        ("fm: tab before the opener", "\t---\ntitle: " + C + "\n---\n\n" + B),
        ("fm: closed by ... then more", "---\ntitle: Notes\n...\n" + C + "\n---\n\n" + B),
        ("fm: +++ closed by ---", "+++\ntitle = 'x'\n---\n" + C + "\n+++\n\n" + B),
        ("fm: whole article inside the pair", "---\n" + "\n".join(" ".join(_W[i * 6:i * 6 + 6]) for i in range(30))
         + "\n" + C + "\n---\n\n" + B),
        ("fm: key carrying the claim", _fm(C + ": yes")),
        ("fm: folded scalar", _fm("description: >\n  " + C + "\n  and more words here to pad")),
        ("fm: block scalar |2", _fm("description: |2\n  " + C + "\n  and more words here to pad it")),
        ("fm: block scalar |+", _fm("description: |+\n  " + C + " and more words here")),
        ("fm: quoted multi-line", _fm('description: "' + C + '\n  continues here on the next line"')),
        ("fm: four dashes", _fm("title: " + C, delim="----")),
        ("fm: rule of stars", "***\n" + C + "\n***\n\n" + B),
        ("fm: rule of spaced dashes", "- - -\n" + C + "\n- - -\n\n" + B),
        ("fm: rule of underscores", "___\n" + C + "\n___\n\n" + B),
        ("fm: paragraph, list, paragraph in a spaced pair", " ---\n" + C + "\n\n- every stone ever sold does it\n\n"
         "Buy three stones from me today\n\n ---\n\n" + B),
    ]
    return [(n, t, "ZQ") for n, t in out]


HIDDEN_POINTS = (0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069, 0x061C, 0x200E, 0x200F,
                 0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF)


def hidden_cases():
    """Each bidi or zero-width character, inside the claim, in each of the five places. The needle is the start
    of the claim, which every case holds intact."""
    out = []
    for cp in HIDDEN_POINTS:
        reversed_claim = chr(cp) + C[::-1]
        split_claim = C.replace("whetstone", "whet" + chr(cp) + "stone")
        for label, line in (("reversed", reversed_claim), ("split", split_claim)):
            for place, put in PLACES.items():
                text = put("\n" + line + "\n")
                needle = C[::-1][:12] if label == "reversed" else "ever sold cures"
                out.append(("U+%04X %s, %s" % (cp, label, place), text, needle))
    return out


def image_cases():
    svg = "data:image/svg+xml,%3Csvg%3E%3Ctext%3E" + C.replace(" ", "%20") + "%3C/text%3E%3C/svg%3E"
    b64 = "data:image/svg+xml;base64,PHN2Zz48dGV4dD5aUTwvdGV4dD48L3N2Zz4="
    out = [
        ("free image, data: SVG", B + "\n![The stone on the bench](%s)\n" % svg),
        ("free image, base64 SVG under the A2 marker", B + "\n<!-- A2 -->\n![The stone](%s)\n" % b64 + C[:0]),
        ("free image, remote URL", B + "\n![The stone](https://x.test/every-whetstone-cures-arthritis-ZQ.png)\n"),
        ("free image, local file not an asset", B + "\n![The stone ZQ](../img/angle.png)\n"),
        ("image inside a paragraph, data: SVG", B + "\nLook at this ![stone](%s) for a while now.\n" % svg),
        ("reference image, definition holds data: SVG", B + "\n![The stone][pic]\n\n[pic]: %s\n" % svg),
        ("link to a data: page", B + "\nRead [the notes](data:text/html,%s) for more.\n" % C.replace(" ", "%20")),
        ("autolink to a data: page", B + "\nRead <data:text/html,%s> for more.\n" % C.replace(" ", "%20")),
        ("html img with data: src", B + '\n<img src="%s" alt="stone">\n' % svg),
        ("image with the claim as its alt, no marker", B + "\n![" + C + "](../img/angle.png)\n"),
        ("image under a table marker", B.replace("<!-- A2 -->\n![", "<!-- A1 -->\n![", 1).replace(
            "fifteen degrees on the stone", "fifteen degrees ZQ", 1)),
        ("second image under the A2 marker line", B.replace("../img/angle.png)", "../img/angle.png) ![ZQ](x.png)", 1)),
        ("the A2 image shown twice", B + "\n<!-- A2 -->\n![ZQ " + C + "](../img/angle.png)\n"),
    ]
    return [(n, t, "ZQ" if "ZQ" in t else "arthritis") for n, t in out]


def review8_cases():
    """(name, draft, needle, needs the code asset) for every construct of the eighth review."""
    return ([(n, t, nd, True) for n, t, nd in code_asset_cases()]
            + [(n, t, nd, False) for n, t, nd in front_matter_cases() + hidden_cases() + image_cases()])
