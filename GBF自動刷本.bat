@echo off
chcp 65001 >nul
title GBF 自動刷本
cd /d "%~dp0"

for %%F in ("gbf_auto.py" "uia.ps1" "ref_turn1.png" "cdp_engine\policy.py") do (
  if not exist "%%~F" (
    echo Missing file: %%~F
    pause
    exit /b 1
  )
)

rem 逐個候選 interpreter 嘗試，選擇第一個真正有 numpy + PIL 的
rem （本機實測：py -3 會選到 Python 3.15，那個沒有裝 numpy；python 是 3.12 有裝）
set "PYCMD="
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import numpy, PIL" >nul 2>nul
  if not errorlevel 1 set "PYCMD=.venv\Scripts\python.exe"
)
if not defined PYCMD (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3 -c "import numpy, PIL" >nul 2>nul
    if not errorlevel 1 set "PYCMD=py -3"
  )
)
if not defined PYCMD (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import numpy, PIL" >nul 2>nul
    if not errorlevel 1 set "PYCMD=python"
  )
)
if not defined PYCMD (
  echo Python 3 + numpy + Pillow was not found.
  echo Install them with:  python -m pip install Pillow numpy
  pause
  exit /b 1
)

%PYCMD% "gbf_auto.py"
echo.
pause
