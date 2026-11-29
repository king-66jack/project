@echo off
setlocal EnableExtensions
rem T-006 one-command install & start. Entry stays inside server/ (Lead decision:
rem no root setup.bat). FFmpeg is only checked, never installed. Models are only
rem checked, never auto-downloaded. See server/setup_and_start.py for details.
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
  echo [ERROR] uv not found. Install it first: winget install astral-sh.uv
  exit /b 1
)

rem Keep tool caches inside server/ (write-boundary contract).
if not defined UV_CACHE_DIR set "UV_CACHE_DIR=%~dp0.uv-cache"
if not defined npm_config_cache set "npm_config_cache=%~dp0.npm-cache"

echo [1/2] Sync backend environment (server\.venv, frozen uv.lock)...
uv sync --frozen
if errorlevel 1 (
  echo [ERROR] Backend environment sync failed. See output above.
  exit /b 1
)

echo [2/2] Run setup and start orchestrator...
".venv\Scripts\python.exe" "setup_and_start.py" %*
exit /b %ERRORLEVEL%