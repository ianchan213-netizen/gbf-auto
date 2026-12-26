@echo off
setlocal
set "REPORT=%TEMP%\RaidDesk-check-%RANDOM%-%RANDOM%.txt"
if not "%~1"=="" set "REPORT=%~f1"
cd /d "%~dp0"
start "" /wait "%~dp0RaidDesk.exe" --check-report "%REPORT%"
set "RESULT=%ERRORLEVEL%"
if not exist "%REPORT%" exit /b 1
type "%REPORT%"
if not "%RESULT%"=="0" exit /b %RESULT%
findstr /x /c:"PASS" "%REPORT%" >nul
exit /b %ERRORLEVEL%
