# Ocura OSS 0.11 example catalog

This is the example catalog on **`examples/0.11`**, a long-lived branch
for fuller demonstrations of **Ocura OSS 0.11.0**. It includes the matching package source.
[`main`](https://github.com/Protention/ocura-oss/tree/main) retains the primary
`ocura-oss demo` and history walkthrough; this catalog stays on its own branch.
To try the catalog before the release reaches PyPI, use `python -m pip install .`
from the checkout in place of the pinned install below.

| Example | What it demonstrates | Additional requirements |
| --- | --- | --- |
| [CI report](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/ci_report/README.md) | Retain a failing check, a correction, and a later evidence-based handoff | None beyond Python and Ocura |
| [Autoregressive training](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/autoregressive/README.md) | Compare a baseline with a longer training run and reconstruct the report | PyTorch or JAX; optional Ray |
| [Dream replay](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/dream_replay/README.md) | Collect training history, replay fixed allocation policies, and run a selected policy | CPU PyTorch for training |
| [Dream RSI](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/dream_rsi/README.md) | Explore training with agents, replay policies, and retain redeployment evidence | CPU PyTorch for training; signed-in Codex CLI for live agent calls |
| [Research `ext` commands](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/ext_research/README.md) | Record the machine each run used and tabulate runs through `ocura-oss ext` | None beyond Python and Ocura; `nvidia-smi` for GPU facts |

Start with [installation](#install-and-try), then follow one guide. The
[use-case guide](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/use-cases.md) compares the workflows and also links the
[history inspector](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/history/README.md). Examples own their workloads,
checkpoints, metrics, policies, and agent access; Ocura supplies execution records,
lineage, and verified logs. Historical research evidence remains historical, and
this catalog refresh establishes no new training-quality or compute-savings result.

## Install and try

Use an activated virtual environment. The core package needs Python 3.11 or later;
the pinned Dream training setup uses Python 3.12 and CPU PyTorch.

```console
git clone --branch examples/0.11 --single-branch https://github.com/Protention/ocura-oss.git ocura-oss-examples
cd ocura-oss-examples
git rev-parse HEAD
python -m pip install ocura-oss==0.11.0
ocura-oss demo --root ./ocura-oss-demo
```

The demo destination must be new. Keep the checkout for its example scripts;
they and their optional frameworks are not installed with the package. Install
only the backend needed by the selected guide. To work on the package itself,
`python -m pip install .` also works, or build and install this checkout's wheel:

```console
python -m pip wheel --no-deps --wheel-dir dist .
python -m pip install --no-index --no-deps dist/ocura_oss-0.11.0-py3-none-any.whl
```

The wheel build may install build-time requirements; the resulting package has
no runtime dependencies.

Record the commit printed by `git rev-parse HEAD` with retained results. The branch
can advance; keep the exact revision when sharing or reproducing a run.

0.11 reads and records into ledgers written by 0.8, 0.9 and 0.10. A ledger from 0.8
stays usable from 0.8 until you opt in to an upgrade; see
[ledgers written by 0.8](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/state-and-verification.md#ledgers-written-by-08).
It does not read ledgers from 0.7 or earlier; keep the matching older package and
example checkout when inspecting that work.

## Start with a development handoff

The CI-report example needs no optional framework or agent account. It records
an expected test failure, a declared reason for the correction, and the passing
child run. Its report reconstructs that evidence without running tests again:

```console
python examples/ci_report/workflow.py run --root ./ci-report-run
python examples/ci_report/workflow.py report --root ./ci-report-run
```

Use a new destination. The [guide](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/ci_report/README.md) explains the
retained source files, logs, run IDs, and limits of the evidence.

## Package interfaces

Ocura OSS is a local execution ledger for recording, branching, and comparing
command runs. It has no runtime dependencies. Version 0.11 lists the newest
runs first. `runs --command` shows what ran. The CI report and research
table request `oldest_first=True` to show events in chronological order.

- [Overview](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/index.md): the complete CLI and Python workflow
- [Names and compatibility](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/naming-migration.md): renamed interfaces, IDs and JSON fields
- [Python API](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/python-api.md): functions, typed results, and `Store`
- [CLI reference](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/cli.md): commands, JSON fields, and error handling
- [Published documentation](https://protention.dev/): the released package reference

The [demo](https://github.com/Protention/ocura-oss/blob/examples/0.11/docs/index.md#install-and-try)
records a `batch=1` baseline and a `batch=4` branch. For those runs,
`ocura-oss compare --root ./ocura-oss-demo` shows:

```text
comparison: ready
source branch point: branch-point-e8b9b55b2b504ef2b6667d20b7a50d07
source pathway: pathway-cbe5b29c4d7243c59c5d967e0c950fd9
source run: passed 0.094000s  exit 0  run-de945e80d28e484199db76507bc45973
child pathway: pathway-00918a960ca44ddfb316c6dabffc89f6
  reason: hypothesis: batch=4 changes the result
  parameters: added batch=4
  child run: passed 0.093000s  exit 0  run-81c911827da64e7b82aed3c2c2b7c02f
  run parameters: changed batch (1 -> 4)
  command: changed (--command shows how)
  context: not recorded
  stdout: changed (22 -> 22 bytes)
  stderr: unchanged (0 -> 0 bytes)
```

The [0.10 catalog](https://github.com/Protention/ocura-oss/tree/examples/0.10),
[0.9 catalog](https://github.com/Protention/ocura-oss/tree/examples/0.9) and
[0.8 catalog](https://github.com/Protention/ocura-oss/tree/examples/0.8)
remain available with their tested package pins, alongside the
[0.6.0 example snapshot](https://github.com/Protention/ocura-oss/tree/v0.6.0/examples/autoregressive).

## Validation and historical results

CI tests this branch's source and built distributions, including its installed
wheel with the PyTorch, JAX, and Dream CPU integrations. Live agent calls
and optional Ray execution are not part of CI. The Dream guides include the
opt-in training checks and live-run budgets.

The Dream RSI pilot and curated measurements remain September 2026 results from
Ocura OSS 0.4.0. Updating the adapter and rerunning compatibility checks does not
repeat that pilot or establish a new policy benefit. Each application owns its
checkpoints, source copies, metrics, and replay policy; Ocura supplies execution
records, lineage, and verified logs.

Ocura OSS 0.11.0 is Apache-2.0 licensed; the Dream examples retain their own
[MPL-2.0 license](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/dream_replay/LICENSE). See [Contributing](https://github.com/Protention/ocura-oss/blob/examples/0.11/CONTRIBUTING.md)
and the [security policy](https://github.com/Protention/ocura-oss/blob/examples/0.11/SECURITY.md) for the core package.
