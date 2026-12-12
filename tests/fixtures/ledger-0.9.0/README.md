# Ledger written by Ocura OSS 0.9.0

`state/` is the `.ocura-oss/` directory of a small project recorded with the
published 0.9.0 source (schema version 4). `tests/test_fixture_compat.py` copies it
into a temporary project and checks that the current code reads and continues it.

This fixture is frozen. Do not regenerate or edit it. Every release that keeps
schema version 4 must read these exact bytes; if a change makes that impossible,
it is a format break and needs a new schema version and a new fixture beside
this one.

It holds two pathways, five runs and an unfinished attempt: a passing baseline with
a note, a tag and a measured file, a failed run, a run with a compressed log, a
launch failure, and a run recorded without output capture and with one masked
argument.
