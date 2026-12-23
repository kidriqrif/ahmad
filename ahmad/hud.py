"""The look of the owner's window: Van Gogh's "The Starry Night" behind panes of smoked glass, matching ttk
styles, and the widgets the window needs (Home, a stage for one thing at a time, a sheet and a menu).

Tk, ttk and Windows' GDI+ (ahmad/gdip.py) only. Nothing here talks to core. The painting is in the public
domain (Google Art Project, from Wikimedia Commons). Nothing moves by itself. See spec/SPEC-window.md.
"""

from __future__ import annotations

import functools
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from ahmad import gdip

BG, PANEL = "#070d1c", "#0e1830"  # where there is no painting, and a surface to read on
ACCENT, BORDER = "#f6cf63", "#3a4a70"  # the yellow of the stars, and faint edges
TEXT, BRIGHT, MUTED, SELECT = "#e6e9f2", "#fffaf0", "#b4bfd6", "#26365c"
GREEN, AMBER, RED, GREY = "#86dfa8", "#ffa95c", "#ff9a96", "#b0b7c6"  # running, warning, halted, not set up
GLASS, SMOKE = "#0a1226", 0.82  # the tint of a pane and how much of it: text on it must stay readable
PAINTING = Path(__file__).with_name("starry-night.jpg")
ICON = Path(__file__).with_name("ahmad.ico")  # the moon of the painting
EDGE = 18  # between the window's edge and what is on it
LEFT = 186  # where a page starts when the menu is beside it

_text = _semi = _serif = "Segoe UI"


