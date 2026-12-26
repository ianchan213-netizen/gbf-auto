"""Shared colors and widget styles for Raid Desk."""


class Palette:
    BG = "#e8edf3"
    SURFACE = "#ffffff"
    INK = "#253447"
    MUTED = "#53667c"
    LINE = "#c5d1de"
    HEADER = "#dfe7f0"
    HEADER_TEXT = "#253447"
    HEADER_MUTED = "#53667c"
    ACCENT = "#0878e8"
    ACCENT_DARK = "#0864c4"
    ACCENT_HOVER = "#0864c4"
    ACCENT_SOFT = "#dceafb"
    SECONDARY = "#385573"
    SECONDARY_SOFT = "#e1e8f0"
    WARNING = "#f8e8ca"
    WARNING_TEXT = "#70490e"
    DANGER = "#b53638"
    DANGER_DARK = "#922a2d"
    HOVER = "#d0deec"
    WHITE = "#ffffff"
    BORDER = "#aabacc"
    SUCCESS = "#dcefe4"
    SUCCESS_TEXT = "#236647"
    DANGER_SOFT = "#fae3e1"
    DANGER_BORDER = "#d18e87"
    DANGER_TEXT = "#922a2d"
    WARNING_BORDER = "#cfb480"
    WARNING_HOVER = "#f0d9ad"


LIGHT = {k: v for k, v in vars(Palette).items() if k.isupper()}
DARK = dict(
    BG="#171c24", SURFACE="#222a35", INK="#e8edf5", MUTED="#a7b5c7",
    LINE="#394657", HEADER="#202936", HEADER_TEXT="#e8edf5", HEADER_MUTED="#a7b5c7",
    ACCENT="#2585e8", ACCENT_DARK="#83baff", ACCENT_HOVER="#1c6fc4", ACCENT_SOFT="#263c56",
    SECONDARY="#385573", SECONDARY_SOFT="#303c4b", WARNING="#463a27",
    WARNING_TEXT="#f2ce91", DANGER="#b53638", DANGER_DARK="#922a2d",
    HOVER="#35465a", WHITE="#ffffff", BORDER="#506178", SUCCESS="#213d35",
    SUCCESS_TEXT="#91d9b1", DANGER_SOFT="#44292e", DANGER_BORDER="#98565c",
    DANGER_TEXT="#ffaaa6", WARNING_BORDER="#79623e", WARNING_HOVER="#58472e",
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


def load_mode():
    import json
    try:
        return "dark" if json.loads(appearance_path().read_text(encoding="utf8")).get("mode") == "dark" else "light"
    except (OSError, ValueError, AttributeError):
        return "light"


def save_mode(mode):
    import json
    import os
    import tempfile
    path = appearance_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump({"mode": mode}, f)
        os.replace(tmp, path)
    finally:
        from pathlib import Path
        Path(tmp).unlink(missing_ok=True)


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


FONT_FAMILY = "Microsoft JhengHei UI"


def rounded_elements(style):
    """Create scalable, rounded ttk surfaces with consistent borders."""
    from PIL import Image, ImageDraw, ImageTk
    c = Palette
    images = []
    def tile(fill, outline, inset=2):
        im = Image.new("RGBA", (40, 36))
        draw = ImageDraw.Draw(im)
        draw.rounded_rectangle((inset, 1, 39-inset, 34), radius=9,
                               fill=fill, outline=outline, width=2)
        photo = ImageTk.PhotoImage(im)
        images.append(photo)
        return photo
    normal = tile(c.SECONDARY_SOFT, c.BORDER)
    selected = tile(c.SURFACE, c.ACCENT)
    hover = tile(c.ACCENT_SOFT, c.BORDER)
    style.element_create("Raid.Tab", "image", normal, ("selected", selected),
                         ("active", hover), border=12, sticky="nsew")
    style.layout("TNotebook.Tab", [("Raid.Tab", {"sticky": "nsew", "children": [
        ("Notebook.padding", {"sticky": "nsew", "children": [
            ("Notebook.label", {"sticky": "nsew"})]})]})])
    for name, fill, border, active in (
        ("Primary", c.ACCENT, c.ACCENT_HOVER, c.ACCENT_HOVER),
        ("Secondary", c.SECONDARY, c.SECONDARY, "#29445f"),
        ("Quiet", c.SECONDARY_SOFT, c.BORDER, c.HOVER),
        ("Warning", c.WARNING, c.WARNING_BORDER, c.WARNING_HOVER),
        ("Danger", c.DANGER_SOFT, c.DANGER_BORDER, c.DANGER_SOFT),
    ):
        base = tile(fill, border)
        hot = tile(active, border)
        disabled = tile(c.SECONDARY_SOFT, c.LINE)
        element = "Raid." + name
        style.element_create(element, "image", base, ("disabled", disabled),
                             ("pressed", hot), ("active", hot), border=12, sticky="nsew")
        style.layout(name + ".TButton", [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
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

    for name, bg, fg, hover in (
        ("Primary", c.ACCENT, c.WHITE, c.ACCENT_DARK),
        ("Secondary", c.SECONDARY, c.WHITE, c.HEADER),
        ("Quiet", c.SECONDARY_SOFT, c.INK, c.HOVER),
        ("Warning", c.WARNING, c.WARNING_TEXT, "#f0d9ad"),
        ("Danger", c.DANGER, c.WHITE, c.DANGER_DARK),
    ):
        button = name + ".TButton"
        style.configure(button, background=bg, foreground=fg, padding=(10, 4),
                        bordercolor=bg, font=(FONT_FAMILY, 11, "bold"))
        style.map(button, foreground=[("disabled", c.MUTED), ("!disabled", fg)])
    style.configure("Warning.TButton", foreground=c.WARNING_TEXT)
    style.map("Warning.TButton", foreground=[("disabled", c.MUTED), ("!disabled", c.WARNING_TEXT)])
    style.configure("Danger.TButton", foreground=c.DANGER_TEXT)
    style.map("Danger.TButton", foreground=[("disabled", c.MUTED), ("!disabled", c.DANGER_TEXT)])
    rounded_elements(style)
    root._raid_themes.add(theme_name)
