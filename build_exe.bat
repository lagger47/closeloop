@echo off
REM Build CloseLoop.exe (Windows). Needs Python 3.10+ with internet access to install the build tools.
setlocal
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist .buildenv (
  %PY% -m venv .buildenv || (echo Python 3.10+ is required. & pause & exit /b 1)
)
.buildenv\Scripts\python -m pip install --quiet --upgrade pip
echo Installing build tools (first time takes a few minutes)...
.buildenv\Scripts\python -m pip install --quiet -e . pyinstaller pywebview
echo Building CloseLoop.exe ...
.buildenv\Scripts\pyinstaller --noconfirm packaging\closeloop.spec
echo.
if exist dist\CloseLoop.exe (
  echo Done. Your app is: dist\CloseLoop.exe
  echo Double-click it, or copy it anywhere - it needs nothing else installed.
) else (
  echo Build did not produce dist\CloseLoop.exe - scroll up for the error.
)
pause
