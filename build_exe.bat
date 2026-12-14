@echo off
setlocal EnableDelayedExpansion
REM Build CloseLoop.exe (Windows). Needs Python 3.10 or newer and internet access the first time.
cd /d "%~dp0"

if not exist "pyproject.toml" (
  echo.
  echo This file must be run from the unzipped closeloop folder.
  echo Right-click closeloop.zip, choose "Extract All...", then open the extracted closeloop folder and run build_exe.bat there.
  echo.
  pause
  exit /b 1
)

REM A build folder from an earlier failed run is rebuilt.
if exist ".buildenv" if not exist ".buildenv\Scripts\python.exe" (
  echo Removing an incomplete setup from an earlier run...
  rmdir /s /q ".buildenv"
)

if exist ".buildenv\Scripts\pyinstaller.exe" goto build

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
echo Setting up the build (first time takes a few minutes)...
!PY! -m venv .buildenv
if errorlevel 1 (
  echo.
  echo Could not create the build folder .buildenv in "%CD%".
  echo Move the closeloop folder somewhere you can write to, e.g. Documents, and try again.
  pause
  exit /b 1
)
".buildenv\Scripts\python" -m pip install --quiet --upgrade pip
echo Installing build tools...
".buildenv\Scripts\python" -m pip install --quiet -e . pyinstaller pywebview
if not exist ".buildenv\Scripts\pyinstaller.exe" (
  echo.
  echo Installing the build tools failed. Check your internet connection, or a company proxy, and run build_exe.bat again.
  pause
  exit /b 1
)

:build
echo Building CloseLoop.exe ...
".buildenv\Scripts\pyinstaller" --noconfirm packaging\closeloop.spec
echo.
if exist "dist\CloseLoop.exe" (
  echo Done. Your app is: dist\CloseLoop.exe
  echo Double-click it, or copy it anywhere - it needs nothing else installed.
) else (
  echo Build did not produce dist\CloseLoop.exe - scroll up for the error.
)
pause
