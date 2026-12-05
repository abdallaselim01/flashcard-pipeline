@echo off
rem Supervises flashcards.listener at the OS process level: restarts it
rem whenever it exits, for ANY reason. This is a second, independent layer
rem of resilience on top of listener.py's own in-process file-watcher
rem restart -- that mechanism only handles graceful restarts (it needs the
rem process to already be running and its watcher thread alive), so it
rem can't recover from a hard crash at startup (e.g. a syntax error
rem introduced mid-edit importing anki.py/tts.py/etc.). This loop can,
rem since it lives outside the Python process entirely.
rem
rem The project folder is wherever THIS file lives (%~dp0), so moving the project needs no edit here.
rem
rem ONE supervisor at a time: the loop runs inside a redirect to logs\.supervisor.lock, and cmd holds a redirected file exclusively
rem for as long as the loop runs, so a second supervisor (the Startup shortcut and the listener guard task can both start one at
rem logon) cannot open it and exits at once. The lock is released by Windows whenever the supervisor ends, however it ends.
rem Exit code 98 = the listener found its port already taken by another listener: someone else is serving, so this supervisor stops.
rem
rem BACKOFF: a listener that ran for a minute or more was healthy, so after it exits the next start follows in 3 s. One that dies at once
rem (code that does not load) is retried after 3, 6, 12 ... 60 s instead of every 3 s for ever; the first healthy run resets the wait.
setlocal enabledelayedexpansion
cd /d "%~dp0"
if not exist logs mkdir logs
call :main 9>"logs\.supervisor.lock" 2>nul || exit /b 0
exit /b 0

:main
set delay=3
:loop
rem listener.log must not grow for ever: past 5 MB it becomes listener.old.log (one older generation is kept) before the next start.
for %%F in (listener.log) do if %%~zF GTR 5242880 move /y listener.log listener.old.log >nul
call :epoch started
rem the project's own interpreter (.venv); a clone without one uses the "python" on PATH
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -B -u -m flashcards.listener >> listener.log 2>&1
if %errorlevel%==98 exit /b 0
call :epoch ended
set /a ran=ended-started
if %ran% GEQ 60 set delay=3
echo. >> listener.log
echo [supervisor] listener exited after %ran% s - restarting in %delay% s... >> listener.log
timeout /t %delay% /nobreak >nul
if %ran% LSS 60 (set /a delay=delay*2 & if !delay! GTR 60 set delay=60)
goto loop

:epoch
for /f %%t in ('powershell -NoProfile -Command "[int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()"') do set %1=%%t
exit /b 0
