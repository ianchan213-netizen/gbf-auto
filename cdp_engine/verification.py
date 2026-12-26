"""Offline indicators for stopping and alerting. Never read or answer a prompt."""

import json
import re
import threading
import unicodedata
from pathlib import Path

RULES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
FORM_JS = (
    Path(__file__).with_name("verification_form.js").read_text(encoding="utf-8").strip()
)
CHALLENGE_URL_RE = re.compile(RULES["url"], re.IGNORECASE)
CHALLENGE_MARK_SELS = tuple(RULES["selectors"])
DEFAULT_MARKERS = tuple(RULES["markers"])


def prompt_present(text, markers=DEFAULT_MARKERS):
    plain = " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())
    return any(m and m.casefold() in plain for m in markers)


def challenge_signals(state):
    """Report only the source of the signal. URLs may contain personal identifiers."""
    state = state or {}
    signals = []
    if CHALLENGE_URL_RE.search(state.get("url") or ""):
        signals.append("url")
    if any(CHALLENGE_URL_RE.search(src or "") for src in state.get("frames") or ()):
        signals.append("iframe")
    if state.get("marks"):
        signals.append("dom")
    if state.get("verification_form"):
        signals.append("form")
    return signals


def verification_tones():
    """Sound a bounded alarm independently of the Tk event loop."""
    try:
        import winsound

        for _ in range(6):
            winsound.Beep(1350, 450)
            winsound.Beep(720, 450)
    except (ImportError, OSError, RuntimeError):
        # The visible stop banner and Tk bell remain available without a sound device.
        return


def alert_async():
    try:
        threading.Thread(target=verification_tones, daemon=True).start()
    except RuntimeError:
        return
