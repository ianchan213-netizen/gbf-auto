"""Stateless rules shared by desktop and CLI. No browser or configuration I/O."""

import re
import unicodedata
from urllib.parse import urlsplit

DEFAULT_TIERS = ((2, 50), (4, 70), (99, 90))
PERCIVAL = ("ケーニヒ・ベシュテレン", "koenig dekret")
QUEST_RESULT_ROUTE = re.compile(r"result/(?:empty/)?([0-9]+)/?")
_NO_LOOT = "there isn't any loot you can collect from this battle."
RESULT_MARKERS = (
    "QUEST RESULT",
    "獲得アイテム",
    "バトルに勝利",
    "未確認バトルへ",
)
_EN_LIMIT = re.compile(
    r"youcanonlyprovidebackupinupto(?:three|3)raidbattlesatonce(?:[.!。]|ok|$)",
    re.IGNORECASE,
)


def minimum_hp(count, tiers, *, scale_to=None):
    """Raid Desk uses absolute counts. Console presets can scale from six players."""
    for maximum, hp in tiers:
        within = (
            count <= maximum if scale_to is None else count * 6 <= maximum * scale_to
        )
        if within:
            return hp
    return tiers[-1][1]


def eligible(count, hp, capacity, tiers, *, proportional):
    if (
        type(capacity) is not int
        or type(count) is not int
        or not 0 < count < capacity
        or type(hp) not in (int, float)
        or not 0 < hp <= 100
        or not tiers
    ):
        return False
    return hp >= minimum_hp(count, tiers, scale_to=capacity if proportional else None)


def is_priority_candidate(card):
    hp = card.get("hp")
    return (
        type(card.get("count")) is int
        and card["count"] == 1
        and type(hp) in (int, float)
        and 90 <= hp <= 100
    )


def is_limit(text):
    compact = "".join(unicodedata.normalize("NFKC", text or "").split())
    return "救援できるマルチバトルは最大3つまで" in compact or bool(
        _EN_LIMIT.search(compact)
    )


def is_empty_quest_result(text, url):
    """The heading and Quests button can be images. Only match on a quest result route."""
    route = urlsplit(url or "").fragment
    if not QUEST_RESULT_ROUTE.fullmatch(route):
        return False
    return route.startswith("result/empty/") or _NO_LOOT in _fold(text).replace("’", "'")


def is_result(text, url):
    fragment = urlsplit(url or "").fragment
    text = text or ""
    if fragment.startswith(("quest/supporter/", "quest/supporter_raid/")):
        # Supporter summon descriptions can mention gained EXP or loot.
        return False
    # The Japanese Salute prompt explains rewards *if* the remaining players
    # win. Its conditional sentence includes the usual victory marker.
    if "バトルに勝利" in text:
        text = re.sub(r"バトルに勝利\s*することで", "", text)
    return (
        fragment.split("/", 1)[0] == "result_multi"
        or (fragment.startswith("result/") and is_empty_quest_result(text, url))
        or any(marker in text for marker in RESULT_MARKERS)
        or any(line.strip() == "獲得経験値" for line in text.splitlines())
    )


def _fold(text):
    return " ".join(
        unicodedata.normalize("NFKC", text or "").casefold().replace("ö", "oe").split()
    )


def find_anim_marker(text, markers):
    current = _fold(text)
    return next((m for m in markers if m and m.strip() and _fold(m) in current), None)


def anim_skip_reason(text, skips, waited, force_due, *, markers, maximum):
    if skips >= maximum:
        return None
    marker = find_anim_marker(text, markers)
    if marker:
        return f"畫面出現「{marker}」"
    if force_due:
        return f"等 {waited:.0f}s 還沒轉回合"
    return None


def room_keys(cards):
    """Ignore countdown ticks, transient HP and participant changes during a refresh."""
    return tuple((r.get("name"), r.get("key")) for r in cards)
