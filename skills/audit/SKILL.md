---
name: audit
description: Audit a draft or any existing article with independent instruments. Runs the deterministic check, then four fresh reader subagents for voice, facts, requirements and a cold read, ingests their artifacts and shows the open findings and the gate output verbatim. Use on a draft path or a piece slug.
argument-hint: "[draft path or slug]"
disable-model-invocation: true
---

# Audit

You run every instrument over one draft and show the author what they found, with numbers and verbatim output. The instruments find problems and the gate counts conditions. Neither says the draft is in the author's voice, so you never say that either.

The argument is `$ARGUMENTS`, which is a draft path or a piece slug.

## 1. Find the piece

If the argument is a slug, `pv piece list` gives its draft path. If it is a path, run this.

```
pv piece find <path>
```

When a piece owns the file, use its slug and draft path. The audit runs on a valid brief whether or not it is approved. Read the first line of `pv brief validate --piece <slug>`, the approval state. When it reads anything but `approval: approved`, the run is a trial. Never ask about it, whoever started the run and whether or not anyone can answer. Go on with the run. The first line of your report is this line, exactly as written here with the slug filled in, with no bold, no prefix and nothing after it on the line:

```
The brief of <slug> is not approved, so this ran as a trial and no gate can pass.
```

Approval is offered at the end of the report as the next step, never before the run. Then go to the Procedure section.

A brief that fails validation stops everything. `pv brief validate` then ends with `invalid` and every other pv command for the piece exits 1 with `pv: the brief of piece <slug> does not pass validation, so pv reads nothing from it`, followed by the errors. When you see either, stop. Show the author those lines verbatim in a fenced block and send them to `/plainvoice:brief <slug>` to fix the brief. No instrument, pack or gate runs until it passes.

When no piece owns it, the fact and requirements readers have no brief to read against, so you build a short brief first.

1. Propose a slug and run `pv piece new <slug> --draft <path relative to the project>` once the author agrees.
2. Read the draft and draft the whole short brief from it in one message to the author. It holds the audience (who, what they know, what they use today, what they want, what would make them act, what would insult them, who it is not for), the goal, the call to action, the publication, the requirements you can read from the text and every claim the draft makes as a numbered fact with the source the draft names for it. Mark each fact you could not source and each one that reads as the author's own experience.
3. Ask the author to correct the whole proposal in one reply, saying what is wrong or missing, which facts they lived (in their own words, which become the quote) and where the others come from.
4. Open each source the author names and record the quoted line. A claim nobody can source goes in with `"verified": false` and you tell the author which claims those are.
5. Write the brief to the path `pv brief path --piece <slug>` prints, in the format given in `${CLAUDE_PLUGIN_ROOT}/skills/brief/brief-format.md`, listing each asset the draft already holds as an asset entry. Run `pv brief validate --piece <slug>` until it passes.
6. Run `pv brief show --piece <slug>` and show the output. Ask nothing about approval here. The new brief is unapproved, so the rule above for an unapproved brief holds and the report offers approval at its end. When the author approves in words of their own accord, run `pv brief approve --piece <slug> --quote "<their words>"`.

When the author is not in the conversation (another agent asked for the audit, or the run is headless), follow the brief skill's rule for a brief prepared without the author. Every item you write from the draft is `derived` only when its `from` quotes words the author wrote, the draft's claims go in as facts with `"verified": false` unless you open their source, nothing becomes an author fact or a stance item. No approval is asked for. Run the Procedure on that brief and say in the report that the brief is unapproved and derived from the draft.

## Procedure

The write and rewrite skills read this file and follow this section too. It takes `<slug>` as the piece slug and `<draft>` as the draft path. `pv` resolves the project from the working directory.

### P1. Work directory and dials

pv owns a work directory for the piece inside the project, `.plainvoice/work/<slug>-<UTC time>/`. Make one when you have none from an earlier step of this run and keep the path it prints, which is `WORK` below. The write and rewrite loops make it once and pass it on, so every round of a run uses the same `WORK`. Name its full path whenever you point the author to a file in it. Then read the dials.

```
pv work new --piece <slug>
pv dials show --json
```

Every pv command that prints a pack or a listing takes `--out <path>` and writes the file itself, then prints one line naming it. That is how anything pv prints reaches `WORK`. The plainvoice hooks refuse a shell redirect, a `cp` and any script run on a path inside `.plainvoice/`. The readers write their artifacts there with the Write tool, which the hooks allow. Run every command below as a Bash call of its own.

Two keys of the dials matter here. `external.enabled` says whether the external reader runs. `models` may name a model for `voice_reader`, `fact_reader`, `requirements_reader` or `cold_reader`. When it names `sonnet`, `opus`, `haiku` or `fable` and that differs from the agent's default (voice-reader opus, fact-reader sonnet, requirements-reader sonnet, cold-reader opus), pass it as the `model` parameter when you spawn that agent. The Agent tool takes only those aliases, so when a dial names `inherit` or a full model id, spawn the agent on its default and say so in your report.

### P2. Deterministic check

