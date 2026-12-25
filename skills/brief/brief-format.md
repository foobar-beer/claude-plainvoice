# brief.json format

The brief lives at the path `pv brief path --piece <slug>` prints, beside the `piece.json` that `pv piece new` creates. Write it with the Write tool and edit it with the Edit tool, then run `pv brief validate --piece <slug>` after every change. `pv brief validate` prints one line per problem (`error: ...` or `warning: ...`), then the approval state on a line that starts with `approval`, then the brief path with `valid` or `invalid` and the counts. The approval line reads `approval: approved` with the date and the author's words, `approval: none`, or `approval: does not count` with the reason. Any change to the brief after approval clears the approval, which `pv brief validate` reports as `approval cleared`, so the author approves again.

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
    "uses_today": "<what they use or do today>",
    "wants": "<what they want from the piece>",
    "acts_when": "<what would make them act>",
    "insulted_by": ["<what would insult them>"],
    "not_for": ["<who the piece is not for>"]
  },
  "goal": "<what the piece is for, in one sentence>",
  "call_to_action": "<what the reader is asked to do>",
  "angle": "<the angle in one sentence>",
  "stance": [
    {"id": "O1", "text": "<an opinion of the author's, in their own words>"}
  ],
  "requirements": [
    {"id": "Q1", "text": "<the author's words>", "kind": "content|structure|asset|ban|tone", "origin": "author"}
  ],
  "facts": [
    {"id": "F1", "claim": "<the claim>", "weight": "must|may",
     "source": {"type": "doc|run|author|web", "ref": "<path, command, url or 'conversation'>", "quote": "<the quoted line or output>"},
     "verified": true, "how": "<how it was checked>"}
  ],
  "assets": [
    {"id": "A1", "kind": "screenshot|diagram|table|list|code|chart", "purpose": "<why the reader needs it>",
     "shows": "<what it shows>", "near": "<outline id or heading>", "capture": "<how to capture or draw it>",
     "path": "<file path, or empty for an asset that lives in the draft>", "status": "planned|ready"}
  ],
  "outline": [
    {"id": "S1", "heading": "<heading>", "purpose": "<what the section does for the reader>", "facts": ["F1"], "assets": ["A1"]}
  ],
  "avoid": ["<anything the piece must stay away from>"],
  "approval": null
}
```

<!-- shape pending: person, priority, stance, weight and origin derived with from on requirements and audience entries. pv does not check these yet and their final form may differ. Today pv brief validate warns that person, priority and stance are unknown keys and ignores them, passes weight and from without comment and rejects origin derived as an error. -->

## What pv requires today

- `schema` is `plainvoice.brief.v1`. `working_title`, `publication`, `register`, `goal`, `call_to_action` and `angle` are strings that are not empty. When the voice records registers, `register` must be one of them. When it records none, any name is accepted.
- `length` holds whole numbers with `min` above 0 and at most `max`. The gate compares it with pv's own word count of the draft, which counts every unit `pv segment` finds and leaves out quoted blocks and code.
- `audience` holds `who`, `knows`, `uses_today`, `wants` and `acts_when` as strings that are not empty. `insulted_by` and `not_for` are lists of strings that are not empty.
- `requirements` holds at least one entry, with ids like `Q1` and `Q2` that may leave gaps but never repeat. Each has `text`, a `kind` from the list above and `origin` `author`. <!-- shape pending: origin derived with a from quote -->
- `facts` holds at least one entry, with ids like `F1`. Each has a `claim`, `verified` as true or false and a `source` with `type`, `ref` and `quote`.
  - A fact of source type `author` always carries the author's own words in `quote`.
  - `verified` true means you checked the claim against its source in this session. A verified fact needs a `quote` and a `how`.
  - For a verified `doc` fact, `ref` is a path relative to the project or an absolute path. pv confirms that `quote` appears in the file. The match ignores differences of whitespace, so a quote may span a line break in the file. Copy the words exactly otherwise.
  - `verified` false is allowed. pv warns about it and any sentence that uses the fact blocks the gate.
- `assets` may be empty. Ids look like `A1`. Each has a `kind` from the list above and `purpose`, `shows`, `near` and `capture` as strings that are not empty. A `screenshot` always names its image file in `path`. Any other kind with an empty `path` lives in the draft as a block. A `path` is relative to the project and stays inside it.
- `outline` ids look like `S1`. Each section has a `heading` and a `purpose`. Its `facts` and `assets` name only ids the brief defines. pv warns about a fact or asset no section uses and about an asset whose `near` is no outline id or heading.
- `avoid` is a list of strings, which may be empty.
- `approval` stays `null` in a brief you write, because only `pv brief approve` writes it and an approval written by hand does not count.
- An approval quote, like a waiver quote, holds at least three different words of the author's own.

## Synthetic example of one fact, one stance item and one asset

```json
{"id": "F2", "claim": "A worn chain usually wears the cassette faster.", "weight": "must",
 "source": {"type": "doc", "ref": "docs/drivetrain-guide.md", "quote": "A stretched chain wears the cassette faster in most cases."},
 "verified": true, "how": "Read the quoted line in the guide."}
```

```json
{"id": "O1", "text": "Shops sell you a cassette you did not need because nobody checks the chain first."}
```

```json
{"id": "A1", "kind": "table", "purpose": "The reader compares the cost of replacing one part against both.",
 "shows": "Chain only, cassette only and both, with part prices and labor time.", "near": "S3",
 "capture": "Prices from the author's last order, labor time from the author.", "path": "", "status": "planned"}
```
