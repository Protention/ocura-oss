# External review of project script reads and TOML configuration

Codex reviewed commit `9a80cd31b309476613b7f2e35dab0378266a7861` on
`feat/compare-command` on December 1, 2026.

**Hold the merge.** The project mapping lets an existing script
contribute evidence alongside the run's declared labels. In a two-run CLI check,
however, the script used batch size 2 with a disabled setting, then batch size 8
with the setting enabled. Both runs succeeded. `compare` reported both inputs
unchanged.

## Where the recorded values diverged

| Input | What the script read | What the ledger reported |
| --- | --- | --- |
| A batch option mapped with `arg:--batch,-b` | Python's `argparse` read `--batch 2` as 2 and `--batch 2 -b8` as 8 | Both runs recorded 2 |
| A TOML setting mapped with `file:` | `tomllib` read the boolean `false`, then the string `"false"`. The script's truth test changed from false to true | Both runs recorded the text `false` |

1. **P2 · Attached short options can override an observed argument.** The reader
   recognizes an exact option token and misses the later `-b8`. Support this
   form or report the value as uncertain. A regression test can check the record
   against the value a real parser returns. [Argument reader](../../src/ocura_oss/observe.py)
2. **P2 · File values lose their types.** Preserve the parsed TOML or JSON type
   when recording and comparing a file value. A second check changed the quoted
   ID `"00123"` to `"123"`. Numeric coercion marked the change as unchanged and
   missed a contradiction with the child's old ID label. Known strings need exact
   comparison. [File reader](../../src/ocura_oss/observe.py) · [Value comparison](../../src/ocura_oss/model.py)

## File capture findings from source inspection

3. **P1 · Mapped files can resolve outside the project.** The documented
   `file:` source reads a file under the project root. The implementation joins
   the configured name to the root and immediately opens it. Validate that the
   resolved target stays within the project, including for absolute paths,
   parent-relative paths, and links. [File reader](../../src/ocura_oss/observe.py) · [Documented scope](../state-and-verification.md#observed-values)
4. **P1 · Selecting a table can record nested sensitive values.** The sensitive-name
   check examines the mapped key path. Selecting an entire table serializes its
   descendants, so a credential under an ordinary settings table can enter the
   record and default output without the explicit override required when mapping
   that credential directly. Apply the check to nested keys or restrict composite
   capture. [Source checks and file reader](../../src/ocura_oss/observe.py)

## Other observed behavior

| Area | Finding |
| --- | --- |
| Script selection | `python -m py_compile train.py` activated the training mapping and failed when its config was missing. Direct compilation succeeded. Matching any command token also selects tools that take the script as an input file. [Section matching](../../src/ocura_oss/observe.py) |
| Environment | After `os.putenv()` set a variable to `17`, the child printed `17` while the record reported it unset. Capture reads Python's cached `os.environ`, while the child inherits the native process environment. [Environment reader](../../src/ocura_oss/observe.py) · [Process launch](../../src/ocura_oss/runner.py) |
| Label checks | A child labeled `scale=4` with the argument `--scale=-4` received no missing-value warning. The matcher also accepts the `4` in `1e-4`. Compare complete numeric literals for this hint. [Command comparison](../../src/ocura_oss/model.py) |
| Mixed-version recovery | On disposable ledgers, both 0.8.0 and 0.9.0 discarded the observations when finalizing an unfinished attempt written by the reviewed commit. The resulting abandoned run passed current verification. Document which version must recover an observation-bearing attempt. [Recovery and compatibility](../state-and-verification.md) |

## Verification on the reviewed commit

On Windows, the core suite ran 463 tests with 4 skipped, and the migration suite
ran 33 with 1 skipped. Both passed. All 13 observation tests passed on Python
3.11, 3.12, and 3.13. Ruff lint and formatting, mypy, the release and distribution
checks, and the observation tests against the installed wheel also passed.
The CLI and compatibility checks above used separate temporary projects.
