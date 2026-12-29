# Ocura OSS 0.11 example catalog

Version 0.11.0.

The `examples/0.11` branch holds the fuller demonstrations separately
from the primary demo and history walkthrough on
[`main`](https://github.com/Protention/ocura-oss/tree/main). These examples show how
a caller uses Ocura to retain execution evidence and explain a variation. They
use the 0.11.0 interfaces. Follow the [catalog setup](../README.md#install-and-try)
to check out this branch and install `ocura-oss==0.11.0` from PyPI.
`python -m pip install .` also works for package development. Keep the example
directories when using a separately installed package.
Example scripts and optional frameworks are not installed with the package.

0.11 reads and records into ledgers written by 0.8, 0.9 and 0.10. The
[0.10 catalog](https://github.com/Protention/ocura-oss/tree/examples/0.10),
[0.9 catalog](https://github.com/Protention/ocura-oss/tree/examples/0.9) and
[0.8 catalog](https://github.com/Protention/ocura-oss/tree/examples/0.8) keep the
examples pinned to 0.10.0, 0.9.0 and 0.8.0. To inspect work from 0.7 or earlier, keep
the matching older package and example checkout; 0.11 does not convert or read
those formats.

| Workflow | Question it answers | Requirements |
| --- | --- | --- |
| [Fix a CI job reporter](../examples/ci_report/README.md) | What failed, why was it changed, and which evidence supports the handoff? | Python and Ocura |
| [Compare autoregressive training](../examples/autoregressive/README.md) | What changed between the baseline and a longer training run? | PyTorch or JAX; optional Ray |
| [Replay fixed training policies](../examples/dream_replay/README.md) | How can a caller select an allocation policy from recorded training history? | CPU PyTorch for training; no remote agent |
| [Dream-RSI adaptation](../examples/dream_rsi/README.md) | How can an application retain evidence for training exploration and policy replay? | CPU PyTorch for training and a signed-in Codex CLI for live agent calls |
| [Record the machine with `ext` commands](../examples/ext_research/README.md) | Which machine ran each run, and which runs share one? | Python and Ocura; `nvidia-smi` for GPU facts |
| [Inspect an existing history](../examples/history/README.md) | What happened in this ledger, including failed or unfinished work? | Python and Ocura |

## A development handoff

A JSONL CI job reporter initially counts attempts as jobs. Its tests expose the
mistake. The corrected version selects each job's highest attempt, counts retries
and recovery, and rejects malformed input. The walkthrough records the original
failure and the correction as related runs:

```text
failing baseline
  -> declared reason for the correction
  -> passing child run
  -> later inspection of records, source fingerprints, and verified test output
```

From the checkout root:

```console
python examples/ci_report/workflow.py run --root ./ci-report-demo
python examples/ci_report/workflow.py report --root ./ci-report-demo
```

The destination must be new. Keep it after the run; the report reads that retained
work without running tests again. The example preserves its own source versions
and input so a maintainer can inspect them alongside the execution evidence.

The reason describes the developer's declared intent. Test output establishes
which checks passed or failed. Neither establishes every unstated motivation or
proves that the tests cover every requirement. An agent can use the same workflow
through its existing shell, with no agent-specific package integration.

## Training and replay

The autoregressive example compares two training budgets on a tiny included corpus.
Its report interprets verified workload metrics; Ocura does not score models.
An improved validation loss in that example describes that configuration and its
changed budget, not a general framework or learning-quality advantage.

Dream replay and Dream RSI are experimental entries in this branch's catalog.
Their code owns model checkpoints, policies, budgets, replay semantics, and agent access.
The fixed-recipe replay path needs no remote agent. The live RSI path is opt-in
and consumes the caller's agent usage. Retained replay/report commands do not train
or call an agent. The catalog retains historical pilot measurements. This update
makes no new claims about training quality or compute savings.
