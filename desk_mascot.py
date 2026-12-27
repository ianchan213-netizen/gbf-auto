"""Render the star chart and mascot as independently animated layers."""
from math import cos, pi, sin
from pathlib import Path
from time import monotonic
import tkinter as tk

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageOps, ImageTk

from mascot_motion import MascotRig, blink_amount


HALO_COLORS = {
    "idle": ("#945be4", "#bc8afa"),
    "running": ("#19c7ff", "#82e7ff"),
    "stopped": ("#e24587", "#ff9bbf"),
}

# The painted arcs are elliptical and slightly off-center. These are their
# horizontal centers, apexes and radii in the 887 x 1774 source artwork.
STAR_TRACKS = (
    (450, 61, 418, 491, 1, (.05, .54)),
    (446, 166, 297, 314, 1, (.24, .72)),
    (452, 232, 248, 261, 1, (.12, .80)),
    (448, 295, 184, 190, 1, (.38,)),
    (456, 1681, 415, 413, -1, (.17, .65)),
    (446, 1556, 233, 184, -1, (.31, .83)),
)


def star_card(art):
    """Add a fixed warm bloom and arc to the painted star chart."""
    width, height = art.size
    luminance = ImageOps.grayscale(art)
    shadows = luminance.point([max(0, 255 - 2 * value) for value in range(256)])
    gold = Image.new("L", art.size)
    draw = ImageDraw.Draw(gold)
    draw.ellipse((width * .44, height * .105, width * .56, height * .158), fill=154)
    arc = (width * .15, height * .25, width * .85, height * .62)
    draw.arc(arc, 199, 341, fill=145, width=max(1, round(width * .012)))
    warm = Image.new("RGBA", art.size, "#efad55")
    warm.putalpha(gold.filter(ImageFilter.GaussianBlur(width * .024)))
    ImageDraw.Draw(warm).arc(arc, 199, 341, fill=(239, 192, 115, 180),
                            width=max(1, round(width * .003)))
    warm.putalpha(ImageChops.multiply(warm.getchannel("A"), shadows))
    return Image.alpha_composite(art, warm)


def fit_sprite(sprite, size):
    width, height = size
    return ImageOps.contain(sprite, (max(1, round(width * .93)),
                                    max(1, round(height * .73))),
                            Image.Resampling.LANCZOS)


