"""Show the complete Raid Desk mascot card with a status-sensitive starfield."""
from pathlib import Path
import tkinter as tk

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageTk


HALO_COLORS = {
    "idle": ("#945be4", "#a994ed"),
    "running": ("#19c7ff", "#82e7ff"),
    "stopped": ("#e24587", "#ff9bbf"),
}


def halo_mask(art):
    """Limit the colored light to the dark sky around the mascot and gold frame."""
    width, height = art.size
    glow = Image.new("L", art.size)
    draw = ImageDraw.Draw(glow)
    draw.ellipse((width * .06, height * .08, width * .94, height * .39), fill=120)
    draw.ellipse((width * .05, height * .64, width * .95, height * .94), fill=135)
    draw.ellipse((width * .04, height * .28, width * .96, height * .73), fill=95)
    glow = glow.filter(ImageFilter.GaussianBlur(width * .075))

    sky = Image.new("L", art.size)
    draw = ImageDraw.Draw(sky)
    draw.rounded_rectangle((width * .055, height * .035, width * .945, height * .965),
                           radius=width * .07, fill=255)
    # Keep the spear, horns, wings, and clothing out of the light mask.
    silhouette = (
        (.10, .13), (.19, .13), (.27, .24), (.35, .29), (.43, .25),
        (.81, .24), (.94, .37), (.98, .64), (.89, .83), (.45, .87),
        (.16, .84), (.03, .70), (.02, .53), (.12, .40), (.02, .34),
    )
    protection = Image.new("L", art.size, 255)
    ImageDraw.Draw(protection).polygon(
        [(x * width, y * height) for x, y in silhouette], fill=0)
    protection = protection.filter(ImageFilter.GaussianBlur(width * .045))
    sky = ImageChops.multiply(sky.filter(ImageFilter.GaussianBlur(width * .013)), protection)
    shadows = ImageOps.grayscale(art).point([max(0, min(255, round((116 - v) * 4))) for v in range(256)])
    return ImageChops.multiply(ImageChops.multiply(glow, sky), shadows)


def halo_art(art, mask, color):
    tint = Image.new("RGBA", art.size, color)
    tint.putalpha(mask)
    return Image.alpha_composite(art, tint)


class MascotPanel(tk.Canvas):
    WIDTH = 282

    def __init__(self, parent, mode):
        super().__init__(parent, width=self.WIDTH, height=220, highlightthickness=0)
        path = Path(__file__).with_name("assets") / "raid-mascot-star-card.png"
        with Image.open(path) as source:
            art = source.convert("RGBA")
        mask = halo_mask(art)
        self.cards = {status: halo_art(art, mask, color)
                      for status, (color, _) in HALO_COLORS.items()}
        self.status = "idle"
        self.size = None
        self.photos = {}
        self.border = self.create_rectangle(0, 0, 0, 0, width=2)
        self.picture = self.create_image(0, 0)
        self.bind("<Configure>", self.draw)
        self.set_mode(mode)

    def set_mode(self, mode):
        self.configure(background="#050b23" if mode == "dark" else "#e8edf3")

    def set_status(self, status):
        if status != self.status:
            self.status = status
            self.update_card()

    def update_card(self):
        if self.size is None:
            return
        if self.status not in self.photos:
            fitted = ImageOps.contain(self.cards[self.status], self.size, Image.Resampling.LANCZOS)
            self.photos[self.status] = ImageTk.PhotoImage(fitted, master=self)
        photo = self.photos[self.status]
        self.itemconfigure(self.picture, image=photo)
        self.itemconfigure(self.border, outline=HALO_COLORS[self.status][1])
        x, y = self.winfo_width() / 2, self.winfo_height() / 2
        rx, ry = photo.width() / 2 + 3, photo.height() / 2 + 3
        self.coords(self.border, x-rx, y-ry, x+rx, y+ry)
        self.coords(self.picture, x, y)

    def draw(self, event):
        if min(event.width, event.height) < 24:
            return
        size = (event.width - 12, event.height - 12)
        if size != self.size:
            self.size = size
            self.photos.clear()
        self.update_card()
