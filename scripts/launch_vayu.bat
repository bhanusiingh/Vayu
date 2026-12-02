@echo off
setlocal
set "REPO_DIR=%~dp0.."
cd /d "%REPO_DIR%"
if exist "%REPO_DIR%\.venv\Scripts\pythonw.exe" (
    start "" "%REPO_DIR%\.venv\Scripts\pythonw.exe" -m vayu --hud --restart %*
) else (
    start "" pythonw -m vayu --hud --restart %*
)
