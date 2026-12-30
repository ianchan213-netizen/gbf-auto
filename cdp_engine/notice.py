"""Recognition of specific raid refusals. Never infer an action from OK alone."""

import json
import re
from functools import lru_cache

import numpy as np
from PIL import Image, ImageOps

from raid_vision import ROOT, Unsafe, distance, encode, runs

from .water import region

FILE = ROOT / "profiles" / "limits.local.json"
BOXES = {
    "en": ((-74, -171, 74, -135), (-184, -98, 184, -42)),
    "jp": ((-85, -148, 85, -111), (-184, -78, 184, -42)),
}
BUTTON = (-86, -16, 86, 16)
FULL = re.compile(
    r"This\s+raid\s+battle\s+is\s+full\.\s*You\s+can['’]t\s+participate\.",
    re.IGNORECASE,
)
FULL_DIALOG = re.compile(
    r"(?:Battle\s*)?" + FULL.pattern + r"(?:\s*OK)?", re.IGNORECASE
)
OTHER_REFUSAL = re.compile(
    r"(?:(?:Battle|Raids?|バトル|マルチバトル)\s*)?"
    r"(?:(?:This\s+)?(?:raid\s+)?battle\s+has\s+(?:already\s+)?ended[.!]"
    r"(?:\s*You\s+can['’]t\s+participate\.)?"
    r"|(?:この)?(?:マルチバトルの)?参戦人数が上限に達し(?:ました|てい(?:ます|る))"
    r"(?:[。、]?(?:ため|ので)[、\s]*参戦できません)?[。！]?"
    r"|(?:すでに|既に)?終了しているマルチバトル(?:です|には参戦できません)[。！]?)"
    r"(?:\s*OK)?", re.IGNORECASE
)


def full_image(image, point):
    """Require both lines above a hit-tested modal OK for sprite-only notices."""
    import tesserocr

    for x, y, k in anchors(image):
        if abs(x - point[0]) > 12 * k or abs(y - point[1]) > 10 * k:
            continue
        title = region(image, (x, y, k), (-58, -145, 58, -114))
        line = region(image, (x, y, k), (-182, -75, 182, -44))
        if not title or not line:
            continue
        try:
            with tesserocr.PyTessBaseAPI(
                path=str(ROOT / "tessdata"), lang="eng", psm=7
            ) as api:

                def read(part):
                    band = ImageOps.autocontrast(part.convert("L"))
                    api.SetImage(
                        band.resize((round(band.width * 82 / band.height), 82))
                    )
                    return api.GetUTF8Text().strip()

                if read(title).casefold() == "battle" and FULL.fullmatch(
                    read(ImageOps.invert(line.convert("L")))
                ):
                    return True
        except (RuntimeError, OSError) as exc:
            raise Unsafe("无法读取满员弹窗，未点击") from exc
    return False


@lru_cache(maxsize=1)
def references():
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.is_file() else {}


def anchors(im):
    r, g, b = np.asarray(im.convert("RGB"), dtype=np.int16).transpose(2, 0, 1)
    cyan = (g > 145) & (b > 170) & (b - r > 24)
    for y, end in runs(cyan.sum(axis=1) > 60, gap=4):
        if not 5 <= end - y <= 44:
            continue
        for left, right in runs(cyan[y:end].any(axis=0), gap=9):
            k = (right - left) / 178
            if 0.6 <= k <= 3 and 9 * k <= end - y <= 19 * k:
                yield ((left + right) / 2, y + 18 * k, k)


def match(image):
    ref = references()
    if not ref:
        return None
    for anchor in anchors(image):
        for lang, boxes in BOXES.items():
            parts = [region(image, anchor, box) for box in (BUTTON, *boxes)]
            if all(parts) and all(
                distance(part, key) < limit
                for part, key, limit in zip(parts, ref[lang], (21, 20, 14), strict=True)
            ):
                return lang, anchor[:2]
    return None


def register(en, jp):
    data = {}
    for lang, filename in (("en", en), ("jp", jp)):
        with Image.open(filename) as src:
            im = src.convert("RGB")
        eligible = [
            a
            for a in anchors(im)
            if abs(a[0] - im.width * 0.5) < im.width * 0.06
            and 0.45 * im.height < a[1] < 0.7 * im.height
        ]
        if not eligible:
            raise ValueError("未找到居中的三场上限弹窗")
        data[lang] = [
            encode(region(im, eligible[0], box)) for box in (BUTTON, *BOXES[lang])
        ]
    FILE.write_text(json.dumps(data) + "\n", encoding="utf-8")
    references.cache_clear()
