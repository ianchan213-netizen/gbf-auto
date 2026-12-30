"""Read Gold Brick rewards from a verified raid result and store them once."""

import re
from pathlib import Path

from .browser import ORIGIN

RAID_RESULT = re.compile(re.escape(ORIGIN) + r"/#result_multi/([0-9]+)/?")
GOLD_BRICKS_JS = Path(__file__).with_suffix(".js").read_text(encoding="utf-8").strip()


def record(runtime, url, observation, seen):
    match = RAID_RESULT.fullmatch(url)
    if not match or not observation:
        return
    raid_id = match.group(1)
    quantity = observation.get("quantity")
    if type(quantity) is int and quantity > seen.get(raid_id, 0):
        if runtime.record_gold_bricks(raid_id, quantity):
            seen[raid_id] = quantity
