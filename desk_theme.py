"""Shared colors and widget styles for Raid Desk."""

import ctypes
from functools import lru_cache
from pathlib import Path
import sys


class Palette:
    BG = "#e5ebf6"
    SURFACE = "#f6f8fd"
    INK = "#162541"
    MUTED = "#4d5f7c"
    LINE = "#bcc8dd"
    HEADER = "#dce5f6"
    HEADER_TEXT = "#182947"
    HEADER_MUTED = "#485e7d"
    ACCENT = "#956029"
    ACCENT_DARK = "#784815"
    ACCENT_HOVER = "#7b4b20"
    ACCENT_SOFT = "#f0e5d2"
    SECONDARY = "#284466"
    SECONDARY_SOFT = "#e7edf8"
    WARNING = "#f8e8ca"
    WARNING_TEXT = "#70490e"
    DANGER = "#b53638"
    DANGER_DARK = "#922a2d"
    HOVER = "#d7e2f4"
    WHITE = "#ffffff"
    BORDER = "#9b8059"
    SUCCESS = "#dcefe4"
    SUCCESS_TEXT = "#236647"
    DANGER_SOFT = "#fae3e1"
    DANGER_BORDER = "#d18e87"
    DANGER_TEXT = "#922a2d"
    WARNING_BORDER = "#cfb480"
    WARNING_HOVER = "#f0d9ad"


LIGHT = {k: v for k, v in vars(Palette).items() if k.isupper()}
DARK = dict(
    BG="#070b1d", SURFACE="#10182f", INK="#f1f4fb", MUTED="#acbad5",
    LINE="#304060", HEADER="#0b1229", HEADER_TEXT="#fff1db", HEADER_MUTED="#b6c8e3",
    ACCENT="#f0c67e", ACCENT_DARK="#ffdfa5", ACCENT_HOVER="#ffe2ac", ACCENT_SOFT="#27334d",
    SECONDARY="#213c61", SECONDARY_SOFT="#172441", WARNING="#302536",
    WARNING_TEXT="#ffe0a1", DANGER="#820e3a", DANGER_DARK="#b0194a",
    HOVER="#263b5b", WHITE="#ffffff", BORDER="#a38962", SUCCESS="#16362c",
    SUCCESS_TEXT="#8df0b9", DANGER_SOFT="#4e1937", DANGER_BORDER="#ff91a7",
    DANGER_TEXT="#ffc5d2", WARNING_BORDER="#e9b968", WARNING_HOVER="#43334a",
)
CURRENT_MODE = "light"


def set_palette(mode):
    global CURRENT_MODE
    CURRENT_MODE = "dark" if mode == "dark" else "light"
    for name, color in (DARK if CURRENT_MODE == "dark" else LIGHT).items():
        setattr(Palette, name, color)


def appearance_path():
    import os
    from pathlib import Path
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".config") / "GBF-RaidDesk" / "appearance.json"


def load_appearance():
    import json
    try:
        settings = json.loads(appearance_path().read_text(encoding="utf8"))
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError):
        return {}


def save_appearance(**changes):
    import json
    import os
    import tempfile
    path = appearance_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump({**load_appearance(), **changes}, f)
        os.replace(tmp, path)
    finally:
        from pathlib import Path
        Path(tmp).unlink(missing_ok=True)


