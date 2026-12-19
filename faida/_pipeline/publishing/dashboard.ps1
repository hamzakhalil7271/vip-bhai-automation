<#
  MFM publishing dashboard (loopback only).

  Shows real per-platform readiness and can start the OAuth connect flow.
  It never prints secrets: only env-var names, booleans and scope names.

  Usage:
    powershell -NoProfile -ExecutionPolicy Bypass -File _pipeline\publishing\dashboard.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File _pipeline\publishing\dashboard.ps1 -NoBrowser -Port 8766
#>
param(
  [string]$Workspace = 'D:\Documents\1 min Codex videos',
  [int]$Port = 8766,
  [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$cfgPath = Join-Path $Workspace '_state\pipeline.json'
if (-not (Test-Path -LiteralPath $cfgPath)) { Write-Output 'DASHBOARD BLOCKED: pipeline.json missing'; exit 2 }
$cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$python = [string]$cfg.runtime.python
if (-not $python -or -not (Test-Path -LiteralPath $python)) { Write-Output 'DASHBOARD BLOCKED: python runtime missing'; exit 2 }

$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$args = @((Join-Path $PSScriptRoot 'dashboard.py'), '--workspace', $Workspace, '--port', [string]$Port)
if ($NoBrowser) { $args += '--no-browser' }
& $python @args
exit $LASTEXITCODE
