@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not "%~2"=="" exit /b 2
if "%~1"=="" (
 echo stop   suspend services and work
 echo check  inspect recovery blockers
 echo resume restore idle services after a green check
 exit /b 0
)
for %%D in ("%~dp0..") do set "SESSION_MASTER_PROJECT_DIR=%%~fD"
set "base=%SESSION_MASTER_PROJECT_DIR%\.smk"
if "%~1"=="check" goto run
if "%~1"=="resume" goto run
if not "%~1"=="stop" exit /b 2
if not exist "%base%\" mkdir "%base%" || exit /b 1
for %%D in ("%base%" "%base%\noservices") do (
 for /f "tokens=1" %%A in ("%%~aD") do call :ordinary %%A || exit /b 1
)
if not exist "%base%\noservices" type nul >>"%base%\noservices"
if not exist "%base%\noservices" exit /b 1
if exist "%base%\noservices\" exit /b 1
echo marker set, stop not yet confirmed
:run
set "interp=py -3"
py -3 -I -V >nul 2>nul
if errorlevel 1 set "interp=python"
%interp% -I "%~dp0master.py" emergency %1
exit /b %errorlevel%
:ordinary
set "attr=%1"
if not "%attr:l=%"=="%attr%" exit /b 1
exit /b 0
