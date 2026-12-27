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

# Muzzle locations are normalized to the centered, cropped stop pose.
MASCOTS = {
    "dragon": ("sprite", "stop", (-.395, -.35)),
    "cat": ("cat", "cat-stop", (-.406, -.339)),
    "whale": ("whale", "whale-stop", (-.389, -.309)),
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


def fit_sprite(sprite, size, *, firing=False):
    width, height = size
    # Reserve enough width for the broadest sprite in each pose. Every
    # character can then use the same height without stretching the art.
    widest = 1 if firing else .73
    target_height = min(height * (.66 if firing else .73), width * .91 / widest)
    return ImageOps.contain(sprite, (max(1, round(width * .94)),
                                    max(1, round(target_height))),
                            Image.Resampling.LANCZOS)


def stop_position(size, pose_height):
    """Center a stop pose horizontally and share the idle silhouette's bottom."""
    width, height = size
    idle_height = min(height * .73, width * .91 / .73)
    return width / 2, (height + round(idle_height) - pose_height) / 2


def load_sprite(assets, name, alpha_threshold):
    with Image.open(assets / f"raid-mascot-{name}.png") as source:
        sprite = source.convert("RGBA")
    bounds = sprite.getchannel("A").point(
        lambda alpha: 255 if alpha > alpha_threshold else 0).getbbox()
    return sprite.crop(bounds) if bounds else sprite


def halo_mask(size, sprite, *, accent_enabled=True, firing=False, offset_x=0):
    width = min(size[0], 320)
    height = round(size[1] * width / size[0])
    glow = Image.new("L", (width, height))
    draw = ImageDraw.Draw(glow)
    draw.ellipse((width * .67, height * .31, width * .89, height * .54), fill=119)
    draw.ellipse((width * .79, height * .49, width * .89, height * .72), fill=79)
    draw.ellipse((width * .68, height * .318, width * .83, height * .47), fill=194)
    accent = glow.filter(ImageFilter.GaussianBlur(width * .057)).point(
        [round(value * .88) for value in range(256)])

    body = fit_sprite(sprite, glow.size, firing=firing)
    silhouette = Image.new("L", glow.size)
    cx, cy = stop_position(glow.size, body.height) if firing else (width / 2, height / 2)
    left, top = cx - body.width / 2 + width * offset_x, cy - body.height / 2
    silhouette.paste(body.getchannel("A"), (round(left), round(top)))
    spread = silhouette.filter(ImageFilter.GaussianBlur(width * .060))
    soft_edge = silhouette.filter(ImageFilter.GaussianBlur(width * .029))
    surround = ImageChops.add(
        spread.point([round(value * .54) for value in range(256)]),
        soft_edge.point([round(value * .23) for value in range(256)]))
    mask = ImageChops.lighter(accent, surround) if accent_enabled else surround
    return mask.resize(size, Image.Resampling.BICUBIC)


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
    MESH_INTERVAL = .10
    STOP_POSE_SECONDS = 1.65
    FLASH_SECONDS = .28
    STAR_TRAVEL_SECONDS = 88

    def __init__(self, parent, mode, mascot="dragon", *, animated=True):
        super().__init__(parent, width=self.WIDTH, height=220, highlightthickness=0)
        self.assets = Path(__file__).with_name("assets")
        with Image.open(self.assets / "raid-mascot-starfield.png") as source:
            source.thumbnail((360, 720), Image.Resampling.LANCZOS)
            art = source.convert("RGBA")
        self.base_card = star_card(art)
        self.fitted_base = None
        self.sky_shadows = None
        self.status = "idle"
        self.size = None
        self.fitted_cards = {}
        self.fitted_stop_cards = {}
        self.card_photo = None
        self.rig = None
        self.lit_sprites = {}
        self.last_sprite_frame = float("-inf")
        self.click_blink_pending = False
        self.click_blink_at = float("-inf")
        self.character_frame = None
        self.stop_photo = None
        self.stop_started = None
        self.card_size = None
        self.animated = animated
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
        self.mascot = None
        self.set_mascot(mascot)

    def set_mode(self, mode):
        from desk_theme import DARK, LIGHT
        self.configure(background=(DARK if mode == "dark" else LIGHT)["SURFACE"])

    def set_mascot(self, mascot):
        if mascot == self.mascot:
            return
        sprite, stop_sprite, muzzle = MASCOTS[mascot]
        body = load_sprite(self.assets, sprite, 8)
        stop = load_sprite(self.assets, stop_sprite, 16)
        self.mascot, self.sprite, self.stop_sprite, self.muzzle = mascot, body, stop, muzzle
        self.idle_offset_x = .05 if mascot == "whale" else 0
        self.rig = None
        self.lit_sprites.clear()
        self.character_frame = None
        self.stop_photo = None
        mask_width = min(320, self.base_card.width)
        mask_size = (mask_width, round(mask_width * self.base_card.height / self.base_card.width))
        self.idle_mask = halo_mask(mask_size, body, accent_enabled=mascot == "dragon",
                                   offset_x=self.idle_offset_x)
        self.stop_mask = halo_mask(mask_size, stop, accent_enabled=False, firing=True)
        self.fitted_cards.clear()
        self.fitted_stop_cards.clear()
        self.update_card()
        self.redraw_pose()

    def redraw_pose(self):
        self.show_motion(monotonic() - self.motion_origin if self.animated else 0)

    def set_animated(self, enabled):
        if enabled == self.animated:
            return
        self.animated = enabled
        if enabled:
            self.start_motion()
        else:
            self.stop_motion()
            self.click_blink_pending = False
            self.click_blink_at = float("-inf")
            if self.stop_started is not None:
                self.hide_stop_effect()
            self.character_frame = None
            self.redraw_pose()

    def fitted_card(self, mask):
        mask = mask.resize(self.fitted_base.size, Image.Resampling.BICUBIC)
        mask = ImageChops.multiply(mask, self.sky_shadows)
        return halo_art(self.fitted_base, mask, HALO_COLORS[self.status][0]).convert("RGB")

    def set_status(self, status):
        if status != self.status:
            self.status = status
            self.update_card()
            self.last_sprite_frame = float("-inf")
            if not self.animated:
                self.redraw_pose()

    def play_stop_effect(self):
        if self.animated:
            self.stop_started = monotonic() - self.motion_origin

    def blink_on_click(self):
        self.click_blink_pending = self.animated

    def update_card(self):
        if self.size is None:
            return
        if self.fitted_base is None:
            self.fitted_base = ImageOps.contain(self.base_card, self.size, Image.Resampling.LANCZOS)
            self.sky_shadows = ImageOps.grayscale(self.fitted_base).point(
                [max(0, min(255, (150 - value) * 4)) for value in range(256)])
        if self.status not in self.fitted_cards:
            self.fitted_cards[self.status] = self.fitted_card(self.idle_mask)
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
        # Extra space around the 1:2 card only changes its canvas position.
        width = min(size[0], size[1] // 2)
        fit = (width, width * 2)
        if fit != self.size:
            self.size = fit
            self.fitted_cards.clear()
            self.fitted_stop_cards.clear()
            self.fitted_base = None
            self.card_photo = None
            self.rig = None
            self.lit_sprites.clear()
            self.character_frame = None
            self.stop_photo = None
            self.update_card()
            self.redraw_pose()
        else:
            self.update_card()
        self.start_motion()

    def start_motion(self, event=None, *, delay=None):
        if self.animated and self.motion_job is None and self.winfo_ismapped() and self.card_size:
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
        if self.show_stop_effect(elapsed, x, y, width, height):
            if self.status not in self.fitted_stop_cards:
                self.fitted_stop_cards[self.status] = self.fitted_card(self.stop_mask)
            card = self.fitted_stop_cards[self.status].copy()
            self.draw_stars(card, elapsed)
            self.card_photo.paste(card)
            return
        card = self.fitted_cards[self.status].copy()
        self.draw_stars(card, elapsed)
        if self.rig is None:
            body = fit_sprite(self.sprite, self.card_size)
            self.rig = MascotRig(body, self.mascot)
        if self.click_blink_pending:
            self.click_blink_pending = False
            self.click_blink_at = elapsed
        age = elapsed - self.click_blink_at
        click_blink = sin(pi * age / .25) if 0 <= age < .25 else 0
        blink = max(blink_amount(elapsed), click_blink)
        blink_stage = round(blink * 8)
        if (self.character_frame is None
                or elapsed - self.last_sprite_frame >= self.MESH_INTERVAL - .005):
            if self.status not in self.lit_sprites:
                self.lit_sprites[self.status] = rim_light(
                    self.rig.art, HALO_COLORS[self.status][0])
            self.character_frame = self.rig.render_mesh(elapsed, art=self.lit_sprites[self.status])
            self.last_sprite_frame = elapsed
        breath = sin(2 * pi * elapsed / 5.8)
        frame = self.character_frame
        if blink_stage:
            # Blinks stay at the display frame rate without warping the body again.
            frame = Image.alpha_composite(frame, self.rig.eyelid_overlay(blink_stage))
        left = round((width - frame.width) / 2 +
                     width * (self.idle_offset_x + .002 * sin(elapsed * .49)))
        top = round((height - frame.height) / 2 - height * .004 * breath)
        # Tk uploads opaque RGB much faster than a changing transparent sprite.
        card.paste(frame, (left, top), frame)
        self.card_photo.paste(card)

    def hide_stop_effect(self):
        self.stop_started = None
        for item in (self.gunner, self.muzzle_flash, self.flash_core):
            self.itemconfigure(item, state="hidden")

    def show_stop_effect(self, elapsed, x, y, width, height):
        age = elapsed - self.stop_started if self.stop_started is not None else float("inf")
        if age >= self.STOP_POSE_SECONDS:
            if self.stop_started is not None:
                self.hide_stop_effect()
            return False

        if self.stop_photo is None:
            pose = fit_sprite(self.stop_sprite, self.card_size, firing=True)
            self.stop_photo = ImageTk.PhotoImage(pose, master=self)
            self.itemconfigure(self.gunner, image=self.stop_photo)
        recoil = max(0, 1 - age / .23) ** 2
        pose_x, pose_y = stop_position((width, height), self.stop_photo.height())
        cx = x - width / 2 + pose_x + width * .018 * recoil
        cy = y - height / 2 + pose_y - height * .010 * recoil
        self.coords(self.gunner, cx, cy)
        if self.itemcget(self.gunner, "state") != "normal":
            self.itemconfigure(self.gunner, state="normal")

        if age >= self.FLASH_SECONDS:
            self.itemconfigure(self.muzzle_flash, state="hidden")
            self.itemconfigure(self.flash_core, state="hidden")
            return True

        # The spark originates at the barrel and never crosses the star card edge.
        muzzle_x = cx + self.stop_photo.width() * self.muzzle[0]
        muzzle_y = cy + self.stop_photo.height() * self.muzzle[1]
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
