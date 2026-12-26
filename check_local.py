"""Offline runtime diagnostic for Windows. Does not read the browser."""

import subprocess
import sys
import tkinter as tk

import numpy
import PIL
import tesserocr

import raid_desk
from raid_vision import ROOT, load_profiles, references
from windows_local import uia_args


def main():
    print("Python", sys.version)
    print("NumPy", numpy.__version__, "Pillow", PIL.__version__)
    print("OCR", tesserocr.tesseract_version().splitlines()[0])
    with tesserocr.PyTessBaseAPI(path=str(ROOT / "tessdata"), lang="eng") as api:
        assert "eng" in api.GetLoadedLanguages()
    assert load_profiles()["pbhl"]["capacity"] == 30
    ref = references()
    assert "ok" in ref and ("fire" not in ref or len(ref["fire"]) == 11)
    assert (ROOT / "ref_turn1.png").is_file() and (ROOT / "uia.ps1").is_file()
    assert raid_desk.SieteOptions().idle_refresh == 5
    for asset in ("page.js", "targets.js", "verification.json", "verification_form.js"):
        assert (ROOT / "cdp_engine" / asset).is_file()
    print("Finder, Siete, CDP resources and English OCR data OK")
    if sys.platform == "win32":
        ps = uia_args(1)[0]
        cmd = (
            "foreach ($path in @('raid_reader.ps1', 'uia.ps1')) { $e=$null; $t=$null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile("
            "(Resolve-Path -LiteralPath $path).Path,[ref]$t,[ref]$e);"
            "if ($e.Count) {exit 1} }; Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop;"
            "Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop;"
            "Write-Output ('PowerShell policy: '+ (Get-ExecutionPolicy))"
        )
        subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", cmd], cwd=ROOT, check=True
        )
        app = tk.Tk()
        app.withdraw()
        desk = raid_desk.Desk(app)
        assert desk.auto_resume.get()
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
        print("Tk GUI initialization and PowerShell syntax OK")
    else:
        print("Skipped Windows GUI and PowerShell on this platform")


if __name__ == "__main__":
    main()
