$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = Join-Path (Get-Location) '.raid-venv\Scripts\python.exe'
if (!(Test-Path $python)) { throw 'Run GBF.bat first to set up Raid Desk.' }
& $python prepare_ocr.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $python -m pip install 'pyinstaller>=6.8,<7'
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$arguments = @('-m','PyInstaller','--clean','--noconfirm','--onedir','--windowed','--name','RaidDesk',
 '--add-data','cdp_engine\ref_turn1.png;cdp_engine','--add-data','cdp_engine\page.js;cdp_engine','--add-data','cdp_engine\targets.js;cdp_engine',
 '--add-data','cdp_engine\verification.json;cdp_engine','--add-data','cdp_engine\verification_form.js;cdp_engine',
 '--add-data','cdp_engine\drops.js;cdp_engine',
 '--add-data','raid_reader.ps1;.','--add-data','uia.ps1;.','--add-data','ref_turn1.png;.',
 '--add-data','assets;assets','--collect-all','tesserocr','--collect-data','opencc','--add-data','tessdata;tessdata','--add-data','profiles\layout.json;profiles',
 '--add-data','raids.json;.','raid_desk.py')
& $python @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Copy-Item packaging\Check.bat dist\RaidDesk\Check.bat
Write-Host 'Built dist\RaidDesk\RaidDesk.exe. Keep the entire folder.'
