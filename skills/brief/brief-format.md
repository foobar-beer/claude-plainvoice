# brief.json format

The brief lives at the path `pv brief path --piece <slug>` prints, beside the `piece.json` that `pv piece new` creates. Write it with the Write tool and edit it with the Edit tool, then run `pv brief validate --piece <slug>` after every change. `pv brief validate` prints the approval state on its first line, then one line per problem (`error: ...` or `warning: ...`), then the brief path with `valid` or `invalid` and the counts. The approval line reads `approval: approved` with the date and the author's words, `approval: none` or `approval: does not count` with the reason. Any change to the brief after approval clears the approval, which `pv brief validate` reports as `approval cleared`, so the author approves again. `pv brief show --piece <slug>` prints the whole brief as markdown, with the approval state and the count of items in the author's own words against items an agent derived.

## Shape

```json
{
  "schema": "plainvoice.brief.v1",
  "working_title": "<a plain working title>",
  "publication": "<where the piece appears>",
  "register": "<one of the registers in the voice>",
  "person": "first|second|impersonal",
  "priority": ["voice", "facts", "length"],
  "length": {"min": 900, "max": 1400},
  "audience": {
    "who": "<who reads it>",
    "knows": "<what they already know>",
    "does_not_know": ["<a term, tool or mode the piece names that they have never met>"],
    "uses_today": "<what they use or do today>",
    "wants": "<what they want from the piece>",
    "acts_when": "<what would make them act>",
    "insulted_by": ["<what would insult them>"],
    "not_for": ["<who the piece is not for>"],
    "origin": "author|derived",
    "from": "<the author's words it was written from, only when derived>"
  },
  "goal": "<what the piece is for, in one sentence>",
  "call_to_action": "<what the reader is asked to do>",
  "angle": "<the angle in one sentence>",
  "stance": [
    {"id": "O1", "claim": "<the opinion, stated plainly>", "quote": "<the author's own words>", "ref": "conversation"}
  ],
  "requirements": [
    {"id": "Q1", "text": "<the author's words>", "kind": "content|structure|asset|ban|tone", "origin": "author"},
    {"id": "Q2", "text": "<your wording>", "kind": "content|structure|asset|ban|tone", "origin": "derived", "from": "<the author's words it was written from>"}
  ],
  "facts": [
    {"id": "F1", "claim": "<the claim>", "weight": "must|may",
     "source": {"type": "doc|run|author|web", "ref": "<path, command, url or 'conversation'>", "quote": "<the quoted line or output>"},
     "verified": true, "how": "<how it was checked>"}
  ],
  "assets": [
    {"id": "A1", "kind": "screenshot|diagram|table|list|code|chart", "purpose": "<why the reader needs it>",
     "shows": "<what it shows>", "near": "<outline id or heading>", "capture": "<how to capture or draw it>",
     "path": "<file path, or empty for an asset that lives in the draft>", "status": "planned|ready"},
    {"id": "A2", "kind": "code", "purpose": "<why the reader needs it>", "shows": "<what it shows>", "near": "S2",
     "capture": "<where the lines come from>", "path": "", "status": "planned",
     "content": "<the lines of the block exactly>", "source": {"ref": "<file in the project>", "quote": "<the same lines in that file>"}}
  ],
  "outline": [
    {"id": "S1", "heading": "<heading>", "purpose": "<what the section does for the reader>", "facts": ["F1", "O1"], "assets": ["A1"]}
  ],
  "avoid": ["<anything the piece must stay away from>"],
  "approval": null
}
```

## What pv requires

- `schema` is `plainvoice.brief.v1`. `working_title`, `publication`, `register`, `goal`, `call_to_action` and `angle` are strings that are not empty. When the voice records registers, `register` must be one of them. When it records none, any name is accepted.
- `length` holds whole numbers `min` and `max`, each between 1 and 100000, with `min` at most `max`. The gate compares it with pv's own word count of the draft, which counts every unit `pv segment` finds and leaves out quoted blocks and code.
- `audience` holds `who`, `knows`, `uses_today`, `wants` and `acts_when` as strings that are not empty. `insulted_by` and `not_for` are lists of strings that are not empty. `does_not_know` is optional, a list of one-line entries of at most 200 characters, each a term, tool or mode the piece names that the reader has never met. The writer pack and the cold pack show it beside `knows`, so the writer introduces each one and the cold reader reads as someone who does not know it. `origin` is optional on the audience and counts as `author` when it is left out.
- `origin` sits on requirements and the audience only. It is `author` for the author's own words, with no `from`. It is `derived` for an agent's wording of something the author said, with `from` quoting what they said in at least three different words. Approving the brief makes a derived item the author's. A fact carries no `origin`, since its `source` says where it comes from. pv rejects a fact that carries one.
- `person` is `first`, `second` or `impersonal`. It is the person the piece narrates in. How steps address the reader in an instructional piece is a `structure` requirement of its own, imperatives to the reader by default. When it is left out, pv warns that the writer cannot tell whether "I" is wanted.
- `priority` lists `voice`, `facts` and `length` once each. The first holds longest and the last gives way first. Left out, it is `["voice", "facts", "length"]`.
- `requirements` holds at least one entry, with ids like `Q1` and `Q2` that may leave gaps but never repeat. Each has `text`, a `kind` from the list above and an `origin`. An instructional piece, one whose call to action asks the reader to carry out steps, carries the derived requirement "a reader can carry out each step with what the article gives them" with kind `content`, once the author confirms it.
- `stance` is optional. Its ids look like `O1`. Each item has the opinion in `claim` and the author's own words in `quote`, at least three different words, plus an optional `ref` saying where the author said it. A stance item carries no `weight`, since the writer always uses it. pv rejects a stance item that carries one. A sentence of the draft may rest on a stance id the way it rests on a fact id.
- `facts` holds at least one entry, with ids like `F1`. Each has a `claim`, `verified` as true or false and a `source` with `type`, `ref` and `quote`. `weight` is `must` or `may` and counts as `must` when it is left out. A `may` fact can be left out of the draft for length. The gate fails when a `must` fact is missing from it.
  - A fact of source type `author` always carries the author's own words in `quote`.
  - `verified` true means you checked the claim against its source in this session. A verified fact needs a `quote` and a `how`.
  - A `source.ref` never starts with `~`, since pv never expands it.
  - For a verified `doc` fact, `ref` is a path relative to the project or an absolute path. pv confirms that `quote` appears in the file. The match ignores differences of whitespace, so a quote may span a line break in the file. Copy the words exactly otherwise.
  - `verified` false is allowed. pv warns about it and any sentence that uses the fact blocks the gate.
