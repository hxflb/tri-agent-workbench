param([ValidateRange(1, 65535)][int]$Port = 8765, [switch]$NoOpen)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$runtimeRoot = Join-Path $projectRoot '.runtime'
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $Port is already in use. Close the existing Workbench window, stop a service-only or older instance from its startup terminal, or pass -Port to choose another port."
}
$env:TEMP = Join-Path $runtimeRoot 'tmp'
$env:TMP = $env:TEMP
$env:TMPDIR = $env:TEMP
$env:NPM_CONFIG_CACHE = Join-Path $runtimeRoot 'cache\npm'
$env:PIP_CACHE_DIR = Join-Path $runtimeRoot 'cache\pip'
[void](New-Item -ItemType Directory -Force -Path $env:TEMP, $env:NPM_CONFIG_CACHE, $env:PIP_CACHE_DIR)
$qoder = Join-Path $env:USERPROFILE '.qoder-cn\bin\qoderclicn\qoderclicn-1.1.80.exe'
if ((-not $env:WORKBENCH_QODER_CLI) -and (Test-Path $qoder)) { $env:WORKBENCH_QODER_CLI = $qoder }
Push-Location -LiteralPath $projectRoot
try {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Python is required to start the workbench.' }
    python -c 'import importlib.util as u, sys; raise SystemExit(not all(map(u.find_spec, sys.argv[1:])))' fastapi uvicorn websockets webview markdown_it yaml
    if ($LASTEXITCODE -ne 0) {
        python -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Could not install the Python dependencies.' }
    }

    Push-Location -LiteralPath (Join-Path $projectRoot 'frontend')
    try {
        $index = Get-Item -LiteralPath 'dist/index.html' -ErrorAction SilentlyContinue
        $sources = (Get-ChildItem -LiteralPath 'src' -File -Recurse) + (Get-Item 'index.html', 'vite.config.ts', 'tsconfig.json', 'package.json', 'package-lock.json')
        $needsBuild = -not $index -or ($sources | Where-Object LastWriteTimeUtc -gt $index.LastWriteTimeUtc | Select-Object -First 1)
        if ($needsBuild) {
            if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw 'Node.js with npm is required to build the workbench frontend.' }
            $installedLock = Get-Item -LiteralPath 'node_modules/.package-lock.json' -ErrorAction SilentlyContinue
            if (-not $installedLock -or (Get-Item 'package-lock.json').LastWriteTimeUtc -gt $installedLock.LastWriteTimeUtc -or -not (Test-Path 'node_modules/.bin/vite.cmd') -or -not (Test-Path 'node_modules/.bin/tsc.cmd')) {
                npm.cmd ci
                if ($LASTEXITCODE -ne 0) { throw 'Could not install the frontend dependencies.' }
            }
            npm.cmd run build
            if ($LASTEXITCODE -ne 0) { throw 'Could not build the workbench frontend.' }
        }
    } finally { Pop-Location }

    $arguments = @('-m', 'backend.app.main', '--port', "$Port")
    if (-not $NoOpen) { $arguments += '--open' }
    python @arguments
    exit $LASTEXITCODE
} finally { Pop-Location }
