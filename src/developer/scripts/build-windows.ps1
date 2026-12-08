param()
$ErrorActionPreference = 'Stop'
$src = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$release = Join-Path (Split-Path -Parent $src) 'release'
$build = Join-Path $src '.runtime\windows-package'
$browser = Join-Path $build 'browser-runtime'
$venv = Join-Path $build 'venv'
$python = Join-Path $venv 'Scripts\python.exe'
[void](New-Item -ItemType Directory -Force -Path $browser, $release)

function Invoke-Checked([scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Build command failed ($LASTEXITCODE): $Command" }
}

Push-Location $src
try {
    Invoke-Checked { python -c "import platform,sys; sys.exit(not(sys.platform=='win32' and platform.machine().upper()=='AMD64'))" }
    if (!(Test-Path -LiteralPath $python)) { Invoke-Checked { python -m venv $venv } }
    Invoke-Checked { & $python -m pip install -r requirements.txt 'PyInstaller==6.22.3' }
    Invoke-Checked { npm.cmd --prefix frontend ci }
    Invoke-Checked { npm.cmd --prefix frontend run build }
    Copy-Item -LiteralPath @('browser-runtime/package.json', 'browser-runtime/package-lock.json') -Destination $browser
    Invoke-Checked { npm.cmd --prefix $browser ci --omit=dev }
    $hostPath = & $python -c 'from backend.app.panel_host import build; print(build().parent)'
    if ($LASTEXITCODE -ne 0 -or !$hostPath) { throw 'Could not build the native desktop host.' }

    Invoke-Checked {
        & $python -m PyInstaller --noconfirm --onefile --windowed --noupx `
            --name Tri-Agent-Workbench-Windows-x64 --icon (Join-Path $src 'backend/app/workbench.ico') `
            --distpath $release --workpath (Join-Path $build 'work') --specpath $build --paths $src `
            --add-data "$src/frontend/dist;frontend/dist" `
            --add-data "$hostPath;backend/app/native_panel" `
            --add-data "$browser/node_modules;browser-runtime/node_modules" `
            --add-data "$src/backend/app/adapters/dsh_live_stream.patch.yml;backend/app/adapters" `
            --add-data "$src/backend/app/adapters/dsh_live_stream.js;backend/app/adapters" `
            --collect-submodules uvicorn --collect-submodules websockets `
            --collect-submodules markdown_it --hidden-import email.mime.multipart desktop.py
    }
    $exe = Join-Path $release 'Tri-Agent-Workbench-Windows-x64.exe'
    Get-FileHash -Algorithm SHA256 -LiteralPath $exe
} finally { Pop-Location }
