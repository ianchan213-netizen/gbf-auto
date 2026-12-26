@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if "%~1"=="" goto desk
if /i "%~1"=="desk" goto desk
if /i "%~1"=="web" goto web
if /i "%~1"=="web-hidden" goto web
if /i "%~1"=="cdp" goto cdp
if /i "%~1"=="desktop-cli" goto desktopcli
if /i "%~1"=="build" goto build
echo Usage: GBF.bat [desk ^| web ^| cdp ^| desktop-cli ^| build]
exit /b 1

:desk
if exist "dist\RaidDesk\RaidDesk.exe" (
  start "" "dist\RaidDesk\RaidDesk.exe"
  exit /b 0
)
set "CHECK=import sys, struct, tkinter; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8"
if not exist ".raid-venv\Scripts\python.exe" (
  call :make_env
  if errorlevel 1 goto fail
)
".raid-venv\Scripts\python.exe" -c "%CHECK%"
if errorlevel 1 goto fail
".raid-venv\Scripts\python.exe" -c "import numpy, PIL, tkinter, tesserocr, opencc" >nul 2>nul
if errorlevel 1 (
  ".raid-venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto fail
)
".raid-venv\Scripts\python.exe" prepare_ocr.py
if errorlevel 1 goto fail
".raid-venv\Scripts\python.exe" raid_desk.py
if errorlevel 1 goto fail
exit /b 0
:make_env
py -3.12 -c "%CHECK%" >nul 2>nul
if not errorlevel 1 (
  py -3.12 -m venv .raid-venv
  exit /b
)
python -c "%CHECK%" >nul 2>nul
if errorlevel 1 exit /b 1
python -m venv .raid-venv
exit /b
:fail
echo Raid Desk could not start. Check Python 3.12 x64 with Tk and the messages above.
pause
exit /b 1

:web
set "ENTRY=gbf_webui.py"
goto python
:cdp
set "ENTRY=gbf_cdp.py"
goto python
:desktopcli
set "ENTRY=gbf_auto.py"
goto python
:python
set "PYCMD="
if exist ".raid-venv\Scripts\python.exe" (
  ".raid-venv\Scripts\python.exe" -c "import numpy, PIL" >nul 2>nul
  if not errorlevel 1 set "PYCMD=.raid-venv\Scripts\python.exe"
)
if not defined PYCMD if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import numpy, PIL" >nul 2>nul
  if not errorlevel 1 set "PYCMD=.venv\Scripts\python.exe"
)
if not defined PYCMD (
  py -3 -c "import numpy, PIL" >nul 2>nul
  if not errorlevel 1 set "PYCMD=py -3"
)
if not defined PYCMD (
  python -c "import numpy, PIL" >nul 2>nul
  if not errorlevel 1 set "PYCMD=python"
)
if not defined PYCMD (
  echo Python 3 with numpy and Pillow was not found.
  echo Run GBF.bat first to set up Raid Desk.
  pause
  exit /b 1
)
if /i "%~1"=="web-hidden" goto hidden
set "ARGS="
shift
:collect_args
if "%~1"=="" goto launch
set "ARGS=%ARGS% %1"
shift
goto collect_args
:launch
%PYCMD% "%ENTRY%" %ARGS%
exit /b %errorlevel%
:hidden
if "%PYCMD%"=="py -3" (
  start "" pyw -3 "%ENTRY%"
) else if "%PYCMD%"=="python" (
  start "" pythonw "%ENTRY%"
) else (
  for %%P in ("%PYCMD%") do start "" "%%~dpPpythonw.exe" "%ENTRY%"
)
exit /b 0
:build
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0packaging\build-windows.ps1"
exit /b %errorlevel%