def halo_mask(size, sprite):
    width = min(size[0], 320)
    height = round(size[1] * width / size[0])
    glow = Image.new("L", (width, height))
    draw = ImageDraw.Draw(glow)
    draw.ellipse((width * .67, height * .31, width * .89, height * .54), fill=119)
    draw.ellipse((width * .79, height * .49, width * .89, height * .72), fill=79)
    draw.ellipse((width * .68, height * .318, width * .83, height * .47), fill=194)
    accent = glow.filter(ImageFilter.GaussianBlur(width * .057)).point(
        [round(value * .88) for value in range(256)])

    body = fit_sprite(sprite, glow.size)
    silhouette = Image.new("L", glow.size)
    silhouette.paste(body.getchannel("A"), ((width - body.width) // 2,
                                            (height - body.height) // 2))
    spread = silhouette.filter(ImageFilter.GaussianBlur(width * .060))
    soft_edge = silhouette.filter(ImageFilter.GaussianBlur(width * .029))
    surround = ImageChops.add(
        spread.point([round(value * .54) for value in range(256)]),
        soft_edge.point([round(value * .23) for value in range(256)]))
    return ImageChops.lighter(accent, surround).resize(size, Image.Resampling.BICUBIC)


def rim_light(frame, color):
    """Add soft reflected light to the horn, hair and upper wing."""
    width, height = frame.size
    alpha = frame.getchannel("A")
    offset = max(1, round(width * .021))
    inset = Image.new("L", frame.size)
    inset.paste(alpha, (-offset, offset))
    edge = ImageChops.subtract(alpha, inset)

    areas = Image.new("L", frame.size)
    draw = ImageDraw.Draw(areas)
    draw.ellipse((width * .62, height * .11, width * .86, height * .35), fill=189)
    draw.ellipse((width * .79, height * .47, width * .97, height * .58), fill=115)
    draw.ellipse((width * .82, height * .60, width * .99, height * .72), fill=103)
    areas = areas.filter(ImageFilter.GaussianBlur(width * .025))

    # Light the painted surfaces while preserving the dark ink and alpha edge.
    painted = ImageOps.grayscale(frame).point(
        [min(255, max(0, (value - 83) * 3)) for value in range(256)])
    reflection = ImageChops.multiply(edge.filter(
        ImageFilter.GaussianBlur(width * .008)), areas)
    reflection = ImageChops.multiply(ImageChops.multiply(reflection, painted), alpha)
    pearl = tuple(round(.23 * value + .77 * 255) for value in ImageColor.getrgb(color))
    result = Image.composite(Image.new("RGBA", frame.size, pearl), frame, reflection)
    result.putalpha(alpha)
    return result


def halo_art(art, mask, color):
    tint = Image.new("RGBA", art.size, color)
    tint.putalpha(mask)
    return Image.alpha_composite(art, tint)


class MascotPanel(tk.Canvas):
    WIDTH = 282
    FRAME_MS = 50
    MESH_INTERVAL = .05
    STOP_POSE_SECONDS = 1.65
    FLASH_SECONDS = .28
    STAR_TRAVEL_SECONDS = 88

    def __init__(self, parent, mode):
        super().__init__(parent, width=self.WIDTH, height=220, highlightthickness=0)
        assets = Path(__file__).with_name("assets")
        with Image.open(assets / "raid-mascot-starfield.png") as source:
            art = source.convert("RGBA")
        with Image.open(assets / "raid-mascot-sprite.png") as source:
            sprite = source.convert("RGBA")
        with Image.open(assets / "raid-mascot-stop.png") as source:
            stop_sprite = source.convert("RGBA")
        stop_bounds = stop_sprite.getchannel("A").point(lambda value: 255 if value > 16 else 0).getbbox()
        self.stop_sprite = stop_sprite.crop(stop_bounds) if stop_bounds else stop_sprite
        bounds = sprite.getchannel("A").point(lambda alpha: 255 if alpha > 8 else 0).getbbox()
        self.sprite = sprite.crop(bounds) if bounds else sprite
        base = star_card(art)
        shadows = ImageOps.grayscale(base).point(
            [max(0, min(255, (150 - value) * 4)) for value in range(256)])
        mask = ImageChops.multiply(halo_mask(base.size, self.sprite), shadows)
        self.cards = {status: halo_art(base, mask, color)
                      for status, (color, _) in HALO_COLORS.items()}
        self.status = "idle"
        self.size = None
        self.fitted_cards = {}
        self.card_photo = None
        self.rig = None
        self.lit_sprites = {}
        self.last_sprite_frame = float("-inf")
        self.last_blink_stage = 0
        self.character_frame = None
        self.stop_photo = None
        self.stop_started = None
        self.card_size = None
        self.motion_job = None
        self.motion_origin = monotonic()
        self.border = self.create_rectangle(0, 0, 0, 0, width=2)
        self.picture = self.create_image(0, 0)
        self.track_stars = [
            (track[:-1], phase)
            for track in STAR_TRACKS for phase in track[-1]
        ]
        self.gunner = self.create_image(0, 0, state="hidden")
        self.muzzle_flash = self.create_polygon(0, 0, state="hidden")
        self.flash_core = self.create_polygon(0, 0, state="hidden")
        self.bind("<Configure>", self.draw)
        self.bind("<Map>", self.start_motion)
        self.bind("<Unmap>", self.stop_motion)
        self.bind("<Destroy>", self.stop_motion)
        self.set_mode(mode)

    def set_mode(self, mode):
        self.configure(background="#050b23" if mode == "dark" else "#e8edf3")

    def set_status(self, status):
        if status != self.status:
            self.status = status
            self.update_card()
            self.last_sprite_frame = float("-inf")

    def play_stop_effect(self):
        self.stop_started = monotonic() - self.motion_origin

    def update_card(self):
        if self.size is None:
            return
        if self.status not in self.fitted_cards:
            fitted = ImageOps.contain(self.cards[self.status], self.size, Image.Resampling.LANCZOS)
            self.fitted_cards[self.status] = fitted.convert("RGB")
        card = self.fitted_cards[self.status]
        self.card_size = card.size
        if self.card_photo is None:
            self.card_photo = ImageTk.PhotoImage(card, master=self)
            self.itemconfigure(self.picture, image=self.card_photo)
        self.itemconfigure(self.border, outline=HALO_COLORS[self.status][1])
        x, y = self.winfo_width() / 2, self.winfo_height() / 2
        rx, ry = card.width / 2 + 3, card.height / 2 + 3
        self.coords(self.border, x-rx, y-ry, x+rx, y+ry)
        self.coords(self.picture, x, y)

    def draw(self, event):
        if min(event.width, event.height) < 24:
            self.stop_motion()
            return
        size = (event.width - 12, event.height - 12)
        if size != self.size:
            self.size = size
            self.fitted_cards.clear()
            self.card_photo = None
            self.rig = None
            self.lit_sprites.clear()
            self.character_frame = None
            self.stop_photo = None
        self.update_card()
        self.show_motion(monotonic() - self.motion_origin)
        self.start_motion()

    def start_motion(self, event=None, *, delay=None):
        if self.motion_job is None and self.winfo_ismapped() and self.card_size:
            self.motion_job = self.after(self.FRAME_MS if delay is None else delay, self.animate)

    def stop_motion(self, event=None):
        if self.motion_job is not None:
            self.after_cancel(self.motion_job)
            self.motion_job = None

    def animate(self):
        self.motion_job = None
        if self.winfo_ismapped() and min(self.winfo_width(), self.winfo_height()) >= 24:
            started = monotonic()
            self.show_motion(started - self.motion_origin)
            spent_ms = round((monotonic() - started) * 1000)
            self.start_motion(delay=max(12, self.FRAME_MS - spent_ms))

    def show_motion(self, elapsed):
        if not self.card_size:
            return
        width, height = self.card_size
        x, y = self.coords(self.picture)
        card = self.fitted_cards[self.status].copy()
        self.draw_stars(card, elapsed)
        if self.show_stop_effect(elapsed, x, y, width, height):
            self.card_photo.paste(card)
            return
        if self.rig is None:
            body = fit_sprite(self.sprite, self.card_size)
            self.rig = MascotRig(body)
        blink = blink_amount(elapsed)
        blink_stage = round(blink * 8)
        if (self.character_frame is None or blink_stage != self.last_blink_stage
                or elapsed - self.last_sprite_frame >= self.MESH_INTERVAL - .005):
            if self.status not in self.lit_sprites:
                self.lit_sprites[self.status] = rim_light(
                    self.rig.art, HALO_COLORS[self.status][0])
            self.character_frame = self.rig.render(
                elapsed, blink, art=self.lit_sprites[self.status])
            self.last_sprite_frame = elapsed
            self.last_blink_stage = blink_stage
        breath = sin(2 * pi * elapsed / 5.8)
        frame = self.character_frame
        left = round((width - frame.width) / 2 + width * .002 * sin(elapsed * .49))
        top = round((height - frame.height) / 2 - height * .004 * breath)
        # Tk uploads opaque RGB much faster than a changing transparent sprite.
        card.paste(frame, (left, top), frame)
        self.card_photo.paste(card)

    def show_stop_effect(self, elapsed, x, y, width, height):
        age = elapsed - self.stop_started if self.stop_started is not None else float("inf")
        if age >= self.STOP_POSE_SECONDS:
            if self.stop_started is not None:
                self.stop_started = None
                self.itemconfigure(self.gunner, state="hidden")
                self.itemconfigure(self.muzzle_flash, state="hidden")
                self.itemconfigure(self.flash_core, state="hidden")
            return False

        if self.stop_photo is None:
            fit = (max(1, round(width * .89)), max(1, round(height * .66)))
            pose = ImageOps.contain(self.stop_sprite, fit, Image.Resampling.LANCZOS)
            self.stop_photo = ImageTk.PhotoImage(pose, master=self)
        recoil = max(0, 1 - age / .23) ** 2
        cx = x + width * (.03 + .026 * recoil)
        cy = y + height * (.061 - .015 * recoil)
        self.coords(self.gunner, cx, cy)
        self.itemconfigure(self.gunner, image=self.stop_photo, state="normal")

        if age >= self.FLASH_SECONDS:
            self.itemconfigure(self.muzzle_flash, state="hidden")
            self.itemconfigure(self.flash_core, state="hidden")
            return True

        # The spark originates at the barrel and never crosses the star card edge.
        muzzle_x = cx - self.stop_photo.width() * .395
        muzzle_y = cy - self.stop_photo.height() * .35
        outer = min(width * .18, muzzle_x - (x - width / 2 + 3))
        outer = max(1, outer)
        vertical = max(1, width * (.075 - .04 * age / self.FLASH_SECONDS))
        self.coords(self.muzzle_flash,
                    muzzle_x + 3, muzzle_y, muzzle_x - outer * .38, muzzle_y - vertical * .21,
                    muzzle_x - outer, muzzle_y - vertical, muzzle_x - outer * .72, muzzle_y,
                    muzzle_x - outer * .95, muzzle_y + vertical * .57,
                    muzzle_x - outer * .41, muzzle_y + vertical * .22)
        self.coords(self.flash_core, muzzle_x + 2, muzzle_y, muzzle_x - outer * .83,
                    muzzle_y - vertical * .67, muzzle_x - outer * .38, muzzle_y + 2)
        strength = max(0, 1 - age / self.FLASH_SECONDS)
        tint = tuple(round(a + (b - a) * strength ** .65)
                     for a, b in zip((43, 31, 77), (254, 180, 254)))
        self.itemconfigure(self.muzzle_flash, fill="#%02x%02x%02x" % tint, state="normal")
        self.itemconfigure(self.flash_core, fill="#fff0ff", state="normal" if strength > .47 else "hidden")
        return True

    def draw_stars(self, card, elapsed):
        width, height = card.size
        draw = ImageDraw.Draw(card)
        travel = elapsed / self.STAR_TRAVEL_SECONDS
        size = max(1, width * .0055)
        for track, phase in self.track_stars:
            center, apex, radius_x, radius_y, direction = track
            progress = (travel + phase) % 1
            angle = 2.3 * (progress - .5)
            art_x = center + direction * radius_x * sin(angle)
            art_y = apex + direction * radius_y * (1 - cos(angle))
            px = width * art_x / 887
            py = height * art_y / 1774
            # Fade at each end so a star can reenter without jumping across the card.
            brightness = min(1, progress * 13, (1 - progress) * 13)
            tip = size * (.5 + .5 * brightness)
            tint = tuple(round(dark + (light - dark) * brightness)
                         for dark, light in zip((13, 17, 42), (255, 223, 156)))
            draw.polygon(((px, py - tip), (px + tip * .7, py),
                          (px, py + tip), (px - tip * .7, py)), fill=tint)
