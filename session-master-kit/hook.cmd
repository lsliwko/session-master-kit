@echo off
rem Hook launcher of the kit for Windows hosts without sh: the hook settings run `"<kit>\hook.cmd" NAME` (NAME: smk\hooks\served.py).
rem Same steps as hook.sh: curl.exe sends the hook input and the environment (`set`) to the SMK server, 3 tries with the same
rem request id, at most ~5 s; the server key comes from the curl config file of the state folder, never from the command line.
rem No curl, no server or no answer: hook_client.py (starts the server, runs guards here, keeps the records of the other hooks
rem in the waiting folder). Errors of other hooks never fail the host. The safety checks (git and write protection) refuse the
rem call (exit 2) when they cannot run.
setlocal EnableExtensions DisableDelayedExpansion
set "_SMKT=%TEMP%\smk-hook-%RANDOM%%RANDOM%%RANDOM%"
rem The folder of the call goes with the environment (PWD, as hook.sh): a header value would need URL encoding (the server decodes X-SMK-Cwd).
set "PWD=%CD%"
set > "%_SMKT%.e" 2>nul
set "_SMKN=%~1"
set "_SMKG="
for %%N in (hook write-gate codex-patch) do if "%~1"=="%%N" set "_SMKG=1"
set "_SMKK=%~dp0"
set "_SMKI=c%RANDOM%x%RANDOM%x%RANDOM%x%RANDOM%"
set "_SMKR="
set "_SMKO=0"
set "_SMKX=0"
rem kit_loader.side_folder(): the path of the kit folder with "+" for "\", without ":"; a path with a "+" goes to the Python client.
set "_SMKQ=%_SMKK:~0,-1%"
set "_SMKQ=%_SMKQ::=%"
set "_SMKR=%USERPROFILE%\.cache\claude-master"
if defined SESSION_MASTER_STATE_ROOT set "_SMKR=%SESSION_MASTER_STATE_ROOT%"
set "_SMKC=%_SMKR%\machine\files\%_SMKQ:\=+%\server.curl"
if not "%_SMKQ:+=%"=="%_SMKQ%" set "_SMKC="
set "_SMKR="
if defined SESSION_MASTER_DIR set "_SMKC=%SESSION_MASTER_DIR%\server.curl"
set "_SMKU=%_SMKT:\=/%"
curl.exe -sS -T - "file:///%_SMKU%" 2>nul
if errorlevel 1 findstr "^" > "%_SMKT%"
if not exist "%_SMKC%" goto client
rem A line of a value of several lines can look like a variable: such a name is not defined, and the client sends the call instead.
for /f "usebackq eol== delims==" %%A in ("%_SMKT%.e") do if not defined %%A goto client
for %%A in ("%_SMKT%.e") do set "_SMKS=%%~zA"
call :send ""
if not "%_SMKE%"=="0" goto failed
for /f "usebackq tokens=1,* delims=: " %%a in ("%_SMKT%.h") do (
	if /i "%%a"=="X-SMK-Rc" set "_SMKR=%%b"
	if /i "%%a"=="X-SMK-Out-Bytes" set "_SMKO=%%b"
	if /i "%%a"=="X-SMK-Err-Bytes" set "_SMKX=%%b"
)
if not defined _SMKR goto client
if "%_SMKX%"=="0" (
	if not "%_SMKO%"=="0" type "%_SMKT%.o"
	goto done
)
if "%_SMKO%"=="0" (
	type "%_SMKT%.o" 1>&2
	goto done
)
rem Both parts: cmd cannot split bytes, so the same call is asked again (the server answers it from its memory) for each part.
call :send "X-SMK-Part: out"
if "%_SMKE%"=="0" type "%_SMKT%.o"
call :send "X-SMK-Part: err"
if "%_SMKE%"=="0" type "%_SMKT%.o" 1>&2
goto done

:failed
rem curl used up to ~4 s (a killed server leaves its config file; cmd has no cheap pid check): the client only tries once more.
set "SMK_HOOK_BUDGET=1"
:client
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
%_SMKP% -I "%_SMKK%hook_client.py" "%_SMKN%" "%_SMKI%" "%_SMKT%"
set "_SMKR=%errorlevel%"

:done
del /q "%_SMKT%" "%_SMKT%.e" "%_SMKT%.h" "%_SMKT%.o" >nul 2>nul
if not defined _SMKR set "_SMKR=0"
if not defined _SMKG exit /b %_SMKR%
if "%_SMKR%"=="0" exit /b 0
if not "%_SMKR%"=="2" echo BLOCKED: the safety check %_SMKN% could not run. If the kit is broken, the user removes this hook from the hook settings. 1>&2
exit /b 2

:send
rem One request (curl repeats it up to 2 times on connection errors and 5xx); %1 = an extra header or "". Sets _SMKE.
set "_SMKH=%~1"
if not defined _SMKH set "_SMKH=X-SMK-Part:"
curl.exe -sS -K "%_SMKC%" -H "X-SMK-Hook-Name: %_SMKN%" -H "X-SMK-Id: %_SMKI%" -H "X-SMK-Env-Bytes: %_SMKS%" -H "%_SMKH%" ^
	-H "Content-Type: application/octet-stream" --data-binary "@%_SMKT%" --data-binary "@%_SMKT%.e" -D "%_SMKT%.h" -o "%_SMKT%.o" ^
	--retry 2 --retry-connrefused --retry-delay 1 --connect-timeout 1 --max-time 4.5 --retry-max-time 4 2>nul
set "_SMKE=%errorlevel%"
exit /b 0
