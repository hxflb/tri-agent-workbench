@echo off
setlocal DisableDelayedExpansion
set "WORKBENCH_LAUNCH_ROOT=%~dp0"
start "" /min "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -WindowStyle Hidden -Command "$ErrorActionPreference = 'Stop'; $source = Join-Path $env:WORKBENCH_LAUNCH_ROOT 'src'; $attempt = Join-Path $source ('.runtime\startup\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $PID); [void][IO.Directory]::CreateDirectory($attempt); $errors = Join-Path $attempt 'startup-error.log'; try { Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File start-web.ps1' -WorkingDirectory $source -WindowStyle Hidden -RedirectStandardOutput (Join-Path $attempt 'startup.log') -RedirectStandardError $errors } catch { $_ | Out-File -LiteralPath $errors -Append; exit 1 }"
exit /b %errorlevel%
