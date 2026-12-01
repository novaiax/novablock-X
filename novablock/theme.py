"""Shared visual styles for the Windows interface."""
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

BG = "#F2F4F7"
PAPER = "#FFFFFF"
INK = "#17202F"
MUTED = "#536174"
PRIMARY = "#C92139"
PRIMARY_HOVER = "#A7162A"
HEADER = "#1A2334"
LINE = "#DCE2E9"
SOFT = "#E8EDF4"
POSITIVE = "#086A47"

FONT_HERO = ("Segoe UI Variable Display", 29, "bold")
FONT_LG = ("Segoe UI Variable Display", 20, "bold")
FONT_MD = ("Segoe UI Variable Text", 12)
FONT_SM = ("Segoe UI Variable Text", 10)
FONT_LABEL = ("Segoe UI Variable Text", 10, "bold")


def install_styles(root: tk.Misc) -> None:
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    for name, background, foreground, hover in (
        ("Primary", PRIMARY, PAPER, PRIMARY_HOVER),
        ("Secondary", SOFT, INK, "#D9E1EB"),
        ("Quiet", BG, INK, SOFT),
    ):
        selector = f"{name}.Nova.TButton"
        style.configure(selector, padding=(14, 8), font=FONT_LABEL,
                        background=background, foreground=foreground,
                        borderwidth=0, focuscolor=foreground)
        style.map(selector, background=[("disabled", SOFT), ("active", hover)],
                  foreground=[("disabled", MUTED)])


def button(parent, text, command, *, kind="Secondary"):
    return ttk.Button(parent, text=text, command=command, style=f"{kind}.Nova.TButton")


def brand_mark(parent: tk.Misc, *, size: int = 48, background: str = HEADER) -> tk.Label:
    location = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    mark = tk.Label(parent, background=background, borderwidth=0)
    try:
        source = tk.PhotoImage(master=parent, file=str(location / "assets" / "novablock-mark.png"))
        factor = max(1, round(source.width() / size))
        mark.image = source.subsample(factor)
        mark.config(image=mark.image)
    except tk.TclError:
        mark.config(text="NB", font=FONT_LG, fg=PRIMARY if background == PAPER else PAPER)
    return mark
