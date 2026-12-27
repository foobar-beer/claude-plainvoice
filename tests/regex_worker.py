"""One worker of the regex audit in test_linear.

Run as python regex_worker.py LIMIT. It reads [index, pattern, flags] JSON
lines on standard input and, for each pattern, times every input regex_gen
builds for it. It writes "start INDEX" before each input and "ok" after it,
so the audit can stop a worker that hangs on one input. For a slow
pattern it writes "slow INDEX<tab>message". It ends with "done".
"""

import gc
import json
import re
import sys
import time

import regex_gen


def cost(p, text):
    """CPU seconds for search, then finditer over every match.

    When search finds nothing, finditer would repeat the same scan and find
    nothing too, so it is skipped.
    """
    clock = time.process_time
    t = clock()
    if p.search(text) is not None:
        for _ in p.finditer(text):
            pass
    return clock() - t


def main():
    limit = float(sys.argv[1])
    out = sys.stdout
    gc.disable()
    for line in sys.stdin:
        i, src, flags = json.loads(line)
        p = re.compile(src, flags)
        for name, text in regex_gen.inputs(p):
            out.write("start %d\n" % i)
            out.flush()
            took = cost(p, text)
            if took > limit:
                # A busy machine gets two more tries; the fastest counts.
                took = min(took, cost(p, text), cost(p, text))
            if took > limit:
                out.write("slow %d\t%.2fs on %s\n" % (i, took, name.replace("\n", "\\n")))
                break
            out.write("ok\n")
        out.write("end %d\n" % i)
        out.flush()
    out.write("done\n")
    out.flush()


if __name__ == "__main__":
    main()
