$ErrorActionPreference = 'Stop'
$runtimeRoot = Join-Path $PSScriptRoot '..\..\.runtime'
$env:TEMP = Join-Path $runtimeRoot 'tmp'
$env:TMP = $env:TEMP
$env:TMPDIR = $env:TEMP
$env:NPM_CONFIG_CACHE = Join-Path $runtimeRoot 'cache\npm'
$env:PIP_CACHE_DIR = Join-Path $runtimeRoot 'cache\pip'
[void](New-Item -ItemType Directory -Force -Path $env:TEMP, $env:NPM_CONFIG_CACHE, $env:PIP_CACHE_DIR)
# Pin Qoder CLI to the version with working headless mode (1.1.106 headless is
# disabled server-side: sdk_worker_removed). Override by setting WORKBENCH_QODER_CLI.
$qoder = Join-Path $env:USERPROFILE '.qoder-cn\bin\qoderclicn\qoderclicn-1.1.80.exe'
if ((-not $env:WORKBENCH_QODER_CLI) -and (Test-Path $qoder)) { $env:WORKBENCH_QODER_CLI = $qoder }
python (Join-Path $PSScriptRoot '../prototype/desktop.py')
exit $LASTEXITCODE
