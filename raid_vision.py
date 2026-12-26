"""Read visible game panels only. Reference features are local, never a full screen."""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent
RESAMPLE = Image.Resampling
# Coordinates in the two normalized panels. The y origin for team fields is the
# bright frame at the top of the party portraits, not the top of the monitor.
FINDER = (260, 187, 458, 242)
REFRESH = (416, 271, 461, 316)
TITLE = (164, 10, 430, 35)
OK = (241, 540, 451, 586)
CANCEL = (7, 540, 216, 586)
TEAM_BOXES = {
    "队伍名": (184, -179, 283, -151),
    "Set B": (126, -126, 222, -90),
    "火属性": (21, -70, 77, -10),
    **{
        label: (x, 23, x + 52, 126)
        for label, x in zip(
            ["主角", "前排 2", "前排 3", "前排 4", "后排 1", "后排 2"],
            [40, 102, 165, 228, 311, 374],
        )
    },
    "主召": (42, 149, 139, 202),
    "主手": (151, 149, 247, 202),
}


class Unsafe(Exception):
    """Stop this session without sending further input."""


def norm(s):
    return "".join(
        c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum()
    )


def load_profiles(path=None):
    path = path or ROOT / "raids.json"
    profiles = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for key, p in profiles.items():
        if (
            not re.fullmatch(r"[a-z0-9_-]+", key)
            or not norm(p["title"])
            or not 1 <= p["capacity"] <= 99
            or not 0 <= p["min_hp"] <= 100
        ):
            raise ValueError("Invalid raid profile")
    return profiles


def runs(mask, gap=1):
    idx = np.flatnonzero(mask)
    return [
        (int(s[0]), int(s[-1]) + 1)
        for s in np.split(idx, np.flatnonzero(np.diff(idx) > gap) + 1)
        if s.size
    ]


class VerificationRequired(Unsafe):
    """Stop until the player has manually dealt with an access check."""

    def __init__(self):
        super().__init__(
            "需要手动验证 · 已停止所有操作。请在游戏里完成验证，再手动启动。"
        )


def check_heading(im):
    """Look for the light title strip of the English dialog. Never OCR the puzzle."""
    w, h = im.size
    if w < 160 or h < 220:
        return
    # Look only in the upper part of the window, around the horizontal centre.
    top = h // 9
    band = im.crop((round(w * 0.32), top, round(w * 0.68), round(h * 0.45))).convert(
        "L"
    )
    luminance = np.asarray(band).mean(axis=1)
    for a, b in runs(luminance > 148, gap=max(2, round(w * 0.012))):
        if not w * 0.044 <= b - a <= w * 0.086:
            continue
        if (
            a < 6
            or b + 6 > band.height
            or max(luminance[a - 6 : a].mean(), luminance[b : b + 6].mean()) > 100
        ):
            continue
        import tesserocr

        title = band.crop((0, a + 2, band.width, b - 1))
        try:
            with tesserocr.PyTessBaseAPI(
                path=str(ROOT / "tessdata"), lang="eng", psm=7
            ) as api:
                api.SetImage(ImageOps.autocontrast(title).resize((646, 100)))
                if "accessverification" in norm(api.GetUTF8Text()):
                    raise VerificationRequired()
        except (RuntimeError, OSError) as exc:
            raise Unsafe("弹窗标题检查失败，请查看游戏") from exc


@dataclass
class Panel:
    img: Image.Image
    x: int
    scale: float
    anchors: list[int]

    def point(self, x, y):
        return self.x + round(x * self.scale), round(y * self.scale)


def bands(im, kind):
    r, g, b = np.asarray(im.convert("RGB"), dtype=np.int16).transpose(2, 0, 1)
    if kind == "party":
        return (g > 160) & (b > 175) & (b - r > 24)
    return (r > 155) & (r - g > 30) & (r - b > 30)