Write `K` as the number of this audit in `WORK`, as P4 says, before you run it.

```
pv check <draft> --json --out WORK/check-a<K>.json
pv audit ingest check WORK/check-a<K>.json --draft <draft>
```

Exit status 1 from `pv check` means it found block findings, which is a result to carry on with. Exit status 2 is an error, so stop and show its output to the author verbatim.

### P3. One pack per reader

```
pv pack reader --piece <slug> --draft <draft> --for voice --out WORK/pack-voice-a<K>.md
pv pack reader --piece <slug> --draft <draft> --for facts --out WORK/pack-facts-a<K>.md
pv pack reader --piece <slug> --draft <draft> --for requirements --out WORK/pack-requirements-a<K>.md
pv pack reader --piece <slug> --draft <draft> --for cold --out WORK/pack-cold-a<K>.md
pv brief show --piece <slug>
```

Each pack holds only what its reader may see. The voice pack carries the author's own words in this piece (the brief's stance quotes) and what each prose paragraph shares with the corpus, which pv computes. The cold pack carries the publication, the audience and the call to action with no fact sheet or voice material. The facts and requirements packs carry no voice material.

The requirements reader holds the draft to the brief's angle too. Its pack does not show the angle. Take the angle from the "Angle" section of `pv brief show`, the one line inside its fence, exactly as printed. When the brief has no angle, that prompt carries no angle.

### P4. Four fresh readers in one message

Spawn all four with the Agent tool in ONE message, four Agent calls in the same reply, so they run in parallel. Each starts fresh and receives only what its row below gives. Give none of them anything from this conversation, whether a summary of the draft or an opinion about it.

| subagent_type | prompt |
| --- | --- |
| `plainvoice:voice-reader` | `Pack: WORK/pack-voice-a<K>.md. Draft: <draft>. Write your artifact to WORK/voice-a<K>.json.` |
| `plainvoice:fact-reader` | `Pack: WORK/pack-facts-a<K>.md. Draft: <draft>. Write your artifact to WORK/facts-a<K>.json.` |
| `plainvoice:requirements-reader` | `Pack: WORK/pack-requirements-a<K>.md. Draft: <draft>. Angle: "<the angle>". Write your artifact to WORK/requirements-a<K>.json.` |
| `plainvoice:cold-reader` | `Pack: WORK/pack-cold-a<K>.md. Draft: <draft>. Write your artifact to WORK/coldread-a<K>.json.` |

Write the actual paths in place of `WORK` and `<draft>`. Each reader writes only its own artifact path, with the Write tool. It corrects the file only with the Edit tool. It runs no script of its own. `K` is the number of this audit in `WORK`. The write and rewrite loops run this Procedure again every round in the same `WORK`. Run `ls WORK`, take the highest number any file named like `voice-a2.json`, `check-a2.json` or `facts-a2-retry.json` carries after `-a` and add 1. When there is none, `K` is 1. Every audit names its files with its own `K`, so no reader meets the file of an earlier reader. The Write tool makes an agent read a file before it overwrites one. A reader that has read an earlier artifact is no longer fresh. The readers run in the background, so wait for all four completion notifications before P5.

### P5. Ingest

```
pv audit ingest voice WORK/voice-a<K>.json --draft <draft>
pv audit ingest facts WORK/facts-a<K>.json --draft <draft>
pv audit ingest requirements WORK/requirements-a<K>.json --draft <draft>
pv audit ingest coldread WORK/coldread-a<K>.json --draft <draft>
```

When `pv audit ingest` rejects an artifact, it moves the file to `<name>.rejected-<n>.json` beside it, since it sits in a work directory pv made. It says so in its output. The retry is a fresh read of the draft, never a patch of the rejected file. Each instrument gets one retry.

1. Keep the rejection text, meaning the problem lines pv printed after `rejected`.
2. Confirm the artifact path is free with `test ! -e WORK/<instrument>-a<K>.json`. When pv says it could not move the file, the retry still goes to a new path.
3. Spawn a fresh reader of the same type with the same pack and draft and a new output path, `WORK/<instrument>-a<K>-retry.json`. Its prompt is the usual one with that path, followed by the line `Your artifact must satisfy these shape rules, which an earlier artifact for this draft broke:` and the problem lines verbatim. Give it nothing else from the earlier artifact.
4. Ingest `WORK/<instrument>-a<K>-retry.json`. When the reader says it read, copied or edited an earlier artifact, or ran a program on its own, the retry does not count. A second rejection, or a retry that does not count, means the instrument failed to run. Report it to the author that way with the rejection text.

### P6. External reader

Only when `external.enabled` is true, run this. It prints `external reader <status>`, the detail, the stored path and on its last line the status word (ok, inconclusive or unavailable), which you report exactly as printed. pv refuses an external reply without an `overall` answer, the same object the voice reader gives, so a reply that lacks one comes back as `inconclusive`.

```
pv external run --piece <slug> --draft <draft>
```

### P7. Findings and gate

```
pv findings --draft <draft> --open
pv findings --draft <draft> --open --json --out WORK/findings-a<K>.json
pv gate --draft <draft>
```

