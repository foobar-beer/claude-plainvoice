---
name: status
description: Show where the plainvoice voice lives, what it holds and every piece with its gate state. Use when the author asks what voice is active, which pieces exist or where a piece stands.
---

# Status

You show three outputs and the gate state of each piece, verbatim and without commentary.

```
pv voice path
pv voice show
pv piece list
```

For each piece that `pv piece list` shows, run the gate on its draft.

```
pv gate --draft <draft>
```

Show the three outputs verbatim, then one line per piece with its slug, its draft path and the last line of its `pv gate` output exactly as printed. Add no summary, advice or verdict after that.
