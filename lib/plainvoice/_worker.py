"""pv's reader as an interpreter of its own, started as python -m plainvoice._worker.

It reads one job as a JSON line on standard input, answers in JSON lines on
standard output and ends when its parent closes standard input. See bound.
"""

import json
import sys

from . import bound


def main():
    job = json.loads(sys.stdin.buffer.readline())
    bound.serve(job, sys.stdout.fileno(), sys.stdin.fileno())


if __name__ == "__main__":
    main()