- `assets` may be empty. Ids look like `A1`. Each has a `kind` from the list above and `purpose`, `shows`, `near` and `capture` as strings that are not empty. A `screenshot` always names its image file in `path`. Any other kind with an empty `path` lives in the draft as a block. A `path` is relative to the project and stays inside it.
  - A `code` asset is a fenced block whose text the brief holds. So is a `chart` or `diagram` with an empty `path`. It carries `content`, the lines of the block exactly as the draft shows them. It may carry `source` with `ref` and `quote`, where pv finds the quote in the file the way it does for a fact. A code asset with no `content` fails validation. One with no `source` draws a warning that its content rests on the author's word. No other asset carries `content` or `source`.
  - In the draft the block sits under its marker comment, in a fence whose opening backticks carry at most one word, the language. The gate compares the fence with `content` after line endings and trailing spaces and fails on the first line that differs. The brief sha covers `content`, so a change to it needs a new approval.
- `outline` ids look like `S1`. Each section has a `heading` and a `purpose`. Its `facts` and `assets` name only ids the brief defines. `facts` takes fact ids (F) and stance ids (O), so every stance item is routed to the section that carries it. pv warns about a `must` fact, a stance item or an asset no section uses and about an asset whose `near` is no outline id or heading. A `may` fact may sit in a section or in none.
- `avoid` is a list of strings, which may be empty.
- `approval` stays `null` in a brief you write, because only `pv brief approve` writes it and an approval written by hand does not count.
- An approval quote, like a waiver quote, holds at least three different words of the author's own.
- No string may hold a control or invisible character, since the author approves what `pv brief show` displays and such a character would hide text from that view. Six fields may span lines and hold a newline or a tab: `facts[].source.quote`, `stance[].quote`, `assets[].shows`, `assets[].capture`, `assets[].content` and `assets[].source.quote`. Every other field is one line.

Some warnings speak to the substance of the brief rather than its form.

- A first-person brief with neither a fact of source type `author` nor a stance item draws "nothing of the author's own to say, the draft will read as a paraphrase of its sources".
- Fewer than 25 words of length per `must` fact draws "N must facts in at most M words leaves K words per fact; mark some may or raise the length".
- A brief whose facts are all `may` draws "no fact is required, so the gate checks none; make the facts the piece cannot do without must".

Each of the three call-outs prints wherever the brief is used. `pv brief validate` prints it as a warning, `pv brief approve` prints it on its second line as `NOTE`, the writer pack prints it as `NOTE` under its first line and `pv gate` prints it as `INFO`.

A brief that fails validation stops every pv command for the piece. Each one exits 1 and prints `pv: the brief of piece <slug> does not pass validation, so pv reads nothing from it` with the errors, until `pv brief validate` passes. The first line of the writer pack is either `THE BRIEF IS NOT APPROVED. This pack is for a trial only and no gate can pass.` or `Brief approved by the author, sha <sha>. The words of the approval are in the brief below.`

A piece draft holds no front matter and no byte order mark. It starts with its title, since the publication's metadata lives in the brief.

## Synthetic example of one fact, one stance item and two assets

```json
{"id": "F2", "claim": "A worn chain usually wears the cassette faster.", "weight": "must",
 "source": {"type": "doc", "ref": "docs/drivetrain-guide.md", "quote": "A stretched chain wears the cassette faster in most cases."},
 "verified": true, "how": "Read the quoted line in the guide."}
```

```json
{"id": "O1", "claim": "Shops replace cassettes that did not need it because nobody checks the chain first.",
 "quote": "they sell you a cassette because nobody bothered to check the chain", "ref": "conversation"}
```

```json
{"id": "A1", "kind": "table", "purpose": "The reader compares the cost of replacing one part against both.",
 "shows": "Chain only, cassette only and both, with part prices and labor time.", "near": "S2",
 "capture": "Prices from the author's last order, labor time from the author.", "path": "", "status": "planned"}
```

```json
{"id": "A2", "kind": "code", "purpose": "The reader copies the wear limits into the shop's checklist.",
 "shows": "The two wear limits as the checklist file holds them.", "near": "S3",
 "capture": "Copied from the checklist file.", "path": "", "status": "planned",
 "content": "[chain]\nreplace_at = 0.75\nreplace_cassette_at = 1.0\n",
 "source": {"ref": "docs/checklist.ini", "quote": "[chain]\nreplace_at = 0.75\nreplace_cassette_at = 1.0"}}
```
