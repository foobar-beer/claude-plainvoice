# Tests

Standard library `unittest` only. Every fixture is synthetic. No test calls a real external reader; the grok
tests run a fake command.

## Running the suite

Run the suite with the parallel runner, from the repository root:

```sh
env -u PLAINVOICE_HOME -u XAI_API_KEY -u CLAUDE_PROJECT_DIR HOME="$(mktemp -d)" python3 tests/run_suite.py
```

The `env` part keeps the run hermetic. No voice, project or API key from your shell reaches a test. `HOME`
points at an empty directory. The runner starts one process per test module, 4 at a time (`-j N` changes that),
and prints one line per module as it finishes. The last line gives the totals, the wall time, the CPU time the
modules used and the load at the end:

```
Ran 868 tests in 26 modules in 196.0s with 4 workers, CPU 690s (user 630s, sys 60s), load 12.3: OK
```

It exits 0 when every module passed and 1 otherwise. A failed module's output goes to stderr. Name modules to
run only those: `python3 tests/run_suite.py test_piece test_pack`.

`python3 -m unittest discover -s tests` runs the same tests one module after another and still works.

## Switches

- `PV_TEST_FULL=1` reads every case of the sampled sweeps (fuzz, fences, special paths, constructs) instead of
  the fixed-seed sample of the default run. Run it once a round. It takes about ten times as long.
- `PV_SAMPLE_COUNTS=<file>`, `PV_FUZZ_COUNTS=<file>` and `PV_CONSTRUCT_COUNTS=<file>` write how many cases each
  sweep read out of how many, as JSON.

## Time limits

A test that checks that pv stops a slow read holds the read to a bound scaled by `timing.deadline()`, which
measures how much slower wall-clock work runs on the machine right now. A loaded machine therefore does not
fail those tests, while a read that never stops still does.

## CI recipe

```sh
python3 --version            # 3.12 or later
git clean -xfd tests         # no stale __pycache__ or counts files
env -u PLAINVOICE_HOME -u XAI_API_KEY -u CLAUDE_PROJECT_DIR HOME="$(mktemp -d)" python3 tests/run_suite.py -j 4
# once per release or review round:
env -u PLAINVOICE_HOME -u XAI_API_KEY -u CLAUDE_PROJECT_DIR HOME="$(mktemp -d)" PV_TEST_FULL=1 python3 tests/run_suite.py -j 4
```

The job passes when the runner exits 0.
