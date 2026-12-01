# External review of project script reads and TOML configuration

Codex reviewed `4be8442910c54dbbdb1e215aaebad5f28e495bf5` on `feat/compare-command` on December 1, 2026. The first review covered `9a80cd3` and is preserved in commit `553415c`.

**Hold the merge.** The original two-run CLI example now gives an accurate comparison. The new Python reader introduces three release blockers. It can change a Windows workload's environment, attribute a worker's value to its parent, and leave a masked argument on disk after an interruption.

## Release blockers

1. **P1 · A non-BMP character can truncate the Windows environment.** With `🚀` in an early environment entry, the native reader returned 1 of 105 entries. An `env:` mapping reported a later variable as unset even though the child printed its value. Adding a `var:` mapping made the child itself lose that variable and `SystemRoot`. The environment block uses UTF-16 code units. The cursor advances by Python character count. Fix the traversal and compare the child's environment across unmapped, `env:`, and runtime-mapped runs with the same Unicode input. [Windows environment reader](../../src/ocura_oss/observe.py#L344)
2. **P1 · A worker can supply its parent's observation.** A parent running `train.py` held `X=2` and started an ordinary Python worker running the same file with `X=9`. With each of `-I`, `-E`, and `-S`, the parent skipped the reader, inherited the temporary `PYTHONPATH`, and the ledger recorded the worker's `9`. Leave the parent's environment intact when startup settings disable the reader. Accept runtime evidence only from the process Ocura launched. [Reader setup](../../src/ocura_oss/observe.py#L132) · [Report ownership](../../src/ocura_oss/_startup.py#L69)
3. **P1 · Masked runtime values reach disk before filtering.** The child writes its observations to a temporary report. The recorder applies masking afterward. In an interrupted run with output capture disabled, the abandoned ledger verified successfully while the temporary report still contained the full synthetic masked argument. Apply the masking boundary before raw values can persist. Include interrupted cleanup in the regression check. [Child report writer](../../src/ocura_oss/_startup.py#L92) · [Recorder-side filter](../../src/ocura_oss/observe.py#L183)

## Recheck of the eight original findings

The CLI fixture ran a real `argparse` script and read a real TOML file. The baseline printed `2 False`. The child printed `8 True`. On the updated commit, `compare --json` marked the raw batch argument uncertain, reported the parsed integer changing from 2 to 8, distinguished the file's boolean from its string, and reported the change in the boolean the script used.

| Original finding | Result on the updated commit |
| --- | --- |
| Attached short option | **Fixed for the reported case.** For `--batch 2 -b8`, `arg:` reports uncertainty and `argparse:` records the child's 8. |
| File value types | **Fixed for two new runs.** Both `false` → `"false"` and the quoted ID `"00123"` → `"123"` register as changes. The previous ID label is flagged. Records from the first implementation have a compatibility gap below. |
| File containment | **Fixed for the reviewed paths.** Absolute and parent-relative targets are rejected. The link case exercises a directory junction on Windows and a symlink on Linux. |
| Nested credentials | **Fixed for the reviewed shapes.** The reader rejects a selected table and a list containing tables before launch. A mapped scalar remains readable. |
| Selecting the executed script | **Fixed for the original case.** A single-word `train.py` section no longer activates for `python -m py_compile train.py`. Other interpreter forms still misidentify the target. |
| Environment inheritance | **Partial.** The original `os.putenv()` case now agrees with the child for an ordinary value. The Windows traversal defect above and the capture-to-launch race below still produce wrong evidence. |
| Numeric label hints | **Fixed for the reported cases.** A label of `4` is now reported absent for both `--scale=-4` and `--scale=1e-4`. |
| Recovery across releases | **Documented limitation, verified.** Current recovery retained the pre-launch argument and environment values and marked the pending Python observation unfinished. Versions 0.8.0 and 0.9.0 both discarded the observations and produced an abandoned run that verified. The updated guide directs users to recover with the newer release. [Recovery guidance](../state-and-verification.md#earlier-releases) |

## Other incorrect or missing observations

| Priority | Reproduced behavior | Correction |
| --- | --- | --- |
| P2 | With only an `env:` mapping, a variable changed between journal creation and spawn. The record held `1` and the child received `2`. | Use the same native environment snapshot for the read and launch, including when no runtime reader is requested. [Launch environment](../../src/ocura_oss/observe.py#L139) |
| P2 | `parse_args()` rejected an unknown option and raised `SystemExit`. The ledger nevertheless recorded its default of 10 from the internal `parse_known_args()` call. | Publish the outer parsing call's result after it returns successfully. Preserve direct uses of `parse_known_args()`. [Parser hooks](../../src/ocura_oss/_startup.py#L169) |
| P2 | Two overlapping parser calls on different threads returned 2 and 8. The ledger recorded 8 even though both values were returned. | Track nesting per thread and reconcile completed calls before declaring a single value. [Shared nesting counter](../../src/ocura_oss/_startup.py#L143) |
| P2 | For `--batch @args.txt`, the script's argument-file parser read 16 while `arg:` recorded the literal filename. | Apply the argument-file ambiguity check when the token occupies a mapped option's value position. [Argument scanning](../../src/ocura_oss/observe.py#L282) |
| P2 | `python -- train.py --batch 8` ran the script and produced no observation. `python --version train.py --batch 8` only printed the interpreter version and still recorded batch 8. | Handle the end of interpreter options and interpreter modes that exit before executing a script. [Script selection](../../src/ocura_oss/observe.py#L230) |
| P2 | An exact TOML section for `train model.py` failed to match a script executed under that filename. Splitting the section name on whitespace treated it as a launcher pattern. | Match the full section name against the actual script before interpreting it as multiple launcher tokens. [Section matching](../../src/ocura_oss/observe.py#L212) |
| P2 | A baseline from `9a80cd3` read boolean `false`. A child from `4be8442` read string `"false"`. The scripts printed `False` and `True`, but the new comparison reported `unchanged`. This affects existing ledgers from the earlier development branch. | Treat equal text as inconclusive when a typed file observation is compared with a file observation whose original type was lost. [Observed comparison](../../src/ocura_oss/model.py#L1249) |

## Verification

| Check | Result |
| --- | --- |
| Full core suite, Windows CPython 3.12.6 | 476 run, 5 skipped, passed |
| Full core suite, Ubuntu on WSL2, CPython 3.12.13 | 476 run, 3 skipped, passed |
| Migration suite, Windows CPython 3.12.6 | 33 run, 1 skipped, passed |
| Observation suite, Windows CPython 3.11.2 and 3.13.15 | 26 run per interpreter, 1 skipped per interpreter, passed |
| Ruff lint and format, package and migration mypy checks | Passed |
| Wheel and source distribution built from the reviewed commit | Release checks and Twine metadata validation passed |
| Observation suite after separate installs of the wheel and source distribution, Windows CPython 3.12.6 | 26 run per install, 1 skipped per install, passed |

The independent checks used temporary projects, real subprocesses, public CLI and Python entry points, and isolated copies of the earlier versions. The environment-race and interruption checks controlled the timing at launch and finalization. macOS and Python 3.14 were outside this review's test matrix.