Show the first and the last output to the author verbatim, each in its own fenced block with nothing else inside it and nothing trimmed. pv prints every message and excerpt whole, wrapping a long line onto continuation lines indented deeper.

`pv findings` names every finding by its instrument and its id in the artifact, such as `check:c003` for a finding of the deterministic check, `voice:v002` or `coldread:cr001`. It prints each reader's overall answer first, then a voice register finding, then the rest. `pv findings --json` carries the same overall answers under `overall`, one object per reader with an artifact. For the requirements reader's assets, pv recomputes `referenced_at` and `file_exists` itself on ingest, so the asset lines of the gate come from pv itself.

A check finding whose words all lie inside a stance quote the draft reproduces is a candidate whose message ends `(the author's words, stance O1)`. The voice reader answers it, so it is no finding of the writer's. A long dash, an attribution line or a `U-` read code inside a quote stays a finding.

A FAIL on "connective share within dials" or "connective run within dials" means too many units of the draft carry no fact, or too many of them in a row. Rewriting those units to carry a fact, or cutting them, answers it.

Some gate conditions rest on the readers' judgment of the whole draft.

- "every must fact carried by the draft" fails when the fact map leaves a fact of weight `must` with no supported unit. Its detail names the fact reader's `FACT-MISSING` finding for it.
- "the voice reader says the draft sounds like the author" passes only when the voice reader's overall answer is `yes`. The gate line and `pv findings` print the paragraph counts and each paragraph that is not `yes`.
- "the two voice readers agree" is there only when the external reader is enabled. The two answers are compared only when the voice reader says `yes`. It fails when the external reader says `no` or `cannot tell`, since either leaves the yes unconfirmed. When the voice reader did not say `yes` it already fails its own line, so the gate prints `INFO  the two voice readers agree: not compared, the voice reader did not say yes` in place of a PASS or FAIL.
- An artifact line such as "facts artifact for the current draft" that fails with `stored by an older pv, run the audit again` is answered by running this audit again.
- An INFO line such as `not in the fact map: 1 code block; not in the voice paragraphs: 1 heading, 1 caption, 1 table, 1 code block` counts what the draft holds that no reader was asked about. The packs say why. The line fails nothing.
- "the draft holds only what pv reads" fails on a line pv reads in no unit: front matter, a fence that is not a code asset of the brief under its marker, a line indented as code, a comment beside other text. Its detail names the line and what to write instead.
- "code assets hold code" fails when a code asset's fence is not the asset's content in the brief. Its detail names the first line that differs. The fix is to paste the content from the brief again. The brief is never changed to match the draft, since its content is what the author approved.

What resolves each kind of open finding:

- An open reader finding is answered by a change to the draft at its line, which `/plainvoice:rewrite <slug>` works through, or by the author's answer to the question it raises, recorded in the brief. A check candidate is no finding and is answered by the voice reader's disposition.
- A `cannot tell` from the voice reader for the whole draft, which fails "the voice reader says the draft sounds like the author", is answered by corpus passages in the register its `corpus_gap` names, through `/plainvoice:calibrate`.
- An external status other than `ok` is answered by a later run of the external reader that passes.
- A split between the two voice readers, an external `no` or `cannot tell` against a voice `yes`, is answered by the author reading the draft and settling it there.
- A block finding of `pv check`, a `COLD-NOACT` finding and an overall `no` from the voice reader are answered only by a rewrite of the draft, or for the overall `no` a change to the corpus. A `FACT-MISSING` finding is answered by writing the fact in, or by the author marking it `may` in the brief.

## 2. Report

When you are running this skill directly, report in this order. Add nothing else: no summary paragraph, no verdict of your own and no remark on which lines are worth checking. Every file you point the author to is named with its full path.

1. On an unapproved brief, the trial line from step 1, alone on the first line. Then the draft path and the ingest line pv printed for each instrument (`stored <instrument> artifact for draft <sha> with <n> findings`, or the rejection). The readers' own count lines are their claims, so they stay out of the report.
2. Any instrument that failed to run with its rejection text, then the external status word when the external reader ran. A status other than `ok` holds the gate until it passes on a later run.
3. The voice reader's overall answer, whole, from `overall.voice` in `WORK/findings-a<K>.json`. Give `answer`, `confidence`, every reason and `corpus_gap` as written. When more than a third of its paragraphs are `cannot tell` because the corpus holds nothing in that register, the first line about voice is the corpus gap, ahead of any finding. Say what to add in the author's terms, such as "a passage of your own that explains a configuration or walks a reader through steps". Point to `/plainvoice:calibrate`. Then the `pv findings --draft <draft> --open` output verbatim. When it lists open findings, mention that `/plainvoice:rewrite <slug>` works through them and what resolves each, as P7 lists it.
4. The `pv gate --draft <draft>` output verbatim, in a fenced block.
5. Ask the author to read the piece as their reader would and name any line that reads wrong, each of which goes to the teach skill. On an unapproved brief, offer approval as the next step through `/plainvoice:brief <slug>`.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
