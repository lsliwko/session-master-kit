@echo off
rem Start the dashboard detached and print its URL (--stop stops it, --foreground keeps it in this terminal).
rem Usage: dashboard.bat [--dir PROJECT] [--port N] [--stop] [--foreground]
rem   PROJECT = folder the kit is installed in (default: %SESSION_MASTER_PROJECT_DIR%, else the current directory).
rem Run it from this kit checkout; implementation: session-master-kit\kit_cli.py.
setlocal
set "HERE=%~dp0"
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -I "%HERE%session-master-kit\kit_cli.py" dashboard %*
exit /b %errorlevel%
:usepython
python -I "%HERE%session-master-kit\kit_cli.py" dashboard %*
exit /b %errorlevel%
