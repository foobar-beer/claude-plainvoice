---
name: status
description: Show where the plainvoice voice lives, what it holds and every piece with its draft path and gate state. Use when the author asks what voice is active, which pieces exist or where a piece stands.
---

# Status

You show three outputs verbatim and without commentary, plus a fourth for a single piece when the author asks about one.

```
pv voice path
pv voice show
pv piece list
```

`pv piece list` prints one line per piece with its slug, its draft path and its gate state (pass, fail or no audit). Show each output in its own fenced block exactly as printed and add no summary, advice or verdict after them.

When the author asks where one piece stands, also run `pv gate --draft <draft>` for its draft and show that output verbatim in its own fenced block. When it exits 1 with `pv: the brief of piece <slug> does not pass validation`, show those lines verbatim and add only that `/plainvoice:brief <slug>` fixes the brief. When it shows a FAIL, add one line per FAIL saying only what answers it. These lines are the one addition this skill makes to what pv prints.

- "the voice reader says the draft sounds like the author" on `cannot tell` is answered by corpus passages in the register the voice reader's corpus gap names, through `/plainvoice:calibrate`.
- The same condition on `no` is answered only by rewriting the draft through `/plainvoice:rewrite <slug>`. So is "cold reader would act" with its `COLD-NOACT` finding.
- "every must fact carried by the draft", with its `FACT-MISSING` finding, is answered by writing the missing fact in, or by the author marking it `may` in the brief.
- "the two voice readers agree", which exists only when the external reader is enabled, fails on an external `no` or `cannot tell` against a voice `yes`. It is answered by the author reading the draft and settling it there.
- An artifact line failing with `stored by an older pv, run the audit again` is answered by `/plainvoice:audit <draft>`.
- "no text inside HTML blocks" is answered by writing that text as markdown.
- "the draft holds only what pv reads" names the line pv reads in no unit (such as front matter) and what to write there instead.
- "code assets hold code" is answered by pasting the asset's content from the brief into its fence again, since the brief holds the text the author approved.
- "every requirement met" with a `REQ-UNMET` finding that begins `Angle.` is answered by a rewrite that carries the brief's angle again, through `/plainvoice:rewrite <slug>`.
- "external reader ok" on a status other than `ok` is answered by a later run of the external reader that passes.
- "connective share within dials" or "connective run within dials" means too many units carry no fact, or too many in a row. Rewriting those units to carry a fact, or cutting them, answers it.
- Every other FAIL is answered by what its detail names.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
