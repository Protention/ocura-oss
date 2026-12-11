# Planning

Detailed planning notes, design drafts, and AI-assisted reviews stay out of this
repository. This page keeps a short summary of each, so the project's direction
stays public: what was considered, what was chosen, and what is still open. The
[changelog](../../CHANGELOG.md) records what shipped. A new command, record field,
or compatibility surface still starts as an issue, as the
[contribution guide](../../CONTRIBUTING.md#before-you-start) describes.

## 0.7 ideas and follow-ups (October 2026)

After 0.6.0, the candidate directions were:

- **Agent access:** list finished runs and inspect one through bounded JSON, without
  walking ledger files. `runs` and `show` shipped in 0.7, and the MCP server in 0.9.
- **Shorter workflows:** remove the ID handoff between `branch` and `run`.
  `run --from ID --reason TEXT` shipped in 0.7.
- **Large and archived histories:** bounded log reads, read-only `--archive`, and
  opt-in compression shipped in 0.7.
- **Names:** canonical names with compatibility aliases in 0.7. The aliases were
  removed in 0.8.
- **Notes and references:** notes and tags beside a run shipped in 0.9. References
  to an exact location in a log are still open.
- **Importing and exporting evidence:** bring in an existing logfile without
  inventing facts about how it ran, and export a selected history for another
  workflow. Both are still open.

Throughout, the core stays dependency-free and leaves metrics, conclusions, and
reports to the caller.

## 0.7 usability exercise (October 2026)

An agent with fresh context returned to a synthetic history with a baseline, a
failed retry, a variation, a variation never run, and an unfinished attempt. Using
only the public docs, it reconstructed every relationship and added exactly one
variation without changing existing evidence. Copying a pathway ID from `branch`
into `run` was its one avoidable step, which led to `run --from`. This was an
engineering exercise, not a study with people.

## Review of project script reads (December 2026)

An AI-assisted review of the observed values work in
[PR 35](https://github.com/Protention/ocura-oss/pull/35) reproduced three release
blockers: a Windows environment read cut short, a worker's value recorded as its
parent's, and masked values reaching disk before filtering. It also found seven
narrower misreadings of arguments, files, and parsers. All of them were fixed on that
branch before the pull request opened.
