"""Read Gold Brick rewards from a verified raid result and store them once."""

import re
from contextlib import closing
from http.client import HTTPException
from pathlib import Path

from raid_vision import Unsafe
from . import browser

RAID_RESULT = re.compile(
    re.escape(browser.ORIGIN) + r"/#result_multi/(?:([0-9]+)|detail/([0-9]+)(?:/[0-9]+)*)/?"
)
GOLD_BRICKS_JS = Path(__file__).with_suffix(".js").read_text(encoding="utf-8").strip()


def record(runtime, url, observation, seen):
    match = RAID_RESULT.fullmatch(url)
    if not match or not observation:
        return
    raid_id = match.group(1) or match.group(2)
    quantity = observation.get("quantity")
    if type(quantity) is int and quantity > seen.get(raid_id, 0):
        if runtime.record_gold_bricks(raid_id, quantity):
            seen[raid_id] = quantity


def observe_open_result(runtime, seen):
    """Record a manually opened raid result without sending browser input."""
    from threading import Event
    from .page import PROBE

    try:
        port = browser.endpoint(browser.profile_dir())
        if not port or not any(
            item.get("type") == "page" and RAID_RESULT.fullmatch(item.get("url", ""))
            for item in browser._json(port, "/json/list")
        ):
            return
        stop = Event()
        with closing(browser.connect(stop)) as tab:
            snapshot = tab.evaluate(f'({PROBE})("state")', cancel_event=stop)
            if snapshot and not snapshot.get("verification"):
                record(runtime, snapshot.get("url", ""), snapshot.get("goldBricks"), seen)
    except (Unsafe, OSError, RuntimeError, ValueError, HTTPException):
        return
