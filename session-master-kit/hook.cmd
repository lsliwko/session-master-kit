@echo off
rem Hook launcher of the kit for Windows hosts without sh: the hook settings run `"<kit>\hook.cmd" NAME` (NAME: smk\hooks\served.py).
rem Python reads stdin directly and passes the environment in memory. Safety checks fail closed.
setlocal EnableExtensions DisableDelayedExpansion
set "PWD=%CD%"
set "_SMKN=%~1"
set "_SMKG="
for %%N in (hook write-gate codex-patch) do if "%~1"=="%%N" set "_SMKG=1"
set "_SMKK=%~dp0"
set "_SMKI=c%RANDOM%x%RANDOM%x%RANDOM%x%RANDOM%"
set "_SMKR="
set "_SMKP="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if not errorlevel 1 set "_SMKP=py -3"
if not defined _SMKP python -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if not defined _SMKP if not errorlevel 1 set "_SMKP=python"
if not defined _SMKP (
	echo SMK hooks: no Python 3.12 or newer found; hook %_SMKN% did not run 1>&2
	set "_SMKR=0"
	if defined _SMKG set "_SMKR=127"
	goto done
)
%_SMKP% -I "%_SMKK%hook_client.py" "%_SMKN%" "%_SMKI%" -
set "_SMKR=%errorlevel%"

:done
if not defined _SMKR set "_SMKR=0"
if not defined _SMKG exit /b %_SMKR%
if "%_SMKR%"=="0" exit /b 0
if not "%_SMKR%"=="2" echo BLOCKED: the safety check %_SMKN% could not run. If the kit is broken, the user removes this hook from the hook settings. 1>&2
exit /b 2
