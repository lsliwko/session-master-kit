@echo off
rem Update a project's kit from this checkout: git pull --ff-only, then master.py install PROJECT (project configuration kept).
rem Usage: update.bat [--dir PROJECT] [--no-pull] [--dry-run]
rem   PROJECT = folder the kit is installed in (default: %SESSION_MASTER_PROJECT_DIR%, else the current directory).
rem Run it from this kit checkout; implementation: session-master-kit\kit_cli.py.
setlocal
set "HERE=%~dp0"
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -I "%HERE%session-master-kit\kit_cli.py" update %*
exit /b %errorlevel%
:usepython
python -I "%HERE%session-master-kit\kit_cli.py" update %*
exit /b %errorlevel%