def setup(root: tk.Misc) -> None:
    """Pick the fonts and restyle ttk. `clam` is needed: the native Windows theme ignores table colours."""
    global _text, _semi, _serif
    have = set(tkfont.families(root))
    base = "Segoe UI"
    if base not in have:
        base = tkfont.nametofont("TkDefaultFont", root=root).actual()["family"]

    def pick(*names):
        return next((n for n in names if n in have), base)

    _text, _semi = base, pick("Segoe UI Semibold")
    _serif = pick("Sitka Display", "Cambria", "Georgia")
    st = ttk.Style(root)
    st.theme_use("clam")
    # the pages are a notebook without its tabs: the menu is drawn on the painting instead
    st.configure("Bare.TNotebook", background=BG, borderwidth=0, tabmargins=0, bordercolor=BG, lightcolor=BG,
                 darkcolor=BG)  # fmt: skip
    st.layout("Bare.TNotebook.Tab", [])
    st.layout("Bare.TNotebook", [])  # nor the frame that clam draws around a page
    edges = {"bordercolor": PANEL, "lightcolor": PANEL, "darkcolor": PANEL}
    st.configure(
        "HUD.Treeview",
        background=PANEL,
        fieldbackground=PANEL,
        foreground=TEXT,
        font=font(9),
        rowheight=tkfont.Font(root=root, font=font(9)).metrics("linespace") + 5,
        borderwidth=1,
        **edges,
    )
    st.map(
        "HUD.Treeview",
        background=[("selected", SELECT)],
        foreground=[("selected", BRIGHT)],
        **{k: [("focus", ACCENT)] for k in edges},  # a table with the keyboard focus gets an accent edge
    )
    st.configure(
        "HUD.Treeview.Heading",
        background=PANEL,
        foreground=MUTED,
        font=font(8),
        relief="flat",
        padding=(4, 3),
        **edges,
    )
    st.map("HUD.Treeview.Heading", background=[("active", SELECT)], foreground=[("active", BRIGHT)])
    st.configure(
        "HUD.Vertical.TScrollbar",
        background=BORDER,
        troughcolor=PANEL,
        gripcount=0,
        arrowsize=8,
        **{**edges, "lightcolor": BORDER, "darkcolor": BORDER},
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
    st.map("HUD.Vertical.TScrollbar", background=[("active", MUTED)])


def font(size: int, bold: bool = False, serif: bool = False) -> tuple:
    return (_serif if serif else _semi if bold else _text, size)


def fit(text: str, px: int, measure: tkfont.Font) -> str:
    """`text` as it is when it fits in `px` pixels; otherwise cut short and ended with an ellipsis, so a long
    table cell shows that it goes on instead of stopping in the middle of a letter."""
    if measure.measure(text) <= px:
        return text
    n = len(text)
    while n and measure.measure(text[:n].rstrip() + "\u2026") > px:
        n -= 1
    return text[:n].rstrip() + "\u2026"


@functools.lru_cache(maxsize=1)
def scene(w: int, h: int) -> tuple[gdip.Picture, gdip.Picture]:
    """The painting filling a w by h page, sharp and softened."""
    sharp, small, soft = (gdip.Picture(*size, BG) for size in ((w, h), (w // 24 + 1, h // 24 + 1), (w, h)))
    try:
        photo = gdip.Photo(str(PAINTING))
        scale = max(w / photo.w, h / photo.h) * 1.05  # the bare rim of the canvas stays outside
        pw, ph = photo.w * scale, photo.h * scale
        sharp.photo(photo, (w - pw) / 2, (h - ph) * 0.3, pw, ph)  # more of the sky than of the village
    except OSError:
        pass  # no painting: the plain night behind the same glass
    small.photo(sharp, -1, -1, small.w + 2, small.h + 2)  # past the edges, which would fade to the ground
    soft.photo(small, -24, -24, w + 48, h + 48)
    return sharp, soft


def piece(master, page: tuple[int, int], box: tuple | None = None, soft=False, panes=()) -> tk.PhotoImage:
    """What a page of this size shows inside `box` (x1, y1, x2, y2; all of it by default): the painting, and
    panes of glass. A widget that shows its own piece of the page cannot be told from the page."""
    x1, y1, x2, y2 = box or (0, 0, *page)
    sharp, softened = scene(*page)
    p = gdip.Picture(x2 - x1, y2 - y1, BG, x1, y1)
    p.photo(softened if soft else sharp, 0, 0, *page)
    for pane in panes:
        p.glass(softened, pane, 14, GLASS, SMOKE, 0.22)
    return tk.PhotoImage(master=master, data=p.ppm(), format="PPM")


class Panel(tk.Frame):
    """A section with, if given, a title in sentence case. Put content in `body`."""

    def __init__(self, parent, title: str = "", bg: str = PANEL):
        super().__init__(parent, bg=bg, highlightthickness=1, highlightbackground=BORDER)
        if title:
            tk.Label(self, text=title, bg=bg, fg=ACCENT, font=font(11, True)).pack(
                anchor="w", padx=10, pady=(4, 0)
            )
        self.body = tk.Frame(self, bg=bg)
        self.body.pack(fill="both", expand=True, padx=10, pady=(0, 6))


class Page(tk.Canvas):
    """A canvas that draws itself again, once, when Tk is idle after a change or a new size: `paint`."""

    def __init__(self, parent):
        super().__init__(parent, bg=BG, width=360, height=340, highlightthickness=0, bd=0)
        self.draw_id = None
        self.pictures: list[tk.PhotoImage] = []  # Tk drops a picture nobody holds
        self.bind("<Configure>", lambda _e: self.redraw_soon())
        self.bind("<Destroy>", lambda _e: self.stop())

    def redraw_soon(self) -> None:
        if not self.draw_id:
            self.draw_id = self.after_idle(self.redraw)

    def stop(self) -> None:
        if self.draw_id:
            self.after_cancel(self.draw_id)
            self.draw_id = None

    def redraw(self) -> None:
        self.draw_id = None
        self.delete("all")
        self.pictures.clear()
        self.paint(max(self.winfo_width(), 360), max(self.winfo_height(), 340))

    def ground(self, w: int, h: int, soft: bool = False, panes=()) -> None:
        """The page behind everything drawn so far."""
        self.pictures.append(piece(self, (w, h), soft=soft, panes=panes))
        self.tag_lower(self.create_image(0, 0, image=self.pictures[-1], anchor="nw"))

    def paint(self, w: int, h: int) -> None:
        raise NotImplementedError


class Sheet(Page):
    """The painting with one large pane. `body` is a frame on it, for the widgets of a page: it is packed in
    `parent` over this canvas, so the page still asks for the room its widgets need."""

    def __init__(self, parent):
        super().__init__(parent)
        self.place(relwidth=1, relheight=1)
        self.body = tk.Frame(parent, bg=PANEL)
        self.body.pack(fill="both", expand=True, padx=(LEFT + 12, EDGE + 12), pady=EDGE + 12)

    def paint(self, w: int, h: int) -> None:
        self.ground(w, h, panes=[(LEFT, EDGE, w - EDGE, h - EDGE)])


class Home(Page):
    """A greeting with what comes next, and a row of small cards with today's figures, low on the page so
    that the sky stays open. `draw` takes what to show; `on_talk` is the bar that leads to the chat."""

    def __init__(self, parent, on_talk):
        super().__init__(parent)
        # rows: (left, right). cards: (name, figure, a few words, colour of the figure)
        self.state = {"colour": GREY, "greeting": "", "words": "", "rows": [], "cards": []}
        self.on_talk = on_talk
        # once: every bind keeps its function until the window goes
        self.tag_bind("talk", "<Button-1>", lambda _e: self.on_talk())
        self.tag_bind("talk", "<Enter>", lambda _e: self.configure(cursor="hand2"))
        self.tag_bind("talk", "<Leave>", lambda _e: self.configure(cursor=""))

    def draw(self, **state) -> None:
        if any(self.state[k] != v for k, v in state.items()):  # every refresh calls this: redraw on change
            self.state.update(state)
            self.redraw_soon()

    def paint(self, w: int, h: int) -> None:
        s, left, right, bottom, gap = self.state, LEFT, w - EDGE, h - EDGE, 12
        faces = {n: tkfont.Font(root=self, font=font(n)) for n in (9, 11)}

        def text(x, y, words, size, colour, room=0, **kw):
            if room and size in faces:
                words = fit(words, room, faces[size])
            kw = {"anchor": "nw", "font": font(size), **kw}
            return self.create_text(x, y, text=words, fill=colour, **kw)

        panes, cards = [], s["cards"]
        if cards:
            wide = (right - left - gap * (len(cards) - 1)) / len(cards)
            top = bottom - 108
            for i, (name, figure, words, colour) in enumerate(cards):
                x = left + i * (wide + gap)
                panes.append((round(x), top, round(x + wide), bottom))
                text(x + 16, top + 12, name, 9, MUTED, wide - 32)
                text(x + 16, top + 30, figure, 20, colour)
                text(x + 16, top + 78, words, 9, TEXT, wide - 32)
            bottom = top - gap
        rows = s["rows"]
        tall = 104 + (14 + 28 * len(rows) if rows else 0)
        top, end = bottom - tall, left + min(round((right - left) * 0.62), 720)
        panes.append((left, top, end, bottom))
        text(left + 22, top + 14, s["greeting"], 26, BRIGHT, font=font(26, serif=True))
        dot = text(left + 22, top + 70, "\u25cf", 9, s["colour"])
        text(self.bbox(dot)[2] + 6, top + 67, s["words"], 11, TEXT, end - left - 70)
        if rows:
            self.create_line(left + 22, top + 102, end - 22, top + 102, fill=BORDER)
        for i, (what, when) in enumerate(rows):
            y = top + 112 + 28 * i
            due = text(end - 22, y, when, 11, ACCENT, anchor="ne")
            text(left + 22, y, what, 11, TEXT, self.bbox(due)[0] - left - 40)
        if right - end > 190:  # beside the greeting, where there is room
            bar = (right - 190, bottom - 46, right, bottom)
            panes.append(bar)
            text(bar[0] + 20, bar[1] + 13, "\u25cf", 9, ACCENT, tags="talk")
            text(bar[0] + 40, bar[1] + 11, "Talk to Ahmad", 11, BRIGHT, tags="talk")
            hit = self.create_rectangle(*bar, fill="", outline="", tags="talk")  # all of it takes the click
            self.tag_raise(hit)
        self.ground(w, h, panes=panes)


class Stage(Page):
    """A whole page for one thing on one pane of glass: a small line, a large one, more lines under it, and
    rows of a list. Text that is long gets smaller, and in the end is cut. `show` takes what to say; `upto`
    is how many of `lines` are out already, and the rest keep their place. `whole`: no menu beside it."""

    SCALES = (1, 0.84, 0.7, 0.58, 0.48, 0.4)

    def __init__(self, parent, whole: bool = True):
        super().__init__(parent)
        self.whole = whole
        self.shown = {
            "kicker": "", "title": "", "lines": [], "rows": [], "upto": None, "colour": BRIGHT, "note": "",
        }  # fmt: skip
        self.part = 0.0
        self.track = (0, 0, 0)  # where the line of time runs: from x, to x, at y

    def show(self, **what) -> None:
        if any(self.shown[k] != v for k, v in what.items()):
            self.shown.update(what)
            self.redraw_soon()

    def progress(self, part: float) -> None:
        """How much of its time the page has had, as a line along the foot of the pane."""
        self.part = max(0.0, min(part, 1.0))
        x1, x2, y = self.track
        self.coords("time", x1, y, x1 + (x2 - x1) * self.part, y + 3)
        self.itemconfigure("time", state="normal" if self.part else "hidden")

    def words(self, x: int, wide: int, scale: float, cut: int | None, most: int | None = None) -> int:
        """Lay everything out from the top down and return where it ends."""
        s, y = self.shown, 0

        def put(text, size, colour, gap, out=True):
            nonlocal y
            if text:
                item = self.create_text(x, y, text=text, anchor="nw", width=wide, fill=colour, tags="words")
                self.itemconfigure(item, font=font(max(9, round(size * scale)), serif=size > 20))
                y = self.bbox(item)[3] + round(gap * scale)
                if not out:  # it keeps its place; only now, because hidden text has no size
                    self.itemconfigure(item, state="hidden")

        def short(text):
            return text if cut is None or len(text) <= cut else text[:cut].rstrip() + "\u2026"

        put(short(s["kicker"]), 13, MUTED, 10)
        put(short(s["title"]), 32, s["colour"], 14)
        for i, line in enumerate(s["lines"][:most]):
            put(short(line), 16, TEXT, 8, out=s["upto"] is None or i < s["upto"])
        face, tall = font(max(9, round(13 * scale))), round(42 * scale)
        measure = tkfont.Font(root=self, font=face)
        for left, right, colour in s["rows"]:
            self.create_line(x, y, x + wide, y, fill=BORDER, tags="words")
            end = self.create_text(x + wide, y + tall // 2, text=right, anchor="e", fill=colour, font=face,
                                   tags="words")  # fmt: skip
            room = self.bbox(end)[0] - x - 16
            self.create_text(x, y + tall // 2, text=fit(left, room, measure), anchor="w", fill=BRIGHT,
                             font=face, tags="words")  # fmt: skip
            y += tall
        return y

    def paint(self, w: int, h: int) -> None:
        left = 0 if self.whole else LEFT - EDGE
        pad = 36 if w > 700 else 14
        wide = min(w - left - 2 * (EDGE + pad), 760)
        x = left + (w - left - wide) // 2
        room, cut = int(h * 0.62), None
        for scale in self.SCALES:
            self.delete("words")
            if (tall := self.words(x, wide, scale, cut)) <= room:
                break
        longest = max(map(len, (self.shown["title"], *self.shown["lines"])))
        while tall > room and longest > 40:  # the whole text is in the chat as well
            cut = longest = longest * 4 // 5
            self.delete("words")
            tall = self.words(x, wide, scale, cut)
        most = len(self.shown["lines"])
        while tall > room and most > 1:  # many short lines: the last ones are only in the chat
            most = most * 4 // 5
            self.delete("words")
            tall = self.words(x, wide, scale, cut, most)
        top = (h - tall) // 2
        self.move("words", 0, top)
        panes = [(x - pad, top - 28, x + wide + pad, top + tall + 34)]
        if self.shown["note"]:
            note = self.create_text(w // 2 + 8, h - 52, text=self.shown["note"], fill=BRIGHT, font=font(11))
            x1, y1, x2, y2 = self.bbox(note)
            self.create_text(x1 - 12, h - 52, text="\u25cf", fill=ACCENT, font=font(9))
            panes.append((x1 - 36, y1 - 10, x2 + 20, y2 + 10))
        self.track = (x, x + wide, top + tall + 14)
        self.create_rectangle(0, 0, 0, 0, fill=ACCENT, outline="", tags="time")
        self.progress(self.part)
        self.ground(w, h, soft=self.whole, panes=panes)


class Menu(tk.Canvas):
    """The pages, on a pane down the left side: a piece of the page it lies on. A click picks one; with the
    keyboard, Up and Down move and Return picks."""

    WIDE, TOP, STEP = LEFT - 12 - EDGE, 62, 34

    def __init__(self, parent, name: str, on_pick):
        super().__init__(parent, bg=BG, width=self.WIDE, highlightthickness=0, bd=0, takefocus=True)
        self.name, self.on_pick = name, on_pick
        self.items: list[tuple[str, str]] = []  # (key, label)
        self.last = ("", "")  # the item at the foot
        self.chosen, self.at = "", 0  # the page that is showing, and where the keyboard is
        self.picture = None
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Button-1>", self.click)
        self.bind("<Motion>", lambda e: self.configure(cursor="hand2" if self.under(e.y) else ""))
        self.bind("<Up>", lambda _e: self.move_to(self.at - 1))
        self.bind("<Down>", lambda _e: self.move_to(self.at + 1))
        self.bind("<Return>", lambda _e: self.on_pick([*self.items, self.last][self.at][0]))
        for event in ("<FocusIn>", "<FocusOut>"):
            self.bind(event, lambda _e: self.redraw())

    def show(self, items: list, last: tuple, chosen: str) -> None:
        if (items, last, chosen) != (self.items, self.last, self.chosen):
            self.items, self.last, self.chosen = items, last, chosen
            keys = [key for key, _ in items]
            self.at = keys.index(chosen) if chosen in keys else min(self.at, len(items))
            self.redraw()

    def spots(self) -> list[tuple[int, str, str]]:
        """(top, key, label) of each item."""
        spots = [(self.TOP + i * self.STEP, *item) for i, item in enumerate(self.items)]
        return [*spots, (max(self.winfo_height() - self.STEP - 12, 0), *self.last)]

    def under(self, y: int) -> str:
        return next((key for top, key, _ in self.spots() if top <= y < top + self.STEP), "")

    def click(self, event) -> None:
        if key := self.under(event.y):
            self.on_pick(key)

    def move_to(self, at: int) -> None:
        self.at = max(0, min(at, len(self.items)))
        self.redraw()

    def redraw(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if h < 2 * self.STEP:  # not laid out yet
            return
        self.delete("all")
        box = (EDGE, EDGE, EDGE + w, EDGE + h)
        self.picture = piece(self, (self.master.winfo_width(), self.master.winfo_height()), box, panes=[box])
        self.create_image(0, 0, image=self.picture, anchor="nw")
        self.create_text(18, 16, text=self.name, anchor="nw", fill=BRIGHT, font=font(17, serif=True))
        focused = self.focus_get() is self
        for i, (top, key, label) in enumerate(self.spots()):
            on, here = key == self.chosen, focused and i == self.at
            if on or here:
                self.create_rectangle(8, top, w - 9, top + self.STEP - 4, fill=SELECT if on else "",
                                      outline=ACCENT if here else SELECT)  # fmt: skip
            self.create_text(18, top + self.STEP // 2 - 2, text=label, anchor="w", font=font(11),
                             fill=ACCENT if on else TEXT)  # fmt: skip
