@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==================================================
echo   POYO — Windows AI Desktop Voice ^& Vision Buddy
echo   轻量免显卡 · 一键启动脚本
echo ==================================================
echo.

if not exist "config.json" (
    if exist "config.example.json" (
        echo [1/3] 首次启动：自动生成个人 config.json ...
        copy /Y "config.example.json" "config.json" >nul
    )
)
if not exist "memory.txt" (
    if exist "memory.example.txt" (
        copy /Y "memory.example.txt" "memory.txt" >nul
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [2/3] 首次启动：正在创建轻量 Python 虚拟环境（无需显卡，约 20~60 秒）...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_venv.ps1"
    if errorlevel 1 (
        echo.
        echo [提示] Python 环境初始化失败。请确认已安装 Python 3.10+ 并勾选 Add to PATH 后重试。
        pause
        exit /b 1
    )
)

if not exist "POYO.exe" (
    if exist "scripts\poyo_launcher.cs" (
        if exist "%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" (
            if exist "ui_electron\app.ico" (
                "%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /optimize+ /r:System.Windows.Forms.dll /win32icon:"ui_electron\app.ico" /out:"POYO.exe" "scripts\poyo_launcher.cs" >nul 2>nul
            )
        )
    )
)

if exist "ui_electron\dist\Poyo\Poyo.exe" (
    echo [3/3] 正在启动 POYO 桌面悬浮球...
    start "" "ui_electron\dist\Poyo\Poyo.exe"
    exit /b 0
)

where npm >nul 2>nul
if errorlevel 1 (
    echo.
    echo [提示] 未检测到 Node.js / npm。请先安装 Node.js 18+ ^(https://nodejs.org/^) 后再双击启动。
    pause
    exit /b 1
)

if not exist "ui_electron\node_modules" (
    echo [2/3] 首次启动：正在安装 Electron 桌面壳依赖...
    pushd "ui_electron"
    call npm install
    if errorlevel 1 (
        popd
        echo [提示] npm install 失败，请检查网络或尝试设置 npm 镜像源后重试。
        pause
        exit /b 1
    )
    popd
)

echo [3/3] 正在启动 POYO 桌面悬浮球...
pushd "ui_electron"
start "" /B cmd /c "npm start"
popd
exit /b 0
