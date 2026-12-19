<#
  VIP Bhai - prepare a GitHub Actions Windows runner so the laptop pipeline runs
  unchanged: same folder paths, same tools, Pakistan time.
#>
$ErrorActionPreference = 'Stop'
$repo = $env:GITHUB_WORKSPACE
$ws = 'D:\Documents\Stickman Comedy'
$fa = 'D:\Documents\1 min Codex videos'

tzutil /s "Pakistan Standard Time"
Write-Host ("local time now: {0}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm'))

# 1. folders at the laptop's paths
New-Item -ItemType Directory -Force -Path $ws, $fa | Out-Null
robocopy "$repo\workspace" $ws /E /NFL /NDL /NJH /NJS | Out-Null
robocopy "$repo\faida" $fa /E /NFL /NDL /NJH /NJS | Out-Null
New-Item -ItemType Directory -Force -Path "$ws\_logs", "$ws\_state\publishing\tokens", "$ws\_state\locks" | Out-Null

# 2. one python venv for render + publisher (all stdlib besides these)
$venv = "$ws\.venv"
python -m venv $venv
& "$venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check skia-python numpy pillow edge-tts
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
& "$venv\Scripts\python.exe" -c "import skia, numpy, PIL, edge_tts; print('venv ok', skia.__version__)"
if ($LASTEXITCODE -ne 0) { throw 'venv check failed' }

# 3. tools
$ffDir = 'C:\ProgramData\chocolatey\bin'
if (-not (Test-Path "$ffDir\ffprobe.exe")) { choco install ffmpeg -y --no-progress | Out-Null }
if (-not (Test-Path "$ffDir\ffmpeg.exe")) { throw 'ffmpeg not installed' }
$opencode = (Get-Command opencode.cmd -ErrorAction SilentlyContinue).Source
if (-not $opencode) { $opencode = (Get-Command opencode.exe -ErrorAction SilentlyContinue).Source }
Write-Host "ffmpeg=$ffDir opencode=$opencode"
if ($opencode) { "MFM_OPENCODE_CLI=$opencode" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8 }
"MFM_OPENCODE_SKIP_AUTH=1" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8

# 4. runner-only config (never synced back)
$pp = "$ws\_state\pipeline.json"
$p = Get-Content $pp -Raw -Encoding UTF8 | ConvertFrom-Json
$p.runtime.python = "$venv\Scripts\python.exe"
$p.runtime.render_python = "$venv\Scripts\python.exe"
$p.runtime.ffmpeg_dir = $ffDir
[IO.File]::WriteAllText($pp, ($p | ConvertTo-Json -Depth 50), (New-Object Text.UTF8Encoding $false))

# 5. logins from the GitHub secret into the runner's own DPAPI store
& "$venv\Scripts\python.exe" "$repo\cloud\bootstrap.py"
if ($LASTEXITCODE -ne 0) { throw 'bootstrap failed' }
