# Record the machine and tabulate runs with `ext` commands

Version 0.10.0.

This experimental example is part of the [0.10 catalog](../../docs/use-cases.md)
on `examples/0.10`. Use the [catalog setup](../../README.md#install-and-try) to obtain
the matching checkout.

[`ocura-oss ext`](../../docs/cli.md#ext) runs commands that another installed
package registers. This directory is such a package. It adds two commands:

- `hardware` records a command with the machine it ran on: processor count,
  architecture, operating system, and the GPU that `nvidia-smi` reports, if any.
- `table` writes recorded runs as a Markdown or CSV table, with their labels and
  observed values, for example for a paper's appendix.

Ocura OSS does not depend on this package. The package uses only the public
Python API and the standard library.

## How `hardware` records facts

Ocura OSS reads the project; it does not inspect the machine. `hardware` sets
environment variables, and the project's [`ocura-oss.toml`](ocura-oss.toml) maps
them to observed values with `env:` sources:

| Variable | Value |
| --- | --- |
| `HW_CPUS` | `os.cpu_count()` |
| `HW_MACHINE` | `platform.machine()`, such as `AMD64` or `x86_64` |
| `HW_SYSTEM` | `platform.system()`, such as `Windows` or `Linux` |
| `HW_GPUS` | Number of GPUs that `nvidia-smi` lists |
| `HW_GPU` | Name and memory of the first, such as `NVIDIA A100-SXM4-40GB, 40960 MiB` |

It then calls `ocura_oss.run(command, observe=True, mirror=True)`, so the run
inherits the variables and records the ones that are mapped. The recorded
command needs its own section in `ocura-oss.toml`, such as `["train.py"]`;
without one, `hardware` refuses to record it and exits 2. On a machine
without `nvidia-smi`, the GPU variables are unset and the run records them as
not observed. The GPU path has been tested only with a stand-in `nvidia-smi`,
not on real GPU hardware.

The values describe the machine, not what the run used: a job limited to 2 of 8
processors still records 8. Add a variable the same way for other outside facts,
such as a cluster job ID.

## Try it

From the checkout root, in a virtual environment with the matching release:

```console
python -m pip install ocura-oss==0.10.0 ./examples/ext_research
ocura-oss ext --list
```

```text
hardware  ocura-research-commands 0.1.0
table  ocura-research-commands 0.1.0
```

Copy [`train.py`](train.py), a stand-in training script that imports nothing from
Ocura OSS, and the mapping into a new directory, then record two runs:

```console
mkdir hw-demo
cp examples/ext_research/train.py examples/ext_research/ocura-oss.toml hw-demo/
cd hw-demo
ocura-oss init
ocura-oss ext hardware --print
ocura-oss ext hardware -- python train.py --lr 0.1
ocura-oss ext hardware -- python train.py --lr 0.3
```

`--print` shows the facts without recording anything. On a Windows machine:

```text
HW_CPUS=8
HW_MACHINE=AMD64
HW_SYSTEM=Windows
```

```text
lr=0.1 loss=0.3670
run: run-25b47fc13f634fbeb6ce6ac92bd1532a passed
lr=0.3 loss=0.0487
run: run-505e3fbb41454f679a4c37d982876e05 passed
```

A third run of `--lr 0.3`, recorded into the same directory from WSL Ubuntu,
gives a second machine. `show` lists its observed values:

```console
ocura-oss show b659
```

```text
observed: cpus '6' (env:HW_CPUS)
observed: gpu not observed: not set (env:HW_GPU)
observed: gpus not observed: not set (env:HW_GPUS)
observed: lr '0.3' (argparse:lr)
observed: machine 'x86_64' (env:HW_MACHINE)
observed: system 'Linux' (env:HW_SYSTEM)
```

`runs --observed` finds runs by machine, and `compare` names what differs:

```console
ocura-oss runs --observed system=Linux
ocura-oss compare 505e b659
```

```text
comparison: two runs (same pathway)
left run:  passed 0.125000s  exit 0  run-505e3fbb41454f679a4c37d982876e05
right run: passed 0.055095s  exit 0  run-b659c36bbe4e41108ae2dea48680ae2a
  labels: (none)
  command: unchanged
  observed: changed cpus, machine, system; unchanged lr; unknown gpu, gpus
  context: not recorded
  stdout: changed (20 -> 19 bytes)
  stderr: unchanged (0 -> 0 bytes)
```

The one-byte stdout difference is the Windows line ending.

## Tabulate the runs

`table` lists finished runs oldest first, with a column per label and per
observed value. `--observed` filters as `runs --observed` does, and `--csv`
writes CSV. The run column holds the first eight hexadecimal characters of the
ID, which `show` and `compare` accept.

```console
ocura-oss ext table
ocura-oss ext table --csv --observed lr=0.3
```

```text
| run | outcome | seconds | cpus | gpu | gpus | lr | machine | system |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 25b47fc1 | passed | 0.12 | 8 |  |  | 0.1 | AMD64 | Windows |
| 505e3fbb | passed | 0.12 | 8 |  |  | 0.3 | AMD64 | Windows |
| b659c36b | passed | 0.06 | 6 |  |  | 0.3 | x86_64 | Linux |
run,outcome,seconds,cpus,gpu,gpus,lr,machine,system
505e3fbb,passed,0.12,8,,,0.3,AMD64,Windows
b659c36b,passed,0.06,6,,,0.3,x86_64,Linux
```

A label column is headed `NAME (label)` so that it stays apart from an observed
value of the same name. An empty cell is a value that was not observed or a
label the run does not have. The table holds values as recorded; check them
against your own results before publishing.

## Tests

`tests/test_ext_research_example.py` records a run with `hardware`, finds it by
its processor count, and reads it back with `table`. It checks the GPU facts
against a stand-in `nvidia-smi`. It runs with the main test suite.
