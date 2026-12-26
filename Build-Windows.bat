@echo off
setlocal
cd /d "%~dp0"
if not exist ".raid-venv\Scripts\python.exe" (
  echo Please run the RaidDesk.bat once first.
  pause
  exit /b 1
)
".raid-venv\Scripts\python.exe" -m pip install "pyinstaller>=6.8,<7"
if errorlevel 1 goto fail
".raid-venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm --onedir --windowed --name RaidDesk --add-data "cdp_engine\page.js;cdp_engine" --add-data "cdp_engine\targets.js;cdp_engine" --add-data "cdp_engine\verification.json;cdp_engine" --add-data "cdp_engine\verification_form.js;cdp_engine" --add-data "raid_reader.ps1;." --add-data "uia.ps1;." --add-data "ref_turn1.png;." --collect-all tesserocr --add-data "tessdata;tessdata" --add-data "profiles\layout.json;profiles" --add-data "raids.json;." raid_desk.py
if errorlevel 1 goto fail
echo Built dist\RaidDesk\RaidDesk.exe. Keep the entire RaidDesk folder.
pause
exit /b 0
:fail
echo Build failed.
pause
exit /b 1