def normalize(im, kind="list"):
    """Find the game column even inside a taller desktop window with a toolbar."""
    w, left, right = (475, 24, 434) if kind == "list" else (468, 20, 446)
    mask = bands(im, kind)
    spans = []
    for y in np.flatnonzero(mask.sum(1) >= 225):
        for a, b in runs(mask[y], gap=24):
            if b - a >= 235 and mask[y, a:b].mean() > 0.87:
                spans.append((int(y), a, b))
    if not spans:
        return None
    # One physical panel has repeated horizontal frame edges.
    clusters = {}
    for y, a, b in spans:
        ident = next(
            (k for k in clusters if abs(k[0] - a) < 6 and abs(k[1] - b) < 6), (a, b)
        )
        clusters.setdefault(ident, []).append((y, a, b))
    for group in sorted(clusters.values(), key=len, reverse=True):
        if len(group) < 2:
            continue
        ygroups = runs(np.isin(np.arange(im.height), [v[0] for v in group]))
        if kind == "party" and len(ygroups) < 2:
            continue
        extent = [(a, b) for y, a, b in group if any(y == top for top, _ in ygroups)]
        begin, end = np.median(extent, axis=0)
        scale = (end - begin) / (right - left)
        if not 0.57 <= scale <= 3.5:
            continue
        x = round(begin - left * scale)
        width = round(w * scale)
        if abs(width - im.width) <= 5 and abs(x) <= 4:
            x, width = 0, im.width
        if x < -4 or x + width > im.width + 4:
            continue
        scale = width / w
        col = im.crop((x, 0, x + width, im.height)).convert("RGB")
        col = col.resize((w, round(im.height / scale)), RESAMPLE.LANCZOS)
        m = bands(col, kind)
        if kind == "list":
            rows = [
                a
                for a, b in runs(m[:, 166:424].mean(1) > 0.88)
                if b - a <= 7 and a + 82 <= col.height
            ]
            rows = [
                a
                for a in rows
                if m[a : a + 2, 28:160].max(0).mean() > 0.67
                and np.asarray(col)[a + 12 : a + 75, 436:457, 2].mean() > 145
            ]
            if not rows or any(y - x < 93 for x, y in pairwise(rows)):
                continue
        else:
            # Antialiasing and the Main/Sub labels can interrupt one cyan edge
            # for a row or two. Count that edge only once, not as two panels.
            edges = [
                a
                for a, b in runs(m[:, 23:440].mean(1) > 0.87, gap=3)
                if 1 <= b - a <= 14
            ]
            rows = [a for a in edges if any(abs(b - a - 214) <= 4 for b in edges)]
            if len(rows) != 1:
                continue
        return Panel(col, x, scale, rows)
    return None


def crop(img, box, y=0):
    l, t, r, b = box
    if t + y < 0 or b + y > img.height:
        raise Unsafe("画面显示不全，请让整个目标区域可见")
    return img.crop((l, t + y, r, b + y))


def feature(img):
    # Low-resolution mean colour per cell. No full screenshot or host name saved.
    return np.asarray(img.convert("RGB").resize((16, 10), RESAMPLE.BOX), dtype=np.uint8)


def encode(img):
    return base64.b64encode(feature(img).tobytes()).decode("ascii")


@lru_cache(maxsize=128)
def decode(s):
    return (
        np.frombuffer(base64.b64decode(s, validate=True), np.uint8)
        .astype(float)
        .reshape((10, 16, 3))
    )


def distance(img, key):
    a = feature(img).astype(float)
    b = decode(key)
    return float(np.abs(a - b).mean())


def score(img, key, box, y=0, tolerance=2):
    ds = [
        distance(crop(img, box, y + j), key)
        for j in range(-tolerance, tolerance + 1)
        if box[1] + y + j >= 0 and box[3] + y + j <= img.height
    ]
    return min(ds, default=999.0)


TEAM_FILE = ROOT / "profiles" / "fire.local.json"


def references():
    ref = json.loads((ROOT / "profiles" / "layout.json").read_text(encoding="utf-8"))
    if TEAM_FILE.is_file():
        ref["fire"] = json.loads(TEAM_FILE.read_text(encoding="utf-8"))
    return ref


def reference_from_samples(finder, party):
    f = normalize(finder)
    p = normalize(party, "party")
    if not f or not p:
        raise Unsafe("参考截图中没有找到完整界面")
    base = f.anchors[0] - 429
    anchor = p.anchors[0]
    return {
        "finder": encode(crop(f.img, FINDER, base)),
        "refresh": encode(crop(f.img, REFRESH, base)),
        "title": encode(crop(f.img, TITLE, f.anchors[0])),
        "ok": encode(crop(p.img, OK, anchor)),
        "cancel": encode(crop(p.img, CANCEL, anchor)),
    }


class PartyNotReady(Unsafe):
    """The party panel or one of its two controls has not rendered yet."""


def _button_shift(img, ref, y, radius):
    """Find both controls on one line. Never shift the team comparison boxes."""
    best = (float("inf"), 0)
    for dy in range(-radius, radius + 1):
        if y + dy + OK[1] < 0 or y + dy + OK[3] > img.height:
            continue
        ok = distance(crop(img, OK, y + dy), ref["ok"])
        cancel = distance(crop(img, CANCEL, y + dy), ref["cancel"])
        best = min(best, (max(ok / 15, cancel / 16), dy))
    if best[0] > 1:
        if y + OK[3] > img.height:
            raise PartyNotReady("编成框可见，按钮行可能超出窗口，请增大窗口高度")
        raise PartyNotReady("编成框可见，Cancel 和 OK 未在同一行通过图像核对")
    return best[1]


