---
name: status
description: Show where the plainvoice voice lives, what it holds and every piece with its draft path and gate state. Use when the author asks what voice is active, which pieces exist or where a piece stands.
---

# Status

You show three outputs verbatim and without commentary.

```
pv voice path
pv voice show
pv piece list
```

`pv piece list` prints one line per piece with its slug, its draft path and its gate state (pass, fail or no audit). Show each output in its own fenced block exactly as printed and add no summary, advice or verdict after them.