def decorate_header(header):
    """Paint a quiet strip of the mascot's star chart behind the title bar."""
    import tkinter as tk
    from PIL import Image, ImageOps, ImageTk

    sky = tk.Label(header, borderwidth=0, highlightthickness=0)
    sky.place(x=0, y=0, relwidth=1, relheight=1)
    sky.lower()
    with Image.open(Path(__file__).with_name("assets") / "raid-mascot-starfield.png") as source:
        stars = source.crop((42, 40, source.width - 42, 355)).convert("RGB")

    def redraw(event=None):
        width, height = header.winfo_width(), header.winfo_height()
        if min(width, height) < 2:
            return
        frame = Image.new("RGB", (width, height), Palette.HEADER)
        span = round(width * .70)
        stripe = ImageOps.fit(stars, (span, height), Image.Resampling.LANCZOS)
        mask = Image.new("L", (span, 1))
        mask.putdata([round((60 if CURRENT_MODE == "dark" else 30) *
                            min(1, x / (span * .17), (span - x) / (span * .17)))
                      for x in range(span)])
        frame.paste(stripe, ((width - span) // 2, 0), mask.resize(stripe.size))
        sky.image = ImageTk.PhotoImage(frame, master=header)
        sky.configure(image=sky.image)

    header.bind("<Configure>", redraw, add="+")
    return redraw


def recolor_widgets(root, old):
    """Update classic Tk widgets; ttk widgets follow their active theme."""
    import tkinter as tk
    from tkinter import ttk
    mapping = {color.lower(): getattr(Palette, name) for name, color in old.items()}
    mapping[old["WHITE"].lower()] = Palette.SURFACE
    backgrounds = ("background", "activebackground", "selectcolor", "selectbackground",
                   "highlightbackground", "highlightcolor", "insertbackground")
    foregrounds = ("foreground", "activeforeground", "disabledforeground", "selectforeground")
    def walk(widget):
        if not isinstance(widget, ttk.Widget):
            try:
                keys = widget.keys()
                changes = {}
                for key in backgrounds + foregrounds:
                    if key not in keys:
                        continue
                    value = str(widget.cget(key)).lower()
                    if key in foregrounds and value == old["WHITE"].lower():
                        continue
                    if value in mapping:
                        changes[key] = mapping[value]
                if changes:
                    widget.configure(**changes)
            except tk.TclError:
                pass
        for child in widget.winfo_children():
            walk(child)
    walk(root)


def set_titlebar_mode(root, mode):
    """Match the native Windows title bar when DWM supports it."""
    import os
    if os.name != "nt":
        return
    try:
        import ctypes as ct
        root.update_idletasks()
        get_parent = ct.windll.user32.GetParent
        get_parent.argtypes = [ct.c_void_p]
        get_parent.restype = ct.c_void_p
        hwnd = get_parent(root.winfo_id()) or root.winfo_id()
        value = ct.c_int(mode == "dark")
        set_attribute = ct.windll.dwmapi.DwmSetWindowAttribute
        set_attribute.argtypes = [ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_uint]
        set_attribute(hwnd, 20, ct.byref(value), ct.sizeof(value))
    except (AttributeError, OSError):
        pass


FONT_FAMILY = "MiSans TC"
FONT_DIR = Path(__file__).with_name("assets") / "fonts"
FONT_REGULAR = FONT_DIR / "MisansTC-Regular.ttf"
FONT_BOLD = FONT_DIR / "MisansTC-Bold.ttf"


@lru_cache(maxsize=1)
def load_ui_fonts():
    """Register the embedded MiSans TC faces for this Windows process."""
    if sys.platform != "win32":
        return False
    add_font = ctypes.windll.gdi32.AddFontResourceExW
    add_font.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p)
    add_font.restype = ctypes.c_int
    private = 0x10  # FR_PRIVATE
    regular = add_font(str(FONT_REGULAR), private, None)
    bold = add_font(str(FONT_BOLD), private, None)
    return bool(regular and bold)


def configure_ui_fonts(root):
    from tkinter import font as tkfont

    load_ui_fonts()
    for name in tkfont.names(root):
        if name.startswith("Tk"):
            tkfont.nametofont(name, root=root).configure(family=FONT_FAMILY)
    root.option_add("*Font", (FONT_FAMILY, 11))
    root.option_add("*TCombobox*Listbox.font", (FONT_FAMILY, 11))


def beveled_elements(style, buttons):
    """Draw stretchable ttk surfaces with clipped corners and focus states."""
    from PIL import Image, ImageColor, ImageDraw, ImageTk
    c = Palette
    images = []

    def tile(fill, outline, ornate=False):
        width, height = 42, 36
        points = [(9, 1), (32, 1), (40, 9), (40, 26),
                  (32, 34), (9, 34), (1, 26), (1, 9)]
        mask = Image.new("L", (width, height))
        ImageDraw.Draw(mask).polygon(points, fill=255)
        im = Image.new("RGBA", (width, height))
        draw = ImageDraw.Draw(im)
        rgb = ImageColor.getrgb(fill)
        for y in range(height):
            edge = (1 - y / height) ** 2
            light = (0.08 if ornate else 0.035) * edge
            tone = tuple(round(value + (255 - value) * light) for value in rgb)
            draw.line((0, y, width, y), fill=tone)
        im.putalpha(mask)
        draw.line(points + [points[0]], fill=outline, width=1)
        inner = [(10, 4), (31, 4), (37, 10), (37, 25),
                 (31, 31), (10, 31), (4, 25), (4, 10), (10, 4)]
        shade = ImageColor.getrgb(outline)
        inset = tuple(round(a * .48 + b * .52) for a, b in zip(shade, rgb))
        draw.line(inner, fill=inset, width=1)
        if ornate:
            draw.line([(4, 12), (4, 9), (9, 4), (13, 4)], fill=outline)
            draw.line([(30, 31), (33, 31), (37, 26), (37, 23)], fill=outline)
            if fill in (c.ACCENT, c.ACCENT_HOVER):
                draw.polygon([(33, 4), (36, 1), (39, 4), (36, 7)],
                             fill=c.WHITE, outline=outline)
        photo = ImageTk.PhotoImage(im, master=style.master)
        images.append(photo)
        return photo

    normal = tile(c.SECONDARY_SOFT, c.LINE)
    selected = tile(c.SECONDARY, c.ACCENT, ornate=True) if CURRENT_MODE == "dark" else tile(c.SURFACE, c.ACCENT)
    hover = tile(c.ACCENT_SOFT, c.BORDER)
    style.element_create("Raid.Tab", "image", normal, ("selected", selected),
                         ("active", hover), border=11, sticky="nsew")
    style.layout("TNotebook.Tab", [("Raid.Tab", {"sticky": "nsew", "children": [
        ("Notebook.padding", {"sticky": "nsew", "children": [
            ("Notebook.label", {"sticky": "nsew"})]})]})])
    badge = tile(c.SECONDARY_SOFT, c.BORDER, ornate=True)
    style.element_create("Raid.Badge", "image", badge, border=11, sticky="nsew")
    style.layout("RaidBadge.TLabel", [("Raid.Badge", {"sticky": "nsew", "children": [
        ("Label.padding", {"sticky": "nsew", "children": [
            ("Label.label", {"sticky": ""})]})]})])
    for name, (fill, _, border, active) in buttons.items():
        ornate = name != "Quiet"
        base = tile(fill, border, ornate)
        hot = tile(active, border, ornate)
        focus = tile(fill, c.ACCENT_DARK)
        disabled = (tile(fill, border, ornate) if name == "Warning"
                    else tile(c.SECONDARY_SOFT, c.LINE))
        element = "Raid." + name
        style.element_create(element, "image", base, ("disabled", disabled),
                             ("pressed", hot), ("focus", focus), ("active", hot),
                             border=11, sticky="nsew")
        layout = [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": ""})]})]})]
        style.layout(name + ".TButton", layout)
        if name == "Quiet":
            style.layout("TButton", layout)
    for name, border in (("RaidShell", c.BORDER), ("RaidActivity", c.LINE)):
        im = Image.new("RGBA", (24, 24))
        draw = ImageDraw.Draw(im)
        corners = [(5, 0), (18, 0), (23, 5), (23, 18), (18, 23),
                   (5, 23), (0, 18), (0, 5)]
        draw.polygon(corners, fill=c.SURFACE, outline=c.LINE)
        if name == "RaidShell":
            for x, y, dx, dy in ((5, 0, 1, 1), (18, 0, -1, 1),
                                 (5, 23, 1, -1), (18, 23, -1, -1)):
                draw.line((x - dx * 4, y + dy * 4, x, y, x + dx * 2, y), fill=border)
        photo = ImageTk.PhotoImage(im, master=style.master)
        images.append(photo)
        style.element_create(name, "image", photo, border=8, sticky="nsew")
        style.layout(name + ".TFrame", [(name, {"sticky": "nsew"})])
    for base in ("Radiobutton", "Checkbutton"):
        def indicator(selected=False, disabled=False):
            im = Image.new("RGBA", (23, 19))
            draw = ImageDraw.Draw(im)
            border = c.LINE if disabled else c.BORDER
            green = c.ACCENT
            if base == "Radiobutton":
                draw.ellipse((2, 2, 16, 16), outline=green if selected and not disabled else border, width=2)
                if selected:
                    draw.ellipse((6, 6, 12, 12), fill=c.MUTED if disabled else green)
            else:
                draw.rounded_rectangle((2, 2, 16, 16), radius=3, outline=border, width=2,
                                       fill=green if selected and not disabled else None)
                if selected:
                    draw.line([(5, 9), (8, 12), (13, 6)], fill=c.MUTED if disabled else "#12283a",
                              width=2, joint="curve")
            photo = ImageTk.PhotoImage(im, master=style.master)
            images.append(photo)
            return photo

        element = "Raid." + base
        style.element_create(element, "image", indicator(),
                             ("disabled", "selected", indicator(True, True)),
                             ("disabled", indicator(False, True)),
                             ("selected", indicator(True)))
        style.layout("T" + base, [(base + ".padding", {"sticky": "nsew", "children": [
            (element, {"side": "left", "sticky": ""}),
            (base + ".focus", {"side": "left", "sticky": "w", "children": [
                (base + ".label", {"sticky": "nsew"})]})]})])
    if not hasattr(style.master, "_raid_images"):
        style.master._raid_images = {}
    style.master._raid_images[style.theme_use()] = images


def apply_theme(style, font):
    c = Palette
    theme_name = "raid-" + CURRENT_MODE
    root = style.master
    if not hasattr(root, "_raid_themes"):
        root._raid_themes = set()
    if theme_name in root._raid_themes:
        style.theme_use(theme_name)
        return
    style.theme_create(theme_name, parent="clam")
    style.theme_use(theme_name)
    style.configure(".", font=font, background=c.BG, foreground=c.INK,
                    bordercolor=c.LINE, lightcolor=c.LINE, darkcolor=c.LINE,
                    troughcolor=c.BG, focuscolor=c.ACCENT)
    style.configure("TFrame", background=c.BG)
    style.configure("TLabel", background=c.BG, foreground=c.INK)
    style.configure("TEntry", fieldbackground=c.SURFACE, foreground=c.INK,
                    insertcolor=c.INK, padding=5, bordercolor=c.LINE)
    style.configure("TCombobox", fieldbackground=c.SURFACE, foreground=c.INK,
                    arrowcolor=c.MUTED, padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", c.SURFACE)],
              foreground=[("readonly", c.INK)])
    style.configure("TSpinbox", fieldbackground=c.SURFACE, foreground=c.INK, padding=4)
    for widget in ("TCheckbutton", "TRadiobutton"):
        style.configure(widget, background=c.SURFACE, foreground=c.INK)
        style.map(widget, background=[("active", c.ACCENT_SOFT)],
                  foreground=[("disabled", c.MUTED)])
    style.configure("Panel.TCheckbutton", background=c.BG)
    style.configure("Panel.TRadiobutton", background=c.BG)
    style.configure("RaidActivity.Vertical.TScrollbar", background=c.BORDER,
                    troughcolor=c.SURFACE, arrowcolor=c.BORDER,
                    bordercolor=c.LINE, lightcolor=c.LINE, darkcolor=c.LINE,
                    arrowsize=10, width=10)
    style.map("RaidActivity.Vertical.TScrollbar", background=[("active", c.ACCENT_SOFT)])
    style.configure("RaidBadge.TLabel", foreground=c.ACCENT_DARK, background=c.SURFACE,
                    padding=(9, 6), font=(FONT_FAMILY, 12, "bold"))
    style.configure("RaidCardBody.TFrame", background=c.SURFACE)
    style.configure("RaidCardBody.TLabel", background=c.SURFACE, foreground=c.INK)
    style.configure("RaidCard.TRadiobutton", background=c.SURFACE)
    style.configure("TButton", padding=(9, 6), background=c.SECONDARY_SOFT,
                    foreground=c.INK, bordercolor=c.LINE)
    style.map("TButton", background=[("active", c.HOVER), ("pressed", c.LINE)],
              foreground=[("disabled", c.MUTED)])
    style.configure("TNotebook", background=c.BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", padding=(12, 3), background=c.SECONDARY_SOFT,
                    foreground=c.MUTED, font=(FONT_FAMILY, 11, "bold"))
    style.map("TNotebook.Tab", background=[("selected", c.SURFACE), ("active", c.ACCENT_SOFT)],
              foreground=[("selected", c.ACCENT_DARK), ("active", c.ACCENT_DARK)])
    style.configure("TSeparator", background=c.LINE)

    dark = CURRENT_MODE == "dark"
    buttons = {
        "Primary": (c.ACCENT, "#12233f" if dark else c.WHITE,
                    c.ACCENT_DARK, c.ACCENT_HOVER),
        "Secondary": (c.SECONDARY, c.WHITE, c.BORDER, c.HOVER),
        "Quiet": (c.SECONDARY_SOFT, c.INK, c.LINE, c.HOVER),
        "Warning": (c.WARNING, c.WARNING_TEXT, c.WARNING_BORDER, c.WARNING_HOVER),
        "Danger": (c.DANGER, c.WHITE, c.DANGER_BORDER, c.DANGER_DARK),
    }
    style.configure("TLabelframe", background=c.BG, bordercolor=c.LINE,
                    lightcolor=c.LINE, darkcolor=c.LINE)
    style.configure("TLabelframe.Label", background=c.BG, foreground=c.ACCENT_DARK,
                    font=(FONT_FAMILY, 10, "bold"))
    if dark:
        style.map("TNotebook.Tab", foreground=[("selected", c.ACCENT_DARK), ("active", c.ACCENT_DARK)])
    for name, (bg, fg, border, _) in buttons.items():
        button = name + ".TButton"
        style.configure(button, background=c.SURFACE, foreground=fg, padding=(10, 4),
                        bordercolor=border, font=(FONT_FAMILY, 11, "bold"))
        style.map(button, foreground=[("disabled", c.MUTED), ("!disabled", fg)])
    beveled_elements(style, buttons)
    root._raid_themes.add(theme_name)



def control_icon(widget, name, role="Quiet"):
    """Rasterize small line icons so glyphs render consistently on Windows."""
    from PIL import Image, ImageDraw, ImageFilter, ImageTk

    root = widget.winfo_toplevel()
    cache = root.__dict__.setdefault("_raid_icons", {})
    key = name, role
    if key not in cache:
        color = {"Primary": "#142945", "Warning": "#ffdb94", "LogInfo": "#a7b5fb",
                 "LogSuccess": "#62e99a", "LogWarn": "#ecc47d",
                 "LogError": "#ff9ab3"}.get(role, "#f5f2ff")
        variants = []
        for ink in (color, "#a9b3d5"):
            image = Image.new("RGBA", (24, 24))
            draw = ImageDraw.Draw(image)

            def line(*points):
                draw.line(points, fill=ink, width=2, joint="curve")

            match name:
                case "play":
                    draw.polygon([(7, 3), (21, 12), (7, 21)], fill=ink)
                case "pause":
                    draw.rectangle((5, 3, 9, 20), fill=ink)
                    draw.rectangle((15, 3, 19, 20), fill=ink)
                case "shield":
                    line((12, 2), (21, 6), (19, 15), (12, 21), (5, 15), (3, 6), (12, 2))
                    line((8, 11), (11, 14), (16, 9))
                case "loop":
                    draw.arc((3, 3, 21, 21), 194, 338, fill=ink, width=2)
                    draw.arc((3, 3, 21, 21), 14, 158, fill=ink, width=2)
                    line((15, 8), (21, 8), (21, 3))
                    line((9, 16), (3, 16), (3, 21))
                case "camera":
                    line((2, 19), (2, 8), (7, 8), (9, 5), (15, 5), (17, 8),
                         (22, 8), (22, 19), (2, 19))
                    draw.ellipse((8, 9, 16, 17), outline=ink, width=2)
                case "window" | "monitor":
                    draw.rounded_rectangle((2, 4, 21, 18), radius=2, outline=ink, width=2)
                    if name == "window":
                        line((3, 8), (20, 8))
                        line((14, 15), (17, 15))
                    else:
                        line((12, 18), (12, 21))
                        line((7, 21), (17, 21))
                case "timer":
                    draw.ellipse((4, 6, 20, 22), outline=ink, width=2)
                    line((9, 2), (15, 2))
                    line((12, 2), (12, 6))
                    line((12, 10), (12, 15), (15, 15))
                case "cup":
                    draw.arc((14, 7, 22, 17), 267, 91, fill=ink, width=2)
                    line((4, 7), (17, 7), (16, 16), (13, 19), (8, 19), (5, 16), (4, 7))
                    line((2, 22), (21, 22))
                    line((10, 1), (11, 3))
                case "globe":
                    draw.ellipse((3, 3, 21, 21), outline=ink, width=2)
                    draw.ellipse((8, 3, 16, 21), outline=ink, width=2)
                    line((4, 12), (20, 12))
                case "save":
                    line((3, 3), (18, 3), (21, 7), (21, 21), (3, 21), (3, 3))
                    line((7, 4), (7, 9), (16, 9), (16, 4))
                    line((7, 20), (7, 13), (17, 13), (17, 20))
                case "gear":
                    draw.ellipse((5, 5, 19, 19), outline=ink, width=3)
                    draw.ellipse((9, 9, 15, 15), outline=ink, width=2)
                    line((12, 1), (12, 6))
                    line((12, 18), (12, 23))
                    line((1, 12), (6, 12))
                    line((18, 12), (23, 12))
                case "rescue":
                    draw.ellipse((2, 2, 22, 22), outline=ink, width=2)
                    draw.ellipse((7, 7, 17, 17), outline=ink, width=2)
                    for x, y, x2, y2 in ((5, 5, 8, 8), (19, 5, 16, 8), (5, 19, 8, 16), (19, 19, 16, 16)):
                        line((x, y), (x2, y2))
                case "bolt":
                    draw.polygon([(13, 2), (4, 14), (10, 14), (8, 22),
                                  (20, 10), (13, 10), (16, 2)], fill=ink)
                case "list":
                    for y in (5, 12, 19):
                        draw.ellipse((2, y-1, 5, y+2), fill=ink)
                        line((8, y), (22, y))
                case "info" | "ok" | "alert":
                    draw.ellipse((2, 2, 22, 22), outline=ink, width=2)
                    if name == "ok":
                        line((6, 12), (10, 16), (18, 8))
                    else:
                        line((12, 10), (12, 15 if name == "alert" else 17))
                        dot = 18 if name == "alert" else 7
                        draw.ellipse((11, dot-1, 13, dot+1), fill=ink)
                case _:
                    raise ValueError(f"Unknown Raid Desk icon: {name}")
            silhouette = Image.new("RGBA", image.size, "#18203d")
            silhouette.putalpha(image.getchannel("A").filter(ImageFilter.MaxFilter(3)))
            silhouette.alpha_composite(image)
            side = 19 if role == "Badge" else 17
            variants.append(ImageTk.PhotoImage(
                silhouette.resize((side, side), Image.Resampling.LANCZOS), master=root))
        cache[key] = variants
    normal, disabled = cache[key]
    return {"image": (normal, "disabled", disabled), "compound": "left"}


def stop_keycap(root):
    from PIL import Image, ImageDraw, ImageFont, ImageTk

    image = Image.new("RGBA", (30, 20))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((1, 1, 28, 18), radius=4, outline="#ffccd6", width=1)
    font = ImageFont.truetype(str(FONT_BOLD), 12) if FONT_BOLD.is_file() else None
    draw.text((15, 10), "F8", fill="#ffffff", anchor="mm", font=font)
    return ImageTk.PhotoImage(image, master=root)
