$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot

# Auto-detect real Python 3.10+ (skips 0-byte Microsoft Store WindowsApps stub)
$pyCmd = $null
$pyArgs = @()
function Test-RealPython($cmd, $extraArgs) {
    try {
        $v = & $cmd @extraArgs -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v -match '^\d+\.\d+$') { return $v.Trim() }
    } catch {}
    return $null
}

$ver = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    $ver = Test-RealPython 'py' @('-3')
    if ($ver) { $pyCmd = 'py'; $pyArgs = @('-3') }
}
if (-not $pyCmd -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $ver = Test-RealPython 'python' @()
    if ($ver) { $pyCmd = 'python'; $pyArgs = @() }
}
if (-not $pyCmd) {
    Write-Host "[ERROR] 未检测到可用的 Python 3.10+，请先安装 Python (https://www.python.org/downloads/) 并勾选 Add Python to PATH。" -ForegroundColor Red
    exit 1
}
$parts = $ver.Split('.')
if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 10)) {
    Write-Host "[ERROR] 检测到 Python $ver，POYO 需要 Python 3.10 及以上版本。" -ForegroundColor Red
    exit 1
}

Write-Host "[POYO] 使用 Python $ver 创建轻量 CPU 虚拟环境（无需显卡，仅需 3 个轻量依赖）..."
& $pyCmd @pyArgs -m venv "$root\.venv"
$vpy = "$root\.venv\Scripts\python.exe"
$ErrorActionPreference = 'Continue'
& $vpy -m pip install --upgrade pip --quiet
& $vpy -m pip install -r "$root\requirements.txt"
if ($LASTEXITCODE -ne 0) {
    Write-Host "[POYO] 默认 PyPI 源较慢或连接失败，自动切换清华镜像源重试..." -ForegroundColor Yellow
    & $vpy -m pip install -r "$root\requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
}
$ErrorActionPreference = 'Stop'
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] 依赖安装失败，请检查网络连接后重试。" -ForegroundColor Red
    exit 1
}
& $vpy -c "import sounddevice, PIL, edge_tts; print('DEPS_OK')"
