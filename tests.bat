@echo off
rem Run smoke and default, --smoke only, or --integration for all three.
setlocal
python -V >nul 2>nul
if errorlevel 1 goto launcher
python -I -X utf8 "%~dp0tests\run-packs.py" %*
exit /b %errorlevel%
:launcher
py -3 -I -X utf8 "%~dp0tests\run-packs.py" %*
exit /b %errorlevel%
