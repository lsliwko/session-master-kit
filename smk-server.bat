@echo off
rem Start the SMK server of a project (dashboard + API, the one writer of the ledger) and print its address.
rem Already running: prints the address and pid, exit 0. Every attempt writes a start log (<state folder>\server-start\).
rem Usage: smk-server.bat [--dir PROJECT] [--port N] [--stop [--all] | --status]
setlocal
set "HERE=%~dp0"
if not exist "%HERE%kit_cli.py" set "HERE=%HERE%session-master-kit\"
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if errorlevel 1 goto usepython
py -3 -I "%HERE%kit_cli.py" server %*
exit /b %errorlevel%
:usepython
python -I "%HERE%kit_cli.py" server %*
exit /b %errorlevel%
