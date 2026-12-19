<#
  P3.2 - PowerShell entry point for the offline-first creative engine.

  This wrapper does not write media and does not call the network by default.
  It only invokes _pipeline\authoring\authoring.py with the configured Python.
#>
param(
  [ValidateSet('status','discover','research','author','author-ai','provider-status','provider-init','validate-pack','validate-all','qc','run','queue-refresh','auto-topics')]
  [string]$Command = 'status',
  [int]$Count = 3,
  [string]$Category = '',
  [switch]$Dry,
  [string]$Slug = '',
  [string]$Pack = '',
  [string]$Output = '',
  [switch]$Network,
  [switch]$Force,
  [switch]$ValidateOnly,
  [switch]$NoReport,
  [switch]$NoContactSheet,
  [switch]$NoAuth,
  [int]$Attempts = 0,
  [string]$Workspace = 'D:\Documents\1 min Codex videos'
)

$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$root = [IO.Path]::GetFullPath($Workspace)
$cfgPath = Join-Path $root '_state\pipeline.json'
if (-not (Test-Path -LiteralPath $cfgPath)) {
  Write-Output 'AUTHORING BLOCKED: pipeline.json missing'
  exit 2
}
try {
  $cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $python = [string]$cfg.runtime.python
} catch {
  Write-Output ('AUTHORING BLOCKED: config invalid: ' + $_.Exception.Message)
  exit 2
}
if (-not $python -or -not (Test-Path -LiteralPath $python)) {
  Write-Output ('AUTHORING BLOCKED: python missing: ' + $python)
  exit 21
}

$engine = Join-Path $root '_pipeline\authoring\authoring.py'
if (-not (Test-Path -LiteralPath $engine)) {
  Write-Output ('AUTHORING BLOCKED: engine missing: ' + $engine)
  exit 2
}

$argv = @($engine, '--workspace', $root, $Command)
switch ($Command) {
  'research' { if (-not $Slug) { Write-Output 'AUTHORING BLOCKED: -Slug required'; exit 2 }; $argv += @('--slug', $Slug); if ($Network) { $argv += '--network' } }
  'author' {
    if (-not $Slug) { Write-Output 'AUTHORING BLOCKED: -Slug required'; exit 2 }
    $argv += @('--slug', $Slug)
    if ($Network) { $argv += '--network' }
    if ($Force) { $argv += '--force' }
    if ($ValidateOnly) { $argv += '--validate-only' }
  }
  'author-ai' {
    if (-not $Slug) { Write-Output 'AUTHORING BLOCKED: -Slug required'; exit 2 }
    $argv += @('--slug', $Slug)
    if ($Force) { $argv += '--force' }
    if ($ValidateOnly) { $argv += '--validate-only' }
    if ($Attempts -gt 0) { $argv += @('--attempts', [string]$Attempts) }
  }
  'auto-topics' {
    $argv += @('--count', [string]$Count)
    if ($Category) { $argv += @('--category', $Category) }
    if ($Dry) { $argv += '--dry' }
  }
  'provider-status' { if ($NoAuth) { $argv += '--no-auth' } }
  'provider-init' { if ($Force) { $argv += '--force' } }
  'validate-pack' {
    if ($Pack) { $argv += @('--pack', $Pack) }
    elseif ($Slug) { $argv += @('--slug', $Slug) }
    else { Write-Output 'AUTHORING BLOCKED: -Slug or -Pack required'; exit 2 }
  }
  'qc' {
    if (-not $Output) { Write-Output 'AUTHORING BLOCKED: -Output required'; exit 2 }
    $argv += @('--output', $Output)
    if ($NoReport) { $argv += '--no-report' }
    if ($NoContactSheet) { $argv += '--no-contact-sheet' }
  }
  'run' {
    if (-not $Slug) { Write-Output 'AUTHORING BLOCKED: -Slug required'; exit 2 }
    $argv += @('--slug', $Slug)
    if ($Network) { $argv += '--network' }
    if ($Force) { $argv += '--force' }
  }
}

& $python @argv
exit $LASTEXITCODE
