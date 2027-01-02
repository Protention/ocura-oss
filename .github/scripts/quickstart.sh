#!/usr/bin/env bash
# Run the README's workflow against the installed package, as a user would type it.
set -euo pipefail

work="$(mktemp -d)"
cd "$work"

field() { python -c "import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$1" "$2"; }

ocura-oss init --name example --json > init.json
ocura-oss run --json --param count=1 -- python -c "print(1)" > baseline.json
branch_point="$(field baseline.json branch_point_id)"
ocura-oss branch --json --from "$branch_point" --reason "try count 2" --param count=2 > branch.json
pathway="$(field branch.json id)"
ocura-oss run --json --pathway "$pathway" -- python -c "print(2)" > child.json
ocura-oss run --json --param batch=4 --substitute -- python -c "import sys; print(sys.argv[1])" "{batch}" > substituted.json
test "$(tr -d '\r\n' < "$(field substituted.json stdout_log)")" = "4"
ocura-oss verify --json > verify.json
test "$(field verify.json status)" = "ok"
ocura-oss compare --json > compare.json
test "$(field compare.json state)" = "ready"
# The child run declared nothing: its count=2 label comes from the branch.
python -c "import json; delta = json.load(open('compare.json'))['children'][0]['run_parameters']; assert delta['changed'] == {'count': {'source': '1', 'child': '2'}}, delta"
ocura-oss manifest > retained.manifest
ocura-oss verify --against retained.manifest
ocura-oss run --from "$branch_point" --reason "try count 3" --param count=3 --substitute --json -- python -c "import sys; print(sys.argv[1])" "{count}" > variation.json
test "$(tr -d '\r\n' < "$(field variation.json stdout_log)")" = "3"
ocura-oss compare --from "$branch_point" --json > variation-compare.json
python -c "import json; result=json.load(open('variation-compare.json')); assert result['state']=='ready' and len(result['children'])==2, result"
ocura-oss verify --against retained.manifest
ocura-oss demo --root "$work/ocura-oss-demo"
ocura-oss compare --root "$work/ocura-oss-demo"

# Two ordinary attempts. Keep the failure ID even with pipefail enabled.
mkdir "$work/check"
cd "$work/check"
ocura-oss init
run_id() { python -c 'import json, sys; print(json.load(sys.stdin)["run_id"])'; }
printf '%s\n' '[1,2,]' > settings.json
failed=$(ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | run_id) || test "$?" = 1
printf '%s\n' '[1,2]' > settings.json
fixed=$(ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | run_id)
ocura-oss compare "$failed" "$fixed"
ocura-oss logs "$failed" --stream stderr --tail 3 | grep 'line 1 column'
ocura-oss compare "$failed" "$fixed" --json > pair.json
python - "$failed" "$fixed" <<'PY'
import json
import sys

pair = json.load(open("pair.json"))
assert [pair[side]["id"] for side in ("left", "right")] == sys.argv[1:]
assert [pair[side]["return_code"] for side in ("left", "right")] == [1, 0]
assert pair["command"]["changed"] is False
assert pair["context"]["changed"] == ["file:settings.json"]
assert pair["output"]["stderr"]["changed"] is True
PY
minimal=$(ocura-oss run --minimal --json -- python -c "print(42)" | run_id)
ocura-oss show "$minimal" --json --command > minimal.json
python - <<'PY'
import json

run = json.load(open("minimal.json"))["run"]
assert run["command"] == ["<masked>"] * 3
assert run["outcome"] == "passed" and run["output_capture"] == "none"
PY
ocura-oss verify
echo "quickstart passed in $work"
