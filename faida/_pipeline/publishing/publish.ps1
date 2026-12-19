<#
  MFM publishing CLI wrapper.

  Dry-run by default. Live publishing is refused unless every gate is open and
  -ConfirmLive is supplied. Tokens are DPAPI-protected; secrets come from
  environment variables, never from this repository.
#>
param(
  [ValidateSet('status', 'dry-run', 'live', 'verify', 'recover', 'posts', 'metadata', 'media-check', 'authorize', 'connect', 'exchange', 'refresh', 'tokens', 'doctor', 'import-credentials')]
  [string]$Command = 'status',
  [string]$Workspace = 'D:\Documents\1 min Codex videos',
  [string]$Date = (Get-Date -Format 'yyyy-MM-dd'),
  [ValidateSet('morning', 'evening')][string]$Slot = 'morning',
  [string]$Platforms = '',
  [string]$Platform = '',
  [string]$Code = '',
  [string]$Video = '',
  [string]$Sha256 = '',
  [string]$CredentialFile = '',
  [int]$Timeout = 300,
  [switch]$NoBrowser,
  [switch]$ConfirmLive
)

$ErrorActionPreference = 'Stop'
$cfgPath = Join-Path $Workspace '_state\pipeline.json'
if (-not (Test-Path -LiteralPath $cfgPath)) { Write-Output 'FATAL pipeline.json missing'; exit 2 }
$cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$python = [string]$cfg.runtime.python
if (-not $python -or -not (Test-Path -LiteralPath $python)) { Write-Output 'FATAL python runtime missing'; exit 2 }

$args = @((Join-Path $PSScriptRoot 'publish.py'), '--workspace', $Workspace, $Command)
if ($Command -in @('dry-run', 'live', 'verify', 'posts', 'metadata')) {
  $args += @('--date', $Date, '--slot', $Slot)
  if ($Platforms) { $args += @('--platforms', $Platforms) }
}
if ($Command -eq 'live' -and $ConfirmLive) { $args += '--confirm-live' }
if ($Command -in @('authorize', 'connect', 'exchange', 'refresh', 'import-credentials')) {
  if ($Platform) { $args += @('--platform', $Platform) }
}
if ($Command -eq 'import-credentials') {
  if (-not $CredentialFile) { Write-Output 'FATAL -CredentialFile is required for import-credentials'; exit 2 }
  $args += @('--file', $CredentialFile)
}
if ($Command -eq 'connect') {
  $args += @('--timeout', [string]$Timeout)
  if ($NoBrowser) { $args += '--no-browser' }
}
if ($Command -eq 'exchange') {
  if (-not $Code) { Write-Output 'FATAL -Code is required for exchange'; exit 2 }
  $args += @('--code', $Code)
}
if ($Command -eq 'media-check') {
  if (-not $Video) { Write-Output 'FATAL -Video is required for media-check'; exit 2 }
  $args += @('--video', $Video)
  if ($Sha256) { $args += @('--sha256', $Sha256) }
}

$env:PYTHONIOENCODING = 'utf-8'
& $python @args
exit $LASTEXITCODE
