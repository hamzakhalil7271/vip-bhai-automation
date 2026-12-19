<# Copy the run's state (used episodes, run markers, ledger, posts) back into the repo.
   Logins, runner-only config and locks are never copied. #>
$ws = 'D:\Documents\Stickman Comedy'
$dst = Join-Path $env:GITHUB_WORKSPACE 'workspace\_state'
robocopy "$ws\_state" $dst /E /XD tokens locks oauth-pending writer-work /XF pipeline.json PAUSED tick.lock *.tmp /NFL /NDL /NJH /NJS | Out-Null
robocopy "$ws\_pipeline\packs" (Join-Path $env:GITHUB_WORKSPACE 'workspace\_pipeline\packs') /E /NFL /NDL /NJH /NJS | Out-Null
git -C $env:GITHUB_WORKSPACE config user.name 'vip-bhai-bot'
git -C $env:GITHUB_WORKSPACE config user.email 'vip-bhai-bot@users.noreply.github.com'
git -C $env:GITHUB_WORKSPACE add -A workspace
git -C $env:GITHUB_WORKSPACE diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
  git -C $env:GITHUB_WORKSPACE commit -m ("state after {0} run" -f (Get-Date -Format 'yyyy-MM-dd HH:mm')) | Out-Null
  for ($i = 1; $i -le 4; $i++) {
    git -C $env:GITHUB_WORKSPACE pull --rebase --quiet
    git -C $env:GITHUB_WORKSPACE push --quiet
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds (5 * $i)
  }
}
exit 0
