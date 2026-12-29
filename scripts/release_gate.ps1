<#
.SYNOPSIS
  POYO one-click local verification, dist sync, SHA-256 check, and zero-leak gate.
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts/release_gate.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts/release_gate.ps1 -BuildDist
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts/release_gate.ps1 -CheckOnly
#>
param(
    [switch]$BuildDist,
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$ui = Join-Path $root "ui_electron"
$distApp = Join-Path $ui "dist\Poyo\resources\app"
$failed = New-Object System.Collections.Generic.List[string]

function Add-Fail([string]$msg) {
    Write-Host "  [FAIL] $msg" -ForegroundColor Red
    $failed.Add($msg) | Out-Null
}

function Add-Pass([string]$msg) {
    Write-Host "  [PASS] $msg" -ForegroundColor Green
}

Write-Host "=== POYO Release Gate ===" -ForegroundColor Cyan
Write-Host "Root: $root"

# ------------------------------------------------------------------
# [1/5] Python syntax compile check
# ------------------------------------------------------------------
Write-Host "`n[1/5] Checking Python syntax..."
$pyFiles = @()
foreach ($sub in @("app", "skills")) {
    $p = Join-Path $root $sub
    if (Test-Path $p) {
        $pyFiles += Get-ChildItem -Path $p -Recurse -File -Filter "*.py" |
            Where-Object { $_.FullName -notmatch "__pycache__|\.bak" }
    }
}
foreach ($single in @("ui_web\host_comp.py", "ui_web\doodle.py")) {
    $sp = Join-Path $root $single
    if (Test-Path $sp) { $pyFiles += Get-Item $sp }
}

$pyErr = 0
foreach ($f in $pyFiles) {
    & $py -m py_compile $f.FullName 2>$null
    if ($LASTEXITCODE -ne 0) {
        Add-Fail "py_compile failed: $($f.FullName)"
        $pyErr++
    }
}
if ($pyErr -eq 0) {
    Add-Pass "Python syntax OK ($($pyFiles.Count) files)"
}

# ------------------------------------------------------------------
# [2/5] Electron JS, inline HTML <script>, and JSON check
# ------------------------------------------------------------------
Write-Host "`n[2/5] Checking Electron JS, inline scripts, and JSON..."
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $nodeCmd) {
    Add-Fail "node not found on PATH"
} else {
    $jsFiles = @(
        (Join-Path $ui "main.js"),
        (Join-Path $ui "preload.js"),
        (Join-Path $ui "renderer\i18n.js")
    )
    $jsErr = 0
    foreach ($jf in $jsFiles) {
        if (Test-Path $jf) {
            & node --check $jf 2>$null
            if ($LASTEXITCODE -ne 0) {
                Add-Fail "node --check failed: $jf"
                $jsErr++
            }
        }
    }

    $htmlCheckScript = @'
import re, subprocess, sys, tempfile, os
html_paths = sys.argv[1:]
bad = 0
for p in html_paths:
    txt = open(p, encoding="utf-8").read()
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", txt, flags=re.S | re.I)
    for idx, code in enumerate(blocks, 1):
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(code)
            tpath = tf.name
        try:
            r = subprocess.run(["node", "--check", tpath], capture_output=True, text=True)
            if r.returncode != 0:
                print(f"INLINE_JS_FAIL:{p}#script{idx}:{r.stderr.strip()}")
                bad += 1
        finally:
            os.remove(tpath)
sys.exit(1 if bad else 0)
'@
    $tmpPy = [System.IO.Path]::GetTempFileName() + ".py"
    Set-Content -Path $tmpPy -Value $htmlCheckScript -Encoding UTF8
    try {
        $htmlOut = & $py $tmpPy (Join-Path $ui "renderer\index.html") (Join-Path $ui "renderer\settings.html") 2>&1
        if ($LASTEXITCODE -ne 0) {
            Add-Fail "Inline HTML <script> syntax error: $htmlOut"
            $jsErr++
        }
    } finally {
        Remove-Item -Force $tmpPy -ErrorAction SilentlyContinue
    }
    if ($jsErr -eq 0) {
        Add-Pass "Electron JS & inline HTML scripts syntax OK"
    }
}

$jsonFiles = @(
    (Join-Path $root "config.example.json"),
    (Join-Path $ui "package.json"),
    (Join-Path $ui "renderer\locales\en.json"),
    (Join-Path $ui "renderer\locales\zh-CN.json")
)
$skillJsons = Get-ChildItem -Path (Join-Path $root "skills") -Recurse -File -Filter "skill.json" -ErrorAction SilentlyContinue
foreach ($sj in $skillJsons) { $jsonFiles += $sj.FullName }

$jsonErr = 0
foreach ($jf in $jsonFiles) {
    if (Test-Path $jf) {
        try {
            Get-Content -Raw -Encoding UTF8 $jf | ConvertFrom-Json | Out-Null
        } catch {
            Add-Fail "Invalid JSON: $jf ($($_.Exception.Message))"
            $jsonErr++
        }
    }
}
if ($jsonErr -eq 0) {
    Add-Pass "JSON manifests & locales valid ($($jsonFiles.Count) files)"
}

# ------------------------------------------------------------------
# [3/5] Sync ui_electron source -> dist and verify SHA-256
# ------------------------------------------------------------------
Write-Host "`n[3/5] Syncing & verifying Electron dist SHA-256..."
if ($BuildDist -and (-not $CheckOnly)) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $ui "make_dist.ps1")
    if ($LASTEXITCODE -ne 0) {
        Add-Fail "make_dist.ps1 failed"
    }
}

