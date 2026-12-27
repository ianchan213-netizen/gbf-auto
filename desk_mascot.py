"""Render the star chart and mascot as independently animated layers."""
from math import cos, pi, sin
from pathlib import Path
from time import monotonic
import tkinter as tk

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageOps, ImageTk

from mascot_motion import MascotRig


HALO_COLORS = {
    "idle": ("#945be4", "#a994ed"),
    "running": ("#19c7ff", "#82e7ff"),
    "stopped": ("#e24587", "#ff9bbf"),
}


def halo_mask(art):
    """Color the shadowed sky while preserving the luminous stars and frame."""
    width, height = art.size
    glow = Image.new("L", art.size)
    draw = ImageDraw.Draw(glow)
    draw.ellipse((width * .06, height * .08, width * .94, height * .39), fill=81)
    draw.ellipse((width * .05, height * .64, width * .95, height * .94), fill=91)
    draw.ellipse((width * .04, height * .28, width * .96, height * .73), fill=51)
    glow = glow.filter(ImageFilter.GaussianBlur(width * .116))

    sky = Image.new("L", art.size)
    ImageDraw.Draw(sky).rounded_rectangle(
        (width * .055, height * .035, width * .945, height * .965),
        radius=width * .07, fill=255)
    sky = sky.filter(ImageFilter.GaussianBlur(width * .013))
    shadows = ImageOps.grayscale(art).point([max(0, min(255, round((116 - v) * 4))) for v in range(256)])
    return ImageChops.multiply(ImageChops.multiply(glow, sky), shadows)


def halo_art(art, mask, color):
    tint = Image.new("RGBA", art.size, color)
    tint.putalpha(mask)
    return Image.alpha_composite(art, tint)


