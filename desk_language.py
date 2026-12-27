"""Traditional Chinese display text. Raw settings and logs remain unchanged."""
from functools import lru_cache
import tkinter as tk
from tkinter import ttk
from opencc import OpenCC

_converter = OpenCC("s2twp")

@lru_cache(maxsize=4096)
def trad(value):
    return _converter.convert(value) if isinstance(value, str) else value


class DisplayVar(tk.StringVar):
    def __init__(self, master=None, value=None, name=None):
        super().__init__(master=master, value=trad(value), name=name)

    def set(self, value):
        # Writing an unchanged Tk variable still schedules a widget repaint.
        text = trad(value)
        if self.get() != text:
            super().set(text)


def localize_widgets(widget):
    """Translate captions only, leaving editable values and identifiers intact."""
    if isinstance(widget, ttk.Notebook):
        for tab in widget.tabs():
            widget.tab(tab, text=trad(widget.tab(tab, "text")))
    try:
        if "text" in widget.keys():
            value = widget.cget("text")
            if isinstance(value, str):
                widget.configure(text=trad(value))
    except tk.TclError:
        pass
    for child in widget.winfo_children():
        localize_widgets(child)
