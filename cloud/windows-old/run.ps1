<#
  VIP Bhai - one cloud run.
    -Mode dryrun : build the slot's video and run the publisher in dry-run (nothing posts, no state saved)
    -Mode slot   : build the slot's video, wait for the slot time, publish (live only if all live gates are on)
#>
param([ValidateSet('dryrun', 'slot')][string]$Mode = 'slot', [string]$Slot = '')
$ErrorActionPreference = 'Continue'
$ws = 'D:\Documents\Stickman Comedy'
$py = "$ws\.venv\Scripts\python.exe"
$vip = "$ws\engine\vip_run.py"
$env:PYTHONIOENCODING = 'utf-8'

if (Test-Path "$ws\_state\PAUSED") { Write-Host 'PAUSED file present: nothing to do'; exit 0 }
if (-not $Slot) { $Slot = if ((Get-Date).Hour -lt 19) { 'morning' } else { 'evening' } }
$date = Get-Date -Format 'yyyy-MM-dd'
$hhmm = @{ morning = '17:00'; evening = '21:00' }[$Slot]
Write-Host "run: mode=$Mode $date $Slot ($hhmm PKT)"

$marker = "$ws\_state\runs\$date-$Slot.json"
if (Test-Path $marker) {
  $mk = Get-Content $marker -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($mk.state -in @('published', 'skipped')) { Write-Host "slot already $($mk.state): nothing to do"; exit 0 }
  # a fresh cloud machine has no video files: forget an earlier build whose file is gone
  if ($mk.video -and -not (Test-Path "$($mk.video.path)")) { Write-Host 'earlier build file is gone: rebuilding'; Remove-Item $marker -Force }
}

& $py $vip build --date $date --slot $Slot
if ($LASTEXITCODE -ne 0) { Write-Host "BUILD FAILED exit=$LASTEXITCODE"; exit 1 }

if ($Mode -eq 'dryrun') {
  & $py $vip publish --date $date --slot $Slot --dry
  exit $LASTEXITCODE
}

# wait for the slot time (posts at 17:00 / 21:00 PKT, or right away if already late)
$at = [datetime]::ParseExact("$date $hhmm", 'yyyy-MM-dd HH:mm', $null)
$wait = [int]($at - (Get-Date)).TotalSeconds
if ($wait -gt 0) { Write-Host "waiting $wait s until $hhmm"; Start-Sleep -Seconds $wait }

for ($i = 1; $i -le 3; $i++) {
  & $py $vip publish --date $date --slot $Slot
  $mk = Get-Content $marker -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($mk.state -eq 'published' -or $mk.dry_run_ok) { Write-Host "publish done (state=$($mk.state))"; exit 0 }
  Write-Host "publish attempt $i did not finish; retrying"; Start-Sleep -Seconds (60 * $i)
}
exit 1
