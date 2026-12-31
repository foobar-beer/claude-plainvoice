---
name: teach
description: Store an author's correction the moment it happens. Records a rejected line, the author's rewrite and their comment in the voice store, links it to a rule with a tested pattern and repairs every sibling in the open draft in the same turn. A stated rule with no line goes straight in as a rule.
when_to_use: Invoke on your own, without being asked, whenever the author rejects a line of prose, rewrites one, says a line reads wrong or states a rule about how they write. Also when the author types /plainvoice:teach with the line and what is wrong with it.
argument-hint: "[the line and what is wrong with it]"
---

# Teach

The author has rejected a line, rewritten one or stated a rule. You store it now, before anything else in this turn, then generalize it and repair its siblings. A correction heard and left unstored is lost, which is the failure this skill exists to stop.

The argument, when the author typed one, is `$ARGUMENTS`. When you invoked this skill yourself, the correction is in the author's last message.

## 1. Work out what was given

Pin down what the author gave you.

- The rejected text, exact, when there is one. When a draft is open, copy it character for character from the draft file itself, since your memory of it or your own earlier message may differ.
- The author's rewrite, when they gave one, exactly as they typed it.
- The author's comment, in their exact words. Leave out your paraphrase of it.

When the author pointed at a line without quoting it ("the second sentence of the intro"), read the draft and quote the line back to them in one line to confirm you have the right one before you store it.

When the author stated a rule and pointed at no line ("I never open with a question"), nothing is stored as a flag. Go to step 3 and add the rule in their words, then continue with step 4.

When the author answers a voice finding that carries `"analogy": true`, whose message names the flag it extends ("by analogy with f0007"), the answer settles how far the flag reaches. A confirmation is a correction like any other, so store the sentence in step 2 and link it in step 3 to the rule the flag belongs to. A rejection means the author accepts that sentence, so add it to that rule as a good example with `pv rule update <rule id> --add-good "<the sentence>"` and report it in place of steps 2 to 4.

## 2. Store the line

When the author defends a line that pv reported, the correction runs the other way. A phrase from the lexicon that they really write is approved for the voice with `pv dials add lexicon.own_phrases "<the phrase as the finding printed it>"`, on their word and one phrase at a time. No `L-` code reports it again. A finding of any other kind that they reject is answered as the rewrite skill says, with their words.

Pick a label for the family of the problem. Use the family of the check code when one applies (`floor`, `rhythm`, `contrast`, `personification`, `grammar`, `lexicon`, `layout`) or a label already in the store that `pv voice show` lists. Coin a new short kebab-case label only when neither fits.

```
pv teach add --text "<rejected text>" [--rewrite "<their rewrite>"] [--comment "<their words>"] --label <label> [--draft <draft>] --source conversation --fidelity verbatim --json
```

It prints the stored item as JSON. Its `id` is the new flag, or the new pair when you gave a rewrite, which you keep for step 3. Use `--fidelity paraphrased` only when the exact rejected text cannot be recovered and tell the author when you do. Read the `capture` object of the output, which records the moment of capture. `check_caught` says whether `pv check` had flagged the line, with the codes in `check_codes`. `audit_seen` says whether an audit had read the draft and `audit_caught` whether a reader had raised the line.

## 3. The rule

```
pv rule list
```

Decide which existing rule the correction falls under. When none does, add a new rule whose statement uses the author's own words, with a short kebab-case id that starts with `r-`.

```
pv rule add --id r-<short-name> --title "<short title>" --statement "<the author's words>" --kind ban|require|prefer --severity block|warn|candidate --scope sentence|paragraph|piece
```

When step 2 stored a line, link it to the rule you chose or created.

```
pv teach link <id from step 2> --rule <rule id>
```

When the shape can be matched by a regular expression, add at least one pattern to the rule. First note the patterns the rule already holds, as `pv rule list --json` prints them, so you can put the rule back as it was.

```
pv rule list --json
pv rule update <rule id> --add-pattern "<regex>"
```

Test the pattern at once, on the draft and on every file of the author's own corpus. `pv corpus list` names the files, which sit in `<voice>/corpus/` (`<voice>` is the directory `pv voice path` prints). Run the corpus check whatever severity the rule has, because `pv eval` lists only block and warn false alarms and a candidate rule would never show there.

```
pv check <draft> --only V-RULE
pv check <voice>/corpus/<file> --only V-RULE
pv eval
```

When the draft belongs to a piece whose brief fails validation, `pv check <draft>` exits 1 and begins with `pv: the brief of piece <slug> does not pass validation`. Show the author those lines verbatim, tell them `/plainvoice:brief <slug>` fixes the brief and skip step 4. The correction is still stored and the corpus check still runs.

Every V-RULE hit on a corpus file is the rule firing on the author's own text. A pattern that does so never stays in the rule while the question is open. Take it out at once: clear the rule's patterns and add back only the ones you noted before.

```
pv rule update <rule id> --clear-patterns
pv rule update <rule id> --add-pattern "<each pattern the rule held before>"
```

Run `pv check <voice>/corpus/<file> --only V-RULE` again to confirm the corpus line no longer hits. Then show the author each line it hit verbatim with its file and ask whether to keep the pattern, narrow it or drop it. Add it again only on their answer: the same pattern when they say keep it, a narrower one when they say narrow it, tested on the draft and the corpus as above. Add none when they say drop it. In a run without the author, the pattern stays out and the question goes in the report.

## 4. Siblings

When a draft is open, run the check over it.

```
pv check <draft>
```

For every hit in the same family as the correction, read the whole paragraph around it. List those siblings, then repair each one now, in this turn, using the author's rewrite as the model for a repair that keeps every fact of the sentence it replaces. When no draft is open, skip this step and say so.

## 5. Report

Report in four lines and add nothing after them.

1. What was stored (the flag or pair id, or none for a stated rule) and under which rule id.
2. The capture fields from the `pv teach add --json` output (`check_caught` with `check_codes`, `audit_seen` and `audit_caught`), or "stated rule, no line" when there was none.
3. How many siblings were found and how many were repaired.
4. What the rule now matches, with its patterns, the count of V-RULE hits on the corpus files and the count of false alarms from `pv eval`.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
