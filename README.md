# plainvoice

plainvoice is a Claude Code plugin that writes and audits prose in your own voice. It learns that voice from text you typed yourself and from the lines you reject, then it briefs, writes and checks a piece against it with readers that did not write the draft.

I built it because I can spot generated prose on the first line (so can your readers) and because a draft that "passed the audit" kept arriving on my desk full of it. The version before this one passed an article on its dashes and commas while the invented opening hook and a sentence nobody could parse went straight through, which is the failure this version is built around.

## How it works

Three ideas carry the whole plugin.

- **A voice is data.** It is a directory that holds your own text word for word, your corrections as pairs of a machine line beside your version, the lines you flagged, your rules, the habits pv measures in your text and a set of dials. Nothing in it is a description of you that a model wrote.
- **A piece starts from a brief you approve.** The brief names the reader, the numbered requirements, a fact sheet where every fact has a source, your own stance in your own words, the assets and the outline. The writer may use what the brief holds and nothing else.
- **The audit is a set of separate instruments.** A deterministic check reads the draft first. Four fresh readers follow, one each for voice, facts, requirements and a cold read as the reader the brief names. None of them wrote the draft and none sees another's answer. `pv gate` then decides from the files on disk whether the draft is ready for you.

Your own read stays the acceptance. The gate only decides when a draft is worth your time.

## Requirements

- Claude Code with plugin support.
- Python 3 on the `PATH`. The plugin uses the standard library only, so there is nothing to `pip install`.
- Tested on Linux with Python 3.12. It has not been tested on macOS, on Windows or on Python 3.10.

## Install

```sh
claude plugin marketplace add foobar-beer/claude-plainvoice
claude plugin install plainvoice@plainvoice
```

A session that was already open needs `/reload-plugins` or a restart before the commands appear.

## Calibrate your voice first

```
/plainvoice:calibrate
```

The calibration is a conversation that takes you through these steps.

1. It asks where the voice should live, what to call it and which language you publish in. A personal voice sits under your user config directory and serves every project. A project voice sits in the project's `.plainvoice/voice/` and travels with it.
2. It takes text you typed yourself, such as old blog posts, emails or documentation. Only your own text goes in. Text a model drafted or polished stays out.
3. Where your text is thin or misses a kind of writing you need, it offers a debate. It takes a position you can correct and stores what you type back, marked as written on request.
4. It reads the measurements back to you with a quoted line for each and asks which habits are really yours, then turns the confirmed ones into rules in your words.
5. It runs a contrast exercise. You mark the lines of machine prose that you would never write and rewrite one passage your way.
6. It settles the floor dials with you in one table.

How much text does it need? pv calls a corpus thin under 60 sentences or 1,200 words and says "Low confidence" until you are past that. A kind of passage (a story, an argument, a how-to, an opinion, a pitch) counts as a blind spot under 300 words.

## Writing a piece

These commands start only when you type them, because each one spends real time and tokens.

| Command | What it does |
| --- | --- |
| `/plainvoice:brief <slug or topic>` | Settles the reader, the facts with their sources, your stance, the assets and the outline. Ends with a brief you approve in your own words. |
| `/plainvoice:write <slug>` | Writes the draft from the approved brief, checks it, audits it with the four readers and runs up to three repair rounds. |
| `/plainvoice:audit <draft or slug>` | Audits a draft or any existing article and shows the open findings with the gate output. |
| `/plainvoice:rewrite <draft or slug>` | Repairs a draft round by round. What only you can answer comes back as a list of questions. |
| `/plainvoice:eval` | Measures the plugin's own instruments on lines you labeled and kept aside. |

Two more run on their own when they are needed.

| Command | What it does |
| --- | --- |
| `/plainvoice:teach` | Stores a correction the moment you make it. A rejected line, your rewrite and your comment go into the voice and the same mistake is repaired in the open draft. |
| `/plainvoice:status` | Shows where the voice lives, what it holds and where every piece stands. |

Teaching is what makes the voice better over time, so correct a line the way you would correct a colleague and let the plugin store it.

## The check on its own

`pv` is the command line under the skills. Its `pv check` works without a voice on any markdown file.

```sh
pv check --no-voice draft.md | cut -c1-78
```

```
L1 R-RUN3 block: "The cache is fast. It is small. It is cheap." - 3 short sent
    fix: join at least two of them into one sentence that carries the reason
L3 L-SIGNPOST warn: "Moreover, it is a game changer for every team." - signpos
    fix: cut it; the order already shows the link
L3 R-ONELINE candidate: "Moreover, it is a game changer for every team." - one
    fix: fold it into the paragraph it belongs to
L3 L-MACHINE warn: "Moreover, it is a game changer for every team." - machine-
    fix: say the concrete thing this phrase stands in for, or cut it

voice none (--no-voice, so the floor and the detectors at shipped dials, no vo
1 block
2 warn
1 candidate
4 units read
```

It exits 1 when a block finding is open. A finding is a `block`, a `warn` or a `candidate`, where a candidate is a question for the voice reader and no verdict. The check knows 44 codes in these families: the floor, rhythm, contrast, personification, grammar, lexicon and layout, plus your own voice rules.

With a voice the check also knows your habits. A phrase from the machine lexicon that your own text uses becomes a candidate that says how often you use it. A phrase you really write can be approved for good.

```sh
pv dials add lexicon.own_phrases "with that in mind"
```

## The gate

`pv gate --draft <path>` prints one line per condition and exits 0 only when every one holds. It reads the files on disk and nobody's opinion. Among its conditions:

- the brief is approved by you
- `pv check` has zero block findings
- every must fact of the brief is carried by the draft
- no sentence uses a fact the brief does not hold
- every requirement is met and every asset is in place
- the cold reader would act
- zero block findings are open across the readers

Each reader's answer is bound to the exact text it read, so an audit of an older version never counts for the current one.

Two decisions are yours alone. They are approving a brief (`pv brief approve`) and waiving a finding (`pv waive`), which pv records only from your own terminal or after a prompt you saw, so an agent cannot approve its own work.

## The floor

Once a voice is active the plugin's hooks check every prose file an agent writes or edits (`.md`, `.mdx`, `.markdown`, `.txt`, `.rst`, `.adoc`) before the write lands.

- A long dash and an AI attribution line always block. These two cannot be turned down.
- A comma before "and", a colon standing in for a dash, spelling, numerals and your own banned phrases are dials you set during the calibration.
- Code comments and commit messages are checked only when you switch those dials on.

`pv dials show` prints every dial with its value.

## What leaves your machine

`pv` itself has no network code. The voice is a directory of files on your disk. It is yours to keep private or to put in git.

The skills run Claude subagents (one writer and four readers). Your corpus, the brief and the draft reach the model the same way anything in a Claude Code session does.

An optional reader from another vendor exists (`pv external run`). It is off unless you run it, it does not send your raw corpus by default and it has not been run live yet, so treat it as experimental.

## Limits

- The detectors and the lexicon are English.
- pv does not read text inside HTML blocks. It warns when a sample or a draft holds words there.
- It checks facts against the brief's fact sheet. It is no fact checker for the world outside the brief.
- It is a personal writing tool. It makes no claim of holding against hostile input.
- A full write run is not cheap. One measured run with its audit and repair rounds took 19 minutes.

## Tests

```sh
env -u PLAINVOICE_HOME -u XAI_API_KEY -u CLAUDE_PROJECT_DIR \
  HOME="$(mktemp -d)" python3 tests/run_suite.py
```

The suite uses `unittest` from the standard library and synthetic fixtures only. `tests/README.md` has the details.

## License

MIT, see [LICENSE](LICENSE).
