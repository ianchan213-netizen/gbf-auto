"""Load the shared target checks from the same file in source and PyInstaller builds."""

from pathlib import Path

INTERACTABLE_JS = Path(__file__).with_suffix(".js").read_text(encoding="utf-8").strip()


def with_targets(template):
    token = "/*__TARGET_CHECKS__*/"
    if template.count(token) != 1:
        raise ValueError("CDP page template must have exactly one target-check slot")
    return template.replace(token, INTERACTABLE_JS)
