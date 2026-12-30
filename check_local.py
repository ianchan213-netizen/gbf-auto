"""Offline runtime diagnostic for Windows. Does not read the browser."""

import ctypes
import sqlite3
import subprocess
import sys
import tkinter as tk
from tkinter import font as tkfont

import numpy
import PIL
import tesserocr

from run_history import RunHistory
from raid_vision import ROOT, load_profiles, references
from windows_local import uia_args
from desk_theme import FONT_FAMILY, load_ui_fonts


def check_ocr():
    with tesserocr.PyTessBaseAPI(path=str(ROOT / "tessdata"), lang="eng") as api:
        if "eng" not in api.GetLoadedLanguages():
            raise RuntimeError("English OCR data failed to load")


def check_assets():
    from desk_mascot import MASCOTS

    assert load_profiles()["pbhl"]["capacity"] == 30
    ref = references()
    assert "ok" in ref and ("fire" not in ref or len(ref["fire"]) == 11)
    for asset in ("ref_turn1.png", "uia.ps1", "raid_reader.ps1", "raids.json",
                  "assets/raid-mascot-dark.png", "assets/raid-mascot-star-card.png",
                  "assets/raid-mascot-starfield.png",
                  "cdp_engine/ref_turn1.png",
                  "cdp_engine/page.js", "cdp_engine/targets.js", "cdp_engine/drops.js",
                  "cdp_engine/verification.json", "cdp_engine/verification_form.js",
                  *(f"assets/raid-mascot-{name}.png"
                    for idle, stop, _ in MASCOTS.values() for name in (idle, stop))):
        if not (ROOT / asset).is_file():
            raise FileNotFoundError(asset)


def report_checks(emit):
    for label, check in (("英文 OCR", check_ocr), ("程式資源", check_assets)):
        try:
            check()
            emit(label + " · 通過")
        except (AssertionError, OSError, ValueError, RuntimeError) as exc:
            emit(label + f" · 檢查失敗（{type(exc).__name__}）")
    try:
        exists = RunHistory().check()
        emit("歷史資料庫 · 通過" if exists else "歷史資料庫 · 尚無執行紀錄")
    except (sqlite3.Error, OSError):
        emit("歷史資料庫 · 無法讀取，請檢查本機記錄檔")


def main(emit=print):
    import raid_desk

    emit(f"Python {sys.version}")
    emit(f"NumPy {numpy.__version__}, Pillow {PIL.__version__}")
    emit(f"OCR {tesserocr.tesseract_version().splitlines()[0]}")
    check_ocr()
    check_assets()
    assert raid_desk.SieteOptions().idle_refresh == 5
    emit("Finder, Siete, CDP resources and English OCR data OK")
    if sys.platform == "win32":
        ps = uia_args(1)[0]
        cmd = (
            "foreach ($path in @('raid_reader.ps1', 'uia.ps1')) { $e=$null; $t=$null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile("
            "(Resolve-Path -LiteralPath $path).Path,[ref]$t,[ref]$e);"
            "if ($e.Count) {exit 1} }; Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop;"
            "Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop"
        )
        # Windows system processes must load their own DLLs, even in a frozen app.
        frozen_dll_path = getattr(sys, "_MEIPASS", None)
        if frozen_dll_path:
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            result = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-Command", cmd], cwd=ROOT,
                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30
            )
        finally:
            if frozen_dll_path:
                ctypes.windll.kernel32.SetDllDirectoryW(str(frozen_dll_path))
        if result.returncode:
            detail = result.stderr.decode("oem", errors="replace").strip()
            raise RuntimeError(f"PowerShell check failed ({result.returncode}): {detail}")
        if not load_ui_fonts():
            raise RuntimeError("The embedded MiSans TC fonts could not be loaded")
        app = tk.Tk()
        app.withdraw()
        desk = raid_desk.Desk(app)
        for weight in ("normal", "bold"):
            face = tkfont.Font(root=app, family=FONT_FAMILY, size=11, weight=weight)
            if face.actual("family") != FONT_FAMILY or face.actual("weight") != weight:
                raise RuntimeError("Tk could not select the embedded MiSans TC font")
        for backend, cls in (
            ("desktop", raid_desk.Foreground),
            ("cdp", raid_desk.finder_panel.Current),
        ):
            desk.backend.set(backend)
            desk.switch_mode()
            app.update_idletasks()
            assert isinstance(desk.options(), cls)
            desk.lock(True)
            desk.lock(False)
            assert bool(desk.cdp_form.winfo_manager()) == (backend == "cdp")
        desk.close()
        emit("Tk GUI initialization, embedded MiSans TC and PowerShell syntax OK")
    else:
        emit("Skipped Windows GUI and PowerShell on this platform")


if __name__ == "__main__":
    main()
