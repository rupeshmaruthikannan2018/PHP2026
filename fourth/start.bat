@echo off
rem Double-click to install and start ConsentTrace on Windows.
cd /d "%~dp0"
set "PY=py -3"
where py >nul 2>nul || set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul
if errorlevel 1 (
  echo Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/
  if not defined CONSENTTRACE_NO_PAUSE pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe %PY% -m venv .venv
if errorlevel 1 goto failed
rem Only the first time, or after an update that needs other packages.
fc requirements.txt .venv\installed.txt >nul 2>nul
if not errorlevel 1 goto ready
echo Getting three packages from the internet. This happens once and can take a few minutes.
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
copy /y requirements.txt .venv\installed.txt >nul
:ready
set "ARGS=%*"
if "%~1"=="" set "ARGS=serve --open"
if "%~1"=="" echo Starting. Your browser opens by itself. Keep this window open while you use it.
.venv\Scripts\python.exe -m consenttrace %ARGS%
if errorlevel 1 goto failed
exit /b 0
:failed
echo Something went wrong. The message above says what.
if not defined CONSENTTRACE_NO_PAUSE pause
exit /b 1
