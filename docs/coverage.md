# Python source coverage

The existing Required Gate still runs the manuscript PDF, source packaging,
privacy audit, strict submission score and regression suite. A separate job waits
for that gate, checks out the exact PR head or push commit, and runs the existing
`make test` entry point with Python 3.15.3 and checksum-pinned CI tools.

The tests launch the real helpers with `sys.executable`. Instrumenting only the
parent pytest process does not measure those helpers. The coverage job creates a
private virtual environment outside the checkout and installs a coverage startup
hook there. Only the measurement step sets `COVERAGE_PROCESS_START`; the child
interpreters inherit it. Separate process data is combined before reporting.
The authoritative setup is in
[required-gate.yml](../.github/workflows/required-gate.yml).

## Measured scope

The `python-tools` flag covers tracked Python files under `scripts/`, including
files that the regression suite does not execute. It records line coverage.
It does not measure the TeX engine or establish manuscript quality, privacy of
future user documents, rendered-PDF approval or external arXiv acceptance.
Those existing gates and author decisions remain separate.

`tooling/prepare_coverage.py` verifies the checkout commit and each measured
file's Git blob, requires the complete tracked Python scope, checks paths,
physical line bounds and totals, and refuses empty or wholly unexecuted reports.
It rebuilds a minimal Cobertura document from relative source paths and numeric
line measurements. Unexpected branch data is rejected rather than discarded.
The CI boundary tests run separately from the unchanged pytest selection:

```sh
python -m unittest discover -s tooling/tests -v
```

## Publication boundary

Only the rebuilt XML and a commit/checksum/count receipt enter the seven-day
artifact. Raw process data, manuscript text, PDFs, submission archives and
manifests remain outside that artifact. The receipt binds the producing workflow
run and attempt; local checks leave those fields unset.

The OIDC job has no repository checkout. It downloads the exact artifact ID,
fails on a digest mismatch and verifies the receipt and numeric report again.
Codecov receives the measured commit with explicit repository, branch and PR
metadata, using a pinned action and CLI. Report discovery, source-file fixes,
plugins and telemetry are disabled. Its working directory and configured report
root are the artifact directory. Fork PRs retain coverage generation and validation but
do not enter the OIDC upload job. No repository upload token is needed.

A passing upload is not provider acceptance. Qualification requires the actual
test-producing run, a processed nonempty report and provider-issued status for
the same commit. Receiving main must be checked separately after merge.

This is a bounded contribution to [testing issue #1](https://github.com/edithatogo/arxiv-latex-template/issues/1)
and [repository-standards issue #3](https://github.com/edithatogo/repository-standards/issues/3).
It does not close the broader testing or repository-hardening work. Rollback is
limited to the two added jobs, their isolated tooling and this documentation;
the existing native gate and source helpers remain unchanged.
