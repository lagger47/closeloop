@echo off
REM CloseLoop one-click start (Windows). Needs Python 3.10+ from python.org (tick "Add python.exe to PATH").
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist .venv (
  echo First run: setting up, about a minute...
  %PY% -m venv .venv || (echo Python 3.10+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
  .venv\Scripts\python -m pip install --quiet --upgrade pip
  .venv\Scripts\python -m pip install --quiet -e .
)
echo CloseLoop is starting at http://127.0.0.1:8000  (close this window to stop)
start "" http://127.0.0.1:8000
.venv\Scripts\closeloop serve --port 8000
pause
