"""The look of the owner's window: a dark navy and cyan palette, the ttk styles that apply it, and the two
small widgets the window needs (a bordered panel and a thin bar).

Tk and ttk from the standard library only. Nothing here talks to core, so it holds colours, fonts and shapes
and no data. No image files are shipped and nothing moves. See spec/SPEC-window.md.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

BG, PANEL, ZEBRA = "#05080f", "#08121d", "#0b1a29"  # window, panel fill, every second table row
CYAN, MID, BORDER = "#00d8ff", "#2aa7c4", "#0b4a5c"  # bright numerals and headings, panel titles, thin lines
TEXT, BRIGHT, MUTED, SELECT = "#cfefff", "#eafcff", "#5f8e9c", "#0a2836"
GREEN, AMBER, RED, GREY = "#19e68c", "#ffb02e", "#ff4d5e", "#8296a0"  # running, warning, halted, not set up

_family = "Consolas"


def setup(root: tk.Misc) -> None:
    """Pick the HUD font and restyle ttk. `clam` is needed: the native Windows theme ignores table colours."""
    global _family
    _family = "Consolas"
    if _family not in tkfont.families(root):
        _family = tkfont.nametofont("TkFixedFont", root=root).actual()["family"]
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure("HUD.TNotebook", background=BG, borderwidth=0, tabmargins=(10, 8, 0, 0))
    st.configure("HUD.TNotebook", bordercolor=BG, lightcolor=BG, darkcolor=BG)  # clam edges the pages
    st.configure(
        "HUD.TNotebook.Tab",
        background=BG,
        foreground=MUTED,
        font=font(10, True),
        padding=(18, 6),
        bordercolor=BG,
        lightcolor=BG,
        darkcolor=BG,
        focuscolor=CYAN,  # the dotted ring when the tabs have the keyboard focus
    )
    st.map(
        "HUD.TNotebook.Tab",
        background=[("selected", PANEL)],
        foreground=[("selected", CYAN)],
        bordercolor=[("selected", BORDER)],
        lightcolor=[("selected", BORDER)],
        darkcolor=[("selected", BORDER)],
    )
    st.configure(
        "HUD.Treeview",
        background=PANEL,
        fieldbackground=PANEL,
        foreground=TEXT,
        font=font(9),
        rowheight=22,
        borderwidth=1,
        bordercolor=PANEL,
        lightcolor=PANEL,
        darkcolor=PANEL,
    )
    st.map(
        "HUD.Treeview",
        background=[("selected", SELECT)],
        foreground=[("selected", BRIGHT)],
        bordercolor=[("focus", CYAN)],  # a table with the keyboard focus gets a cyan edge
        lightcolor=[("focus", CYAN)],
        darkcolor=[("focus", CYAN)],
    )
    st.configure(
        "HUD.Treeview.Heading",
        background=BG,
        foreground=CYAN,
        font=font(8, True),
        relief="flat",
        borderwidth=1,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
    )
    st.map("HUD.Treeview.Heading", background=[("active", ZEBRA)], foreground=[("active", BRIGHT)])
    st.configure(
        "HUD.Vertical.TScrollbar",
        background=BORDER,
        troughcolor=PANEL,
        bordercolor=PANEL,
        lightcolor=BORDER,
        darkcolor=BORDER,
        gripcount=0,
        arrowsize=10,
    )
    st.layout(  # a bare thumb in a trough: no arrow buttons
        "HUD.Vertical.TScrollbar",
        [
            (
                "Vertical.Scrollbar.trough",
                {"sticky": "ns", "children": [("Vertical.Scrollbar.thumb", {"expand": "1"})]},
            )
        ],
    )
    st.map("HUD.Vertical.TScrollbar", background=[("active", MID)])


def font(size: int, bold: bool = False) -> tuple:
    return (_family, size, "bold") if bold else (_family, size)


def share(today: int, cap: int) -> float:
    """How much of a daily `cap` is used, from 0 to 1: nothing with no cap, never more than the whole."""
    return min(max(today, 0) / cap, 1.0) if cap > 0 else 0.0


def fit(text: str, px: int, measure: tkfont.Font) -> str:
    """`text` as it is when it fits in `px` pixels; otherwise cut short and ended with an ellipsis, so a long
    table cell shows that it goes on instead of stopping in the middle of a letter."""
    if measure.measure(text) <= px:
        return text
    n = len(text)
    while n and measure.measure(text[:n].rstrip() + "\u2026") > px:
        n -= 1
    return text[:n].rstrip() + "\u2026"


class Panel(tk.Frame):
    """A dark panel with a plain 1 px border and, if given, a small capital title. Put content in `body`."""

    def __init__(self, parent, title: str = ""):
        super().__init__(parent, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        if title:
            tk.Label(self, text=title.upper(), bg=PANEL, fg=MID, font=font(8, True)).pack(
                anchor="w", padx=12, pady=(8, 0)
            )
        self.body = tk.Frame(self, bg=PANEL)
        self.body.pack(fill="both", expand=True, padx=12, pady=(6, 10))


class Bar(tk.Frame):
    """A thin bar filled to a share of its width, cyan, or amber once the whole cap is used."""

    def __init__(self, parent):
        super().__init__(parent, bg=BORDER, width=1, height=4)
        self.inner = tk.Frame(self, bg=CYAN)
        self.fraction = 0.0

    def set(self, today: int, cap: int) -> None:
        self.fraction = share(today, cap)
        self.inner.configure(bg=AMBER if cap > 0 and today >= cap else CYAN)
        self.draw()

    def clear(self) -> None:
        self.fraction = 0.0
        self.draw()

    def draw(self) -> None:
        if self.fraction:
            self.inner.place(x=0, y=0, relheight=1, relwidth=self.fraction)
        else:
            self.inner.place_forget()
