@echo off
rem List the current (open) tasks of a project (wraps `master.py t-list`); --all adds the closed ones.
rem Usage: tasks-list.bat [--dir PROJECT] [--project LABEL] [--all] [--full | --flat] [--paused] [--only-provider PROVIDER]
rem   PROJECT = folder the kit is installed in (default: %SESSION_MASTER_PROJECT_DIR%, else the current directory).
rem Run it from this kit checkout; implementation: session-master-kit\kit_cli.py.
setlocal
set "HERE=%~dp0"
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -I "%HERE%session-master-kit\kit_cli.py" tasks-list %*
exit /b %errorlevel%
:usepython
python -I "%HERE%session-master-kit\kit_cli.py" tasks-list %*
exit /b %errorlevel%
