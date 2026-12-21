@echo off
chcp 65001 >nul
setlocal

set "SCRIPT_DIR=%~dp0"

if defined GEMINI_BRIDGE_STATE_DIR (
    if exist "%GEMINI_BRIDGE_STATE_DIR%\install\venv\Scripts\pythonw.exe" (
        start "" /D "%SCRIPT_DIR%" "%GEMINI_BRIDGE_STATE_DIR%\install\venv\Scripts\pythonw.exe" -m bridge_desktop %*
        exit /b 0
    )
    if exist "%GEMINI_BRIDGE_STATE_DIR%\install\venv\Scripts\python.exe" (
        start "" /D "%SCRIPT_DIR%" "%GEMINI_BRIDGE_STATE_DIR%\install\venv\Scripts\python.exe" -m bridge_desktop %*
        exit /b 0
    )
)

set "VENV_PYW=%LOCALAPPDATA%\GeminiBridge\install\venv\Scripts\pythonw.exe"
set "VENV_PY=%LOCALAPPDATA%\GeminiBridge\install\venv\Scripts\python.exe"

if exist "%VENV_PYW%" (
    start "" /D "%SCRIPT_DIR%" "%VENV_PYW%" -m bridge_desktop %*
    exit /b 0
)

if exist "%VENV_PY%" (
    start "" /D "%SCRIPT_DIR%" "%VENV_PY%" -m bridge_desktop %*
    exit /b 0
)

where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" /D "%SCRIPT_DIR%" pythonw -m bridge_desktop %*
    exit /b 0
)

where python >nul 2>nul
if %errorlevel%==0 (
    start "" /D "%SCRIPT_DIR%" python -m bridge_desktop %*
    exit /b 0
)

echo [Gemini Bridge Desktop] 未找到可用的 Python 运行环境。
echo 请先按 README 指引安装 Python 3.11 / 3.12 或 Gemini Bridge 后端服务后再双击启动。
pause
exit /b 1