def party_from_buttons(im, cancel, ok):
    """Check both image templates around a visible pair of DOM button centres."""
    cx, cy = cancel
    ox, oy = ok
    left = (CANCEL[0] + CANCEL[2]) / 2
    right = (OK[0] + OK[2]) / 2
    scale = (ox - cx) / (right - left)
    if not 0.5 <= scale <= 3.5 or abs(oy - cy) > 4 * scale:
        raise PartyNotReady("网页 Cancel 和 OK 的排列不符")
    x = cx - left * scale
    mid = (cy + oy) / 2
    if (
        x + CANCEL[0] * scale < 0
        or x + OK[2] * scale > im.width
        or mid - 23 * scale < 0
        or mid + 23 * scale > im.height
    ):
        raise PartyNotReady("网页按钮不完整，请增大窗口")
    strip = im.crop(
        (
            round(x),
            round(mid - 28 * scale),
            round(x + 468 * scale),
            round(mid + 28 * scale),
        )
    ).resize((468, 56), RESAMPLE.LANCZOS)
    try:
        _button_shift(strip, references(), 5 - OK[1], 5)
    except PartyNotReady as exc:
        raise PartyNotReady("网页按钮可见，Cancel 和 OK 图像核对未通过") from exc
    return (round(ox), round(oy)), []


def party_check(im, check_fire=True):
    p = normalize(im, "party")
    if not p:
        raise PartyNotReady("没有找到编成框，不能确认参战")
    y = p.anchors[0]
    ref = references()
    shift = _button_shift(p.img, ref, y, 18)
    failures = []
    if check_fire:
        if set(ref.get("fire", {})) != set(TEAM_BOXES):
            raise Unsafe("未登记队伍截图。请先运行 register_team.py 或关闭队伍核对")
        for name, box in TEAM_BOXES.items():
            limit = (
                10 if name == "队伍名" else 19 if name in ("Set B", "火属性") else 23
            )
            if score(p.img, ref["fire"][name], box, y) > limit:
                failures.append(name)
    return p.point(345, y + 565 + (shift if abs(shift) > 2 else 0)), failures


def hp_percent(im, y):
    # Find contiguous filled pixels from the left. Bright text or icons to the
    # right of a gap must not count towards HP. Missing bars are never eligible.
    a = np.asarray(im.crop((195, y + 42, 320, y + 49)), dtype=np.int16)
    if a.shape != (7, 125, 3):
        return None
    r, g, b = a.transpose(2, 0, 1)
    filled = ((r > 149) & (r - g > 42) & (r - b > 43)).sum(0) >= 2
    if not filled.any() or not filled[:2].any():
        return None
    stops = np.flatnonzero((~filled[:-1]) & (~filled[1:]))
    end = int(stops[0]) if len(stops) else int(np.flatnonzero(filled)[-1] + 1)
    if end == 0 or filled[end + 2 :].sum() > 4:
        return None
    return round(100 * end / len(filled), 1)


