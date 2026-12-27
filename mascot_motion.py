"""Local mesh motion for the Raid Desk mascot sprite."""
from math import pi, sin

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps


def ease(value):
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def radial(x, y, cx, cy, rx, ry):
    return ease(1 - ((x - cx) / rx) ** 2 - ((y - cy) / ry) ** 2)


def blink_amount(elapsed):
    # Two differently spaced blinks in each cycle, with a faster closing motion.
    cycle = elapsed % 9.7
    for start in (2.3, 6.4):
        time = cycle - start
        if 0 <= time < .105:
            return ease(time / .105)
        if .105 <= time < .155:
            return 1.0
        if .155 <= time < .345:
            return ease(1 - (time - .155) / .19)
    return 0.0


# Pixel coordinates on the 455 x 630 sprite reference. Each matte follows the
# eyelash and visible eye opening, excluding the surrounding locks and cheek.
EYES = (
    (((180, 302), (190, 296), (207, 289), (224, 284), (236, 284),
      (242, 289), (244, 298), (244, 309), (240, 317), (232, 322),
      (222, 322), (212, 319), (206, 315), (200, 310), (193, 311), (185, 307)),
     (180, 302), (239, 288), (188, 305), (239, 298), (252, 233, 228)),
    (((273, 281), (277, 275), (289, 271), (305, 267), (322, 265),
      (338, 264), (336, 269), (332, 273), (331, 284), (329, 289),
      (325, 289), (322, 297), (315, 303), (305, 306), (296, 306),
      (288, 301), (283, 294), (280, 286), (274, 285)),
     (274, 281), (335, 269), (278, 285), (330, 279), (252, 231, 226)),
)


class MascotRig:
    """Inverse mesh with separate influences for eyes, wings, and the grip."""

    def __init__(self, art):
        self.width, self.height = art.size
        self.padding = max(3, round(self.width * .035))
        self.art = ImageOps.expand(art, border=self.padding, fill=(0, 0, 0, 0))
        self.motion_mesh = self.make_mesh()
        self.blinks = {}

    def eyelid_overlay(self, stage):
        if stage in self.blinks:
            return self.blinks[stage]

        amount = stage / 8
        layer = Image.new("RGBA", self.art.size)

        def reference(point):
            x, y = point
            return (self.padding + x * self.width / 455,
                    self.padding + y * self.height / 630)

        for contour, opened_left, opened_right, closed_left, closed_right, skin in EYES:
            left = tuple(a + (b - a) * amount for a, b in zip(opened_left, closed_left))
            right = tuple(a + (b - a) * amount for a, b in zip(opened_right, closed_right))
            lash = [
                reference((left[0] + (right[0] - left[0]) * t,
                           left[1] + (right[1] - left[1]) * t + sin(pi * t) * 5.2 * amount))
                for t in (i / 24 for i in range(25))
            ]
            mask = Image.new("L", self.art.size)
            ImageDraw.Draw(mask).polygon([reference(point) for point in contour], fill=255)
            skin_layer = Image.new("RGBA", self.art.size)
            draw = ImageDraw.Draw(skin_layer)
            if stage >= 7:
                draw.polygon([reference(point) for point in contour], fill=(*skin, 255))
            else:
                # A descending lid covers the iris from the top; the visible
                # remainder comes directly from the undeformed source image.
                draw.polygon([(lash[0][0] - 10, 0), (lash[-1][0] + 10, 0),
                              (lash[-1][0] + 10, lash[-1][1]), *reversed(lash),
                              (lash[0][0] - 10, lash[0][1])], fill=(*skin, 255))
            doubled = (2 * skin_layer.width, 2 * skin_layer.height)
            line_mask = Image.new("L", doubled)
            ImageDraw.Draw(line_mask).line([(2 * x, 2 * y) for x, y in lash],
                                          fill=255, width=max(2, round(self.width * .0136)),
                                          joint="curve")
            line = Image.new("RGBA", self.art.size, "#261326")
            line.putalpha(line_mask.resize(self.art.size, Image.Resampling.LANCZOS))
            skin_layer.alpha_composite(line)
            mask = mask.filter(ImageFilter.GaussianBlur(self.width / 730))
            skin_layer.putalpha(ImageChops.multiply(skin_layer.getchannel("A"), mask))
            layer.alpha_composite(skin_layer)
        self.blinks[stage] = layer
        return layer

    def make_mesh(self):
        columns = {round(i * self.width / 18) for i in range(19)}
        rows = {round(i * self.height / 25) for i in range(26)}
        padding = self.padding
        columns = [-padding, *sorted(columns), self.width + padding]
        rows = [-padding, *sorted(rows), self.height + padding]
        stride = len(columns)
        nodes = [self.node(x, y) for y in rows for x in columns]
        cells = [
            ((x0 + padding, y0 + padding, x1 + padding, y1 + padding), row * stride + col)
            for row, (y0, y1) in enumerate(zip(rows, rows[1:]))
            for col, (x0, x1) in enumerate(zip(columns, columns[1:]))
        ]
        return nodes, cells, stride

    def node(self, sx, sy):
        x, y = sx / self.width, sy / self.height
        left = radial(x, y, .075, .683, .225, .18) * ease((.27 - x) / .15)
        right = radial(x, y, .935, .705, .205, .19) * ease((x - .76) / .14)
        shaft_x = .089 + .35 * y
        guard = .115 * max(0.0, 1 - abs(y - .23) / .14)
        shaft = ease(1 - abs(x - shaft_x) / (.065 + guard))
        grip = radial(x, y, .245, .510, .084, .087)
        arm = max(grip, shaft)
        return sx, sy, left, right, arm

    def render(self, elapsed, blink=None, *, art=None):
        blink = blink_amount(elapsed) if blink is None else blink
        base = self.render_mesh(elapsed, art=art)
        stage = round(blink * 8)
        if stage:
            base.alpha_composite(self.eyelid_overlay(stage))
        return base

    def render_mesh(self, elapsed, *, art=None):
        left_wave = sin(2 * pi * elapsed / 3.8 + .15)
        right_wave = sin(2 * pi * elapsed / 4.3 + .92)
        grip_wave = sin(2 * pi * elapsed / 5.8 + .36)
        nodes, cells, stride = self.motion_mesh
        points = []
        for sx, sy, left, right, arm in nodes:
            y = sy / self.height
            wing = left * left_wave + right * right_wave
            hand_dx = arm * grip_wave * (.005 + (.49 - y) * .029)
            dx = self.width * (hand_dx + (left * left_wave - right * right_wave) * .013)
            dy = self.height * (wing * .020 + arm * grip_wave * .004)
            points.append((sx + dx + self.padding, sy + dy + self.padding))
        mesh = [
            (rect, points[i] + points[i + stride] + points[i + stride + 1] + points[i + 1])
            for rect, i in cells
        ]
        source = self.art if art is None else art
        return source.transform(source.size, Image.Transform.MESH, mesh,
                                resample=Image.Resampling.BICUBIC)
