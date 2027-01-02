# Run the README's workflow against the installed package, as a user would type it.
# Works in Windows PowerShell 5.1 and in PowerShell 7.
$ErrorActionPreference = "Stop"

function Assert-Step([string] $What) {
    if ($LASTEXITCODE -ne 0) { throw "$What exited with status $LASTEXITCODE" }
}

function Read-Json([string] $Path) {
    Get-Content -Raw -Path $Path | ConvertFrom-Json
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ("ocura-quickstart-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
Set-Location $work

ocura-oss init --name example --json > init.json
Assert-Step "init"
ocura-oss run --json --param count=1 -- python -c "print(1)" > baseline.json
Assert-Step "baseline run"
$branch_point = (Read-Json baseline.json).branch_point_id
ocura-oss branch --json --from $branch_point --reason "try count 2" --param count=2 > branch.json
Assert-Step "branch"
$pathway = (Read-Json branch.json).id
ocura-oss run --json --pathway $pathway -- python -c "print(2)" > child.json
Assert-Step "child run"
ocura-oss run --json --param batch=4 --substitute -- python -c "import sys; print(sys.argv[1])" "{batch}" > substituted.json
Assert-Step "substituted run"
$printed = (Get-Content -Raw -Path (Read-Json substituted.json).stdout_log).Trim()
if ($printed -ne "4") { throw "--substitute passed '$printed', expected '4'" }
ocura-oss verify --json > verify.json
Assert-Step "verify"
if ((Read-Json verify.json).status -ne "ok") { throw "verify did not report ok" }
ocura-oss compare --json > compare.json
Assert-Step "compare"
if ((Read-Json compare.json).state -ne "ready") { throw "compare is not ready" }
# The child run declared nothing: its count=2 label comes from the branch.
$changed = (Read-Json compare.json).children[0].run_parameters.changed.PSObject.Properties['count'].Value
if ($changed.source -ne "1" -or $changed.child -ne "2") { throw "the child run did not record the branch's count" }
# A redirected manifest is UTF-16 in Windows PowerShell 5.1; verify must accept it.
ocura-oss manifest > retained.manifest
Assert-Step "manifest"
ocura-oss verify --against retained.manifest
Assert-Step "verify --against"
ocura-oss run --from $branch_point --reason "try count 3" --param count=3 --substitute --json -- python -c "import sys; print(sys.argv[1])" "{count}" > variation.json
Assert-Step "combined variation run"
$printed = (Get-Content -Raw -Path (Read-Json variation.json).stdout_log).Trim()
if ($printed -ne "3") { throw "combined variation passed '$printed', expected '3'" }
ocura-oss compare --from $branch_point --json > variation-compare.json
Assert-Step "combined variation compare"
$comparison = Read-Json variation-compare.json
if ($comparison.state -ne "ready" -or $comparison.children.Count -ne 2) { throw "combined variation comparison did not retain both children" }
ocura-oss verify --against retained.manifest
Assert-Step "combined variation preserves manifest"
ocura-oss demo --root (Join-Path $work "ocura-oss-demo")
Assert-Step "demo"
ocura-oss compare --root (Join-Path $work "ocura-oss-demo")
Assert-Step "demo comparison"

# Two ordinary attempts. The first command fails but emits a recorded run.
$check = Join-Path $work "check"
New-Item -ItemType Directory -Path $check | Out-Null
Set-Location $check
ocura-oss init
Assert-Step "check init"
Set-Content -Encoding ascii settings.json '[1,2,]'
$failed = ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | ConvertFrom-Json
if ($LASTEXITCODE -ne 1) { throw "expected a failed check" }
Set-Content -Encoding ascii settings.json '[1,2]'
$fixed = ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | ConvertFrom-Json
Assert-Step "fixed check"
ocura-oss compare $failed.run_id $fixed.run_id
Assert-Step "two-run comparison"
$original = ocura-oss logs $failed.run_id --stream stderr --tail 3
Assert-Step "original error"
if (-not ($original -match "line 1 column")) { throw "missing original error" }
$pair = ocura-oss compare $failed.run_id $fixed.run_id --json | ConvertFrom-Json
Assert-Step "two-run comparison JSON"
if ($pair.left.id -ne $failed.run_id -or $pair.right.id -ne $fixed.run_id) { throw "wrong run IDs" }
if ($pair.left.return_code -ne 1 -or $pair.right.return_code -ne 0) { throw "wrong return codes" }
if ($pair.command.changed -ne $false -or $pair.context.changed[0] -ne "file:settings.json") { throw "wrong input change" }
if ($pair.output.stderr.changed -ne $true) { throw "wrong stderr change" }
$minimal = ocura-oss run --minimal --json -- python -c "print(42)" | ConvertFrom-Json
Assert-Step "minimal run"
$saved = ocura-oss show $minimal.run_id --json --command | ConvertFrom-Json
Assert-Step "inspect minimal run"
if (($saved.run.command -join " ") -ne "<masked> <masked> <masked>") { throw "minimal run retained command text" }
if ($saved.run.outcome -ne "passed" -or $saved.run.output_capture -ne "none") { throw "wrong minimal result" }
ocura-oss verify
Assert-Step "verify checks"
Write-Output "quickstart passed in $work"