def read_column(panel, box, digits=False):
    """Recognize each row in its own stripe and assign by TSV position, not order."""
    l, t, r, b = box
    height = (b - t + 8) * 4
    sheet = Image.new("L", ((r - l + 8) * 4, len(panel.anchors) * height), 255)
    for i, y in enumerate(panel.anchors):
        g = np.asarray(crop(panel.img, box, y).getchannel("G"), dtype=np.int16)
        mat = 255 - np.clip((g - 95) * 2, 0, 255)
        patch = Image.fromarray(mat.astype(np.uint8)).resize(
            ((r - l) * 4, (b - t) * 4), RESAMPLE.BICUBIC
        )
        sheet.paste(patch, (16, i * height + 16))
    import tesserocr

    try:
        with tesserocr.PyTessBaseAPI(
            path=str(ROOT / "tessdata"),
            lang="eng",
            psm=6 if len(panel.anchors) > 1 else 7,
        ) as api:
            if digits:
                api.SetVariable("tessedit_char_whitelist", "0123456789/")
            api.SetImage(sheet)
            raw = api.GetTSVText(0)
    except (RuntimeError, OSError) as e:
        raise Unsafe("本地 OCR 不可用，请检查英文识别包") from e
    rows = [[] for _ in panel.anchors]
    for token in csv.DictReader(
        io.StringIO(raw),
        fieldnames=[
            "level",
            "page",
            "block",
            "para",
            "line",
            "word",
            "left",
            "top",
            "width",
            "height",
            "conf",
            "text",
        ],
        delimiter="\t",
        quoting=csv.QUOTE_NONE,
    ):
        if token["level"] != "5" or not token.get("text"):
            continue
        i = (int(token["top"]) + int(token["height"]) // 2) // height
        if 0 <= i < len(rows):
            rows[i].append((token["text"], float(token["conf"])))
    return [
        (" ".join(x[0] for x in row), min((x[1] for x in row), default=-1))
        for row in rows
    ]


@dataclass(frozen=True)
class Card:
    index: int
    title: str
    count: int | None
    capacity: int | None
    hp: float | None
    point: tuple[int, int]
    reason: str
    row: int

    def summary(self):
        n = "?" if self.count is None else f"{self.count}/{self.capacity}"
        h = "?" if self.hp is None else f"约 {self.hp:g}%"
        return f"第 {self.index} 行    {n}    HP {h}    {self.reason or '符合'}"


def uia_rows(text, profile):
    normalized = unicodedata.normalize("NFKC", text)
    pattern = re.compile(re.escape(profile["title"]), re.IGNORECASE)
    sections = pattern.split(normalized)[1:]
    result = []
    for section in sections:
        counts = re.findall(
            r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)",
            section.split("Quest Host")[0].split("からの救援依頼")[0][:140],
        )
        # Ignore the "EP 1/2" label, never infer capacity from it.
        relevant = [
            (int(a), int(b)) for a, b in counts if int(b) == profile["capacity"]
        ]
        if len(relevant) != 1:
            return []
        result.append(relevant[0])
    return result


def tier_hp(count):
    from gbf_auto import CFG

    from cdp_engine.policy import minimum_hp

    return minimum_hp(count, CFG["hp_thresholds"])


def scan(im, profile, text="", *, force_ocr=False):
    p = normalize(im)
    if p is None:
        raise Unsafe("没有识别到完整的救援卡片")
    ref = references()
    header = p.anchors[0] - 429
    if (
        score(p.img, ref["finder"], FINDER, header, tolerance=5) > 16
        or score(p.img, ref["refresh"], REFRESH, header, tolerance=5) > 29
    ):
        raise Unsafe("请显示英文 Finder 顶部、刷新按钮和完整卡片")
    visual = [score(p.img, ref["title"], TITLE, y) for y in p.anchors]
    pairs = uia_rows(text, profile)
    if (
        not force_ocr
        and profile.get("reference") == "pbhl"
        and len(pairs) == len(p.anchors)
        and all(v < 13 for v in visual)
    ):
        names = [(profile["title"], 100)] * len(pairs)
        counts = [(f"{n}/{c}", 100) for n, c in pairs]
        mode = "UI Automation"
    else:
        names = read_column(p, (162, 9, 434, 35))
        counts = read_column(p, (182, 59, 228, 82), True)
        mode = "Tesseract"
    cards = []
    for i, (y, (title, q), (label, conf)) in enumerate(zip(p.anchors, names, counts)):
        match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", label.replace(" ", ""))
        n, c = map(int, match.groups()) if match else (None, None)
        hp = hp_percent(p.img, y)
        reason = ""
        if norm(title) != norm(profile["title"]) or q < 40:
            reason = "标题不匹配或不清晰"
        elif profile.get("reference") == "pbhl" and visual[i] >= 13:
            reason = "大巴标题外观不匹配"
        elif n is None or conf < 45 or c != profile["capacity"]:
            reason = "人数或上限不明"
        elif n >= c or n < 1:
            reason = "已满或人数异常"
        elif (
            hp is None
            or hp <= 0
            or hp < (tier_hp(n) if profile.get("tiered") else profile["min_hp"])
        ):
            reason = "血量低于要求或不可读"
        elif y + 101 > p.img.height:
            reason = "卡片显示不全"
        cards.append(Card(i + 1, title, n, c, hp, p.point(274, y + 24), reason, y))
    return cards, mode, p


def choose(cards, *, tiered=False):
    if tiered:
        eligible = [c for c in cards if not c.reason]
        return next(
            (c for c in eligible if c.count == 1 and c.hp >= 90),
            eligible[0] if eligible else None,
        )
    return max(
        (c for c in cards if not c.reason),
        key=lambda c: (c.hp, -c.count, -c.index),
        default=None,
    )
