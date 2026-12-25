# brief.json format

The brief lives at `<project>/.plainvoice/pieces/<slug>/brief.json`, beside the `piece.json` that `pv piece new` creates. Write it with the Write tool and edit it with the Edit tool, then run `pv brief validate --piece <slug>` after every change. Any change after approval clears the approval, so the author approves again.

## Shape

```json
{
  "schema": "plainvoice.brief.v1",
  "working_title": "<a plain working title>",
  "publication": "<where the piece appears>",
  "register": "<one of the registers in voice.json>",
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
  "requirements": [
    {"id": "Q1", "text": "<the author's words>", "kind": "content|structure|asset|ban|tone", "origin": "author"}
  ],
  "facts": [
    {"id": "F1", "claim": "<the claim>",
     "source": {"type": "doc|run|author|web", "ref": "<path, command, url or 'conversation'>", "quote": "<the exact quoted line or output>"},
     "verified": true, "how": "<how it was checked>"}
  ],
  "assets": [
    {"id": "A1", "kind": "screenshot|diagram|table|code|chart", "purpose": "<why the reader needs it>",
     "shows": "<what it shows>", "near": "<section id or heading>", "capture": "<how to capture or draw it>",
     "path": "<file path for an image or chart, empty for a table, list or code block>", "status": "planned|ready"}
  ],
  "outline": [
    {"id": "S1", "heading": "<heading>", "purpose": "<what the section does for the reader>", "facts": ["F1"], "assets": ["A1"]}
  ],
  "avoid": ["<anything the piece must stay away from>"],
  "approval": null
}
```

## Rules the skills hold to

- A fact with source type `author` carries the author's own wording in `quote`, copied from what they typed in this conversation.
- A fact with source type `doc` carries the file path in `ref` and the quoted line in `quote`. One with source type `run` carries the command in `ref` and its actual output in `quote`. One with source type `web` carries the URL in `ref` and the quoted passage in `quote`.
- A claim nobody could source stays in the sheet with `"verified": false` and is named to the author. Any sentence that uses it blocks the gate.
- `approval` is written only by `pv brief approve`. Leave it `null` when you write the file.

## Synthetic example of one fact and one asset

```json
{"id": "F2", "claim": "A worn chain usually wears the cassette faster.",
 "source": {"type": "doc", "ref": "docs/drivetrain-guide.md", "quote": "A stretched chain wears the cassette faster in most cases."},
 "verified": true, "how": "Read the quoted line in the guide."}
```

```json
{"id": "A1", "kind": "table", "purpose": "The reader compares the cost of replacing one part against both.",
 "shows": "Chain only, cassette only and both, with part prices and labor time.", "near": "S3",
 "capture": "Prices from the author's last order, labor time from the author.", "path": "", "status": "planned"}
```
