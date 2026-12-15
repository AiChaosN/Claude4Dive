@echo off
setlocal
cd /d "%~dp0"
set HF_HUB_DISABLE_SYMLINKS_WARNING=1

if exist ".venv\Scripts\python.exe" goto :haveenv

rem ---- find Python 3.10 or newer: the py launcher first, then python on PATH ----
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto :makeenv
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto :makeenv

echo [Claude4dive] Python 3.10 or newer was not found on this computer.
echo   Install it from python.org (no admin rights needed: keep "Install for current user",
echo   and tick "Add python.exe to PATH"), or run:  winget install -e --id Python.Python.3.12 --scope user
echo   Then run start.bat again.
start "" "https://www.python.org/downloads/windows/"
pause
exit /b 1

:makeenv
echo [Claude4dive] First run: creating a virtual environment with %PY% ...
%PY% -m venv .venv || goto :fail
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul

:haveenv
if not exist ".env" copy ".env.example" ".env" >nul
call :deps requirements.txt core || goto :fail
findstr /r /c:"^CLAUDE4DIVE_STT=browser" ".env" >nul && goto :key
call :deps requirements-voice.txt voice
if errorlevel 1 echo [Claude4dive] Local speech recognition could not be installed, so the browser will listen instead.

:key
findstr /r /c:"^ANTHROPIC_API_KEY=..*" ".env" >nul
if not errorlevel 1 goto :run
if not "%ANTHROPIC_API_KEY%"=="" goto :run
echo [Claude4dive] Put your Claude API key after ANTHROPIC_API_KEY= in .env, save, then run start.bat again.
notepad ".env"
exit /b 1

:run
".venv\Scripts\python.exe" run.py %*
if errorlevel 3 if not errorlevel 4 (pause & exit /b 0)
if errorlevel 1 goto :fail
exit /b 0

:deps
rem Install %1 when it changed since the last successful install.
fc /b "%~1" ".venv\%~2.installed" >nul 2>nul && exit /b 0
echo [Claude4dive] Installing %~1 ...
if "%~2"=="voice" echo   This is the local speech recognizer: about 2 GB, only the first time.
".venv\Scripts\python.exe" -m pip install -r "%~1" || exit /b 1
copy /y "%~1" ".venv\%~2.installed" >nul
exit /b 0

:fail
echo.
echo [Claude4dive] Something went wrong. See the messages above.
pause
exit /b 1
