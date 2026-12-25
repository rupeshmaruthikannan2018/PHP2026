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
.venv\Scripts\python.exe -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
set "ARGS=%*"
if "%~1"=="" set "ARGS=serve --open"
echo Starting. The first start trains two models and takes about a minute.
.venv\Scripts\python.exe -m consenttrace %ARGS%
if errorlevel 1 goto failed
rem Keep the window open after data files were dropped here, so the text can be read.
if /i "%~x1"==".csv" if not defined CONSENTTRACE_NO_PAUSE pause
exit /b 0
:failed
echo Something went wrong. The message above says what.
if not defined CONSENTTRACE_NO_PAUSE pause
exit /b 1