class MascotPanel(tk.Canvas):
    WIDTH = 282
    FRAME_MS = 50
    STOP_POSE_SECONDS = 1.65
    FLASH_SECONDS = .28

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
        mask = halo_mask(art)
        self.cards = {status: halo_art(art, mask, color)
                      for status, (color, _) in HALO_COLORS.items()}
        self.status = "idle"
        self.size = None
        self.photos = {}
        self.rig = None
        self.character_photo = None
        self.stop_photo = None
        self.stop_started = None
        self.card_size = None
        self.motion_job = None
        self.motion_origin = monotonic()
        self.border = self.create_rectangle(0, 0, 0, 0, width=2)
        self.picture = self.create_image(0, 0)
        self.dials = []
        for _ in range(3):
            ring = self.create_oval(0, 0, 0, 0)
            arc = self.create_arc(0, 0, 0, 0, style="arc", extent=65)
            ticks = [self.create_line(0, 0, 0, 0) for _ in range(8)]
            hands = [self.create_line(0, 0, 0, 0) for _ in range(2)]
            point = self.create_oval(0, 0, 0, 0, outline="")
            self.dials.append((ring, arc, ticks, hands, point))
        self.character = self.create_image(0, 0)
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

    def play_stop_effect(self):
        self.stop_started = monotonic() - self.motion_origin

    def update_card(self):
        if self.size is None:
            return
        if self.status not in self.photos:
            fitted = ImageOps.contain(self.cards[self.status], self.size, Image.Resampling.LANCZOS)
            self.photos[self.status] = ImageTk.PhotoImage(fitted, master=self)
        photo = self.photos[self.status]
        self.card_size = (photo.width(), photo.height())
        self.itemconfigure(self.picture, image=photo)
        self.itemconfigure(self.border, outline=HALO_COLORS[self.status][1])
        x, y = self.winfo_width() / 2, self.winfo_height() / 2
        rx, ry = photo.width() / 2 + 3, photo.height() / 2 + 3
        self.coords(self.border, x-rx, y-ry, x+rx, y+ry)
        self.coords(self.picture, x, y)

    def draw(self, event):
        if min(event.width, event.height) < 24:
            self.stop_motion()
            return
        size = (event.width - 12, event.height - 12)
        if size != self.size:
            self.size = size
            self.photos.clear()
            self.rig = None
            self.character_photo = None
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
        self.draw_dials(elapsed, x, y, width, height)
        if self.show_stop_effect(elapsed, x, y, width, height):
            return
        if self.rig is None:
            body = ImageOps.contain(self.sprite, (max(1, round(width * .93)),
                                                 max(1, round(height * .73))),
                                    Image.Resampling.LANCZOS)
            self.rig = MascotRig(body)
        frame = self.rig.render(elapsed)
        if self.character_photo is None:
            self.character_photo = ImageTk.PhotoImage(frame, master=self)
            self.itemconfigure(self.character, image=self.character_photo)
        else:
            self.character_photo.paste(frame)
        breath = sin(2 * pi * elapsed / 5.8)
        self.coords(self.character, x + width * .002 * sin(elapsed * .49),
                    y - height * .004 * breath)

    def show_stop_effect(self, elapsed, x, y, width, height):
        age = elapsed - self.stop_started if self.stop_started is not None else float("inf")
        if age >= self.STOP_POSE_SECONDS:
            if self.stop_started is not None:
                self.stop_started = None
                self.itemconfigure(self.gunner, state="hidden")
                self.itemconfigure(self.muzzle_flash, state="hidden")
                self.itemconfigure(self.flash_core, state="hidden")
                self.itemconfigure(self.character, state="normal")
            return False

        if self.stop_photo is None:
            fit = (max(1, round(width * .89)), max(1, round(height * .66)))
            pose = ImageOps.contain(self.stop_sprite, fit, Image.Resampling.LANCZOS)
            self.stop_photo = ImageTk.PhotoImage(pose, master=self)
        recoil = max(0, 1 - age / .23) ** 2
        cx = x + width * (.03 + .026 * recoil)
        cy = y + height * (.061 - .015 * recoil)
        self.coords(self.gunner, cx, cy)
        self.itemconfigure(self.character, state="hidden")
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

    def draw_dials(self, elapsed, x, y, width, height):
        accent = ImageColor.getrgb(HALO_COLORS[self.status][1])
        sky = (13, 18, 44)

        def tone(strength):
            return "#%02x%02x%02x" % tuple(round(a + (b - a) * strength)
                                          for a, b in zip(sky, accent))

        layouts = ((-.24, -.34, .139, 50), (.17, -.285, .097, -37), (.05, .355, .133, 56))
        for (ring, arc, ticks, hands, point), (offset_x, offset_y, scale, period) in zip(
                self.dials, layouts):
            cx, cy = x + width * offset_x, y + height * offset_y
            radius = width * scale
            phase = 2 * pi * elapsed / period
            bounds = (cx-radius, cy-radius, cx+radius, cy+radius)
            self.coords(ring, *bounds)
            self.coords(arc, *bounds)
            self.itemconfigure(ring, outline=tone(.28))
            self.itemconfigure(arc, outline=tone(.65), start=-phase * 180 / pi)

            for index, tick in enumerate(ticks):
                angle = phase + index * pi / 4
                dx, dy = radius * cos(angle), radius * sin(angle)
                inner = .82 if index % 2 == 0 else .90
                self.coords(tick, cx + inner * dx, cy + inner * dy, cx + dx, cy + dy)
                self.itemconfigure(tick, fill=tone(.51))

            for hand, angle, length in zip(hands, (phase * 1.3, -.85 + phase * .43), (.69, .44)):
                self.coords(hand, cx, cy, cx + radius * length * cos(angle),
                            cy + radius * length * sin(angle))
                self.itemconfigure(hand, fill=tone(.55))

            orbit = phase + .65
            px, py = cx + radius * cos(orbit), cy + radius * sin(orbit)
            self.coords(point, px - 1.5, py - 1.5, px + 1.5, py + 1.5)
            self.itemconfigure(point, fill=tone(.88))
