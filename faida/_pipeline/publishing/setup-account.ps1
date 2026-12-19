<#
  Faida Funda PK - connect one social account, step by step.

  Usage (in your own PowerShell window):
    & "D:\Documents\1 min Codex videos\_pipeline\publishing\setup-account.ps1" -Platform linkedin
  Platforms: youtube, instagram, facebook, tiktok, linkedin  (instagram + facebook share one Meta app)

  1. If the app keys (Client ID / Client Secret) are not stored yet, or -NewKeys
     is given, it asks for them. The secret is typed masked and stored only with
     Windows DPAPI for your Windows user. Nothing is printed or logged.
  2. Opens the login page in your browser (connect flow) and saves the token.
  3. Shows whether that platform is READY.
  Publishing stays dry-run; this script never posts anything.
#>
param(
  [Parameter(Mandatory)][ValidateSet('youtube', 'instagram', 'facebook', 'tiktok', 'linkedin')][string]$Platform,
  [string]$Workspace = 'D:\Documents\1 min Codex videos',
  [switch]$NewKeys,
  [switch]$KeysOnly
)

$ErrorActionPreference = 'Stop'
$cfg = Get-Content -LiteralPath (Join-Path $Workspace '_state\pipeline.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$python = [string]$cfg.runtime.python
$cli = Join-Path $PSScriptRoot 'publish.py'
$env:PYTHONIOENCODING = 'utf-8'

function Get-Doctor {
  $raw = & $python $cli --workspace $Workspace doctor | Out-String
  return ($raw | ConvertFrom-Json)
}

$doc = Get-Doctor
$p = $doc.platforms.$Platform
$haveKeys = $p.checks.client_id_present -and $p.checks.client_secret_present
if ($Platform -eq 'youtube' -and -not $haveKeys) {
  Write-Host 'YouTube keys are imported from the Google JSON file:' -ForegroundColor Yellow
  Write-Host '  publish.ps1 -Command import-credentials -Platform youtube -CredentialFile <path-to-client_secret.json>'
  exit 2
}
if ($Platform -ne 'youtube' -and ($NewKeys -or -not $haveKeys)) {
  Write-Host ''
  Write-Host "[$Platform] App keys (developer portal se copy karein)" -ForegroundColor Cyan
  $id = Read-Host 'Client ID / App ID / Client Key'
  $sec = Read-Host 'Client Secret / App Secret (type hoga to nazar nahi aayega)' -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try {
    $env:MFM_SETKEY_CLIENT_ID = $id.Trim()
    $env:MFM_SETKEY_CLIENT_SECRET = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim()
    $out = & $python $cli --workspace $Workspace set-app-keys --platform $Platform | Out-String
  } finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    Remove-Item Env:\MFM_SETKEY_CLIENT_ID, Env:\MFM_SETKEY_CLIENT_SECRET -ErrorAction SilentlyContinue
  }
  $res = $out | ConvertFrom-Json
  if (-not $res.ok) { Write-Host ('Keys save nahi huin: ' + $res.reason) -ForegroundColor Red; exit 2 }
  Write-Host ('Keys save ho gayin (Windows DPAPI). Redirect URL jo app mein likhna hai: ' + $res.redirect_uri_to_register) -ForegroundColor Green
}
if ($KeysOnly) { exit 0 }

Write-Host ''
Write-Host "[$Platform] Browser mein login page khulega. Login karke 'Allow' dabayein..." -ForegroundColor Cyan
& $python $cli --workspace $Workspace connect --platform $Platform --timeout 300
$connectCode = $LASTEXITCODE

$doc = Get-Doctor
$p = $doc.platforms.$Platform
Write-Host ''
if ($p.status -eq 'READY') {
  Write-Host "[$Platform] READY - account connect ho gaya. (Abhi bhi dry-run: kuch post nahi hoga.)" -ForegroundColor Green
} else {
  Write-Host ("[$Platform] status: {0}" -f $p.status) -ForegroundColor Yellow
  foreach ($r in @($p.reasons)) { Write-Host ('  - ' + $r) }
}
exit $connectCode
