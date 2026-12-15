@echo off
rem Add a task to a project's task ledger (wraps `master.py t-add`).
rem Usage: tasks-add.bat [--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]
rem   PROJECT = folder the kit is installed in (default: %SESSION_MASTER_PROJECT_DIR%, else the current directory).
rem Run it from this kit checkout; implementation: session-master-kit\kit_cli.py.
setlocal
set "HERE=%~dp0"
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -I "%HERE%session-master-kit\kit_cli.py" tasks-add %*
exit /b %errorlevel%
:usepython
python -I "%HERE%session-master-kit\kit_cli.py" tasks-add %*
exit /b %errorlevel%
