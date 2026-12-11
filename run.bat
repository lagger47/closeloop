@echo off
setlocal EnableDelayedExpansion
REM CloseLoop one-click start (Windows). Needs Python 3.10 or newer.
cd /d "%~dp0"

if not exist "pyproject.toml" (
  echo.
  echo This file must be run from the unzipped closeloop folder.
  echo Right-click closeloop.zip, choose "Extract All...", then open the extracted closeloop folder and run run.bat there.
  echo.
  pause
  exit /b 1
)

REM A setup folder from an earlier failed run is rebuilt.
if exist ".venv" if not exist ".venv\Scripts\closeloop.exe" (
  echo Removing an incomplete setup from an earlier run...
  rmdir /s /q ".venv"
)

if exist ".venv\Scripts\closeloop.exe" goto run

set "PY="
for %%V in (3.13 3.12 3.11 3.10 3) do (
  if not defined PY (
    py -%%V -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=py -%%V"
  )
)
for %%C in (python python3) do (
  if not defined PY (
    %%C -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=%%C"
  )
)
if not defined PY (
  for /d %%D in ("%LocalAppData%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "%ProgramFiles(x86)%\Python3*") do (
    if not defined PY if exist "%%~D\python.exe" (
      "%%~D\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY="%%~D\python.exe""
    )
  )
)

if not defined PY (
  echo.
  echo Could not find Python 3.10 or newer on this computer.
  echo Versions found:
  py --list 2>nul
  where python 2>nul
  echo.
  echo Fix: reinstall Python from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
  echo or turn off the Microsoft Store "python.exe" alias in Settings ^> Apps ^> Advanced app settings ^> App execution aliases.
  echo.
  pause
  exit /b 1
)

echo Using Python:
!PY! --version
echo First run: setting up, about a minute...
!PY! -m venv .venv
if errorlevel 1 (
  echo.
  echo Could not create the setup folder .venv in "%CD%".
  echo Move the closeloop folder somewhere you can write to, e.g. Documents, and try again.
  pause
  exit /b 1
)
".venv\Scripts\python" -m pip install --quiet --upgrade pip
".venv\Scripts\python" -m pip install --quiet -e .
if not exist ".venv\Scripts\closeloop.exe" (
  echo.
  echo Installing the app's packages failed. Check your internet connection, or a company proxy, and run run.bat again.
  pause
  exit /b 1
)

:run
echo CloseLoop is starting at http://127.0.0.1:8000  - close this window to stop
start "" http://127.0.0.1:8000
".venv\Scripts\closeloop" serve --port 8000
pause