$syncPairs = @(
    "main.js",
    "preload.js",
    "package.json",
    "renderer\index.html",
    "renderer\settings.html",
    "renderer\shell.css",
    "renderer\i18n.js",
    "renderer\locales\en.json",
    "renderer\locales\zh-CN.json"
)

if (-not (Test-Path $distApp)) {
    Write-Host "  [SKIP] ui_electron\dist\Poyo not found (run with -BuildDist to create)" -ForegroundColor Yellow
} else {
    $hashMismatch = 0
    foreach ($rel in $syncPairs) {
        $src = Join-Path $ui $rel
        $dst = Join-Path $distApp $rel
        if (-not (Test-Path $src)) { continue }
        if (-not $CheckOnly) {
            $dstDir = Split-Path -Parent $dst
            if (-not (Test-Path $dstDir)) { New-Item -ItemType Directory -Force $dstDir | Out-Null }
            Copy-Item -Force $src $dst
        }
        if (-not (Test-Path $dst)) {
            Add-Fail "Missing in dist: $rel"
            $hashMismatch++
            continue
        }
        $h1 = (Get-FileHash -Algorithm SHA256 $src).Hash
        $h2 = (Get-FileHash -Algorithm SHA256 $dst).Hash
        if ($h1 -ne $h2) {
            Add-Fail "SHA-256 mismatch for $rel (src=$h1, dist=$h2)"
            $hashMismatch++
        }
    }
    if ($hashMismatch -eq 0) {
        Add-Pass "dist synced & SHA-256 matched ($($syncPairs.Count) files)"
    }
}

# ------------------------------------------------------------------
# [4/5] Core static contract checks (prevent known regressions)
# ------------------------------------------------------------------
Write-Host "`n[4/5] Running static regression checks..."
$settingsTxt = Get-Content -Raw -Encoding UTF8 (Join-Path $ui "renderer\settings.html")
$mainTxt = Get-Content -Raw -Encoding UTF8 (Join-Path $ui "main.js")
$enTxt = Get-Content -Raw -Encoding UTF8 (Join-Path $ui "renderer\locales\en.json")

# 4a. No duplicate EventSource instantiation in settings.html
$esMatches = [regex]::Matches($settingsTxt, "new\s+EventSource\s*\(")
if ($esMatches.Count -gt 1) {
    Add-Fail "settings.html has $($esMatches.Count) 'new EventSource(' calls (expected <= 1)"
} else {
    Add-Pass "settings.html EventSource count OK ($($esMatches.Count))"
}

# 4b. 4-engine labels and #engHint present in settings.html & en.json
$mustHaveSettings = @("Gemini 全能", "OpenAI / 更多", "DeepSeek 文本", "本地 Ollama", "engHint")
$missingLabels = @()
foreach ($tok in $mustHaveSettings) {
    if ($settingsTxt.IndexOf($tok) -lt 0) { $missingLabels += $tok }
}
foreach ($tok in @("Gemini All-in-One", "OpenAI / More", "DeepSeek Text", "Local Ollama")) {
    if ($enTxt.IndexOf($tok) -lt 0) { $missingLabels += "en.json:$tok" }
}
if ($missingLabels.Count -gt 0) {
    Add-Fail "Missing 4-engine UI labels: $($missingLabels -join ', ')"
} else {
    Add-Pass "4-engine ZH/EN labels & #engHint present"
}

# 4c. Prevent re-introducing high-frequency setInterval moveTop() freeze
if ($mainTxt -match "setInterval\s*\([^)]*moveTop") {
    Add-Fail "main.js contains setInterval(...moveTop...) which causes DX12 fullscreen freeze"
} else {
    Add-Pass "main.js free of setInterval moveTop() regression"
}

# 4d. skills/loader.py discovers built-in skills cleanly
$skillCheck = & $py -c "import sys; sys.path.insert(0, r'$root'); from skills.loader import discover_skills; s = discover_skills(); print(len(s), ','.join(x.get('id','') for x in s))" 2>&1
if ($LASTEXITCODE -ne 0) {
    Add-Fail "skills.loader.discover_skills() failed: $skillCheck"
} else {
    Add-Pass "skills/loader.py OK -> $skillCheck"
}

# ------------------------------------------------------------------
# [5/5] Zero-leak audit (if local_git_publish/verify_zero_leak.py exists)
# ------------------------------------------------------------------
Write-Host "`n[5/5] Running zero-leak audit..."
$leakScript = Join-Path $root "local_git_publish\verify_zero_leak.py"
if (Test-Path $leakScript) {
    $leakOut = & $py $leakScript 2>&1
    if ($LASTEXITCODE -ne 0) {
        Add-Fail "verify_zero_leak.py reported errors"
        $leakOut | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkYellow }
    } else {
        $summary = ($leakOut | Select-String -Pattern "^(CANDIDATE_COUNT|ERRORS|ZERO_LEAK_PASS)=") -join " | "
        Add-Pass "Zero-leak audit passed ($summary)"
    }
} else {
    Write-Host "  [SKIP] local_git_publish\verify_zero_leak.py not present" -ForegroundColor Yellow
}

# ------------------------------------------------------------------
# Final verdict
# ------------------------------------------------------------------
Write-Host ""
if ($failed.Count -gt 0) {
    Write-Host "RELEASE_GATE_PASS=false ($($failed.Count) failure(s))" -ForegroundColor Red
    exit 1
} else {
    Write-Host "RELEASE_GATE_PASS=true" -ForegroundColor Green
    exit 0
}
