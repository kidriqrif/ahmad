"""The small pill at the top of the screen, for what the owner should see while Ahmad's window is not in
front: a reminder that came, a running timer, or that he is working the laptop. It never takes the keyboard
focus, and has no title, so Ahmad's hands do not see it as a window. See spec/SPEC-window.md."""

from __future__ import annotations

import ctypes
import functools
import re
import tkinter as tk
from datetime import UTC, datetime
from tkinter import font as tkfont

from ahmad import gdip, hud
from ahmad.hud import px

SOON = 600  # seconds before a reminder is due that it shows; a timer shows for as long as it runs
KEY = "#0a1227"  # cut out around the pill by Windows; almost the glass itself, so the round edge has no rim
WIDE, LINE, TOP = 420, 44, 10  # its width, its height with one line of text, and its place below the top edge
WORKING = "Working on your laptop"


def covered() -> bool:
    """A full-screen game, video or presentation has the screen. A window on top could throw a game out."""
    state = ctypes.c_int()
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return state.value in (2, 3, 4)  # a full-screen program, a full-screen game, a presentation


def candidates(alerts: list[str], data: dict | None, at: datetime) -> list[tuple[str, str, str]]:
    """What the pill could show, most important first: (a name for it, the text, what
    stands beside it, such as the time left)."""
    found = []
    if alerts:
        found.append(("alert", alerts[-1], f"+{len(alerts) - 1}" if len(alerts) > 1 else ""))
    if data and data["core"].get("working"):
        found.append(("work", WORKING, ""))
    for r in data["reminders"] if data else ():
        left = int((datetime.fromisoformat(r["due"]) - at).total_seconds())
        timer = re.fullmatch(r"Your (.+ timer) is done\.", r["text"])
        if left > 0 and (timer or left <= SOON):
            m, s = divmod(left, 60)
            clock = f"{m // 60}:{m % 60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"
            found.append((r["due"] + r["text"], timer[1].capitalize() if timer else r["text"], clock))
    return found


@functools.lru_cache(maxsize=2)
def _art(h: int) -> bytes:
    """The pill itself: smoked glass over a strip of the painting, and the moon."""
    w = px(WIDE)
    p = gdip.Picture(w, h, KEY)
    p.glass(hud.scene.__wrapped__(w, h)[1], (0, 0, w, h), px(LINE) / 2, hud.GLASS, hud.SMOKE, 0.3)
    try:
        p.photo(gdip.Photo(str(hud.ICON)), px(12), px(10), px(24), px(24))
    except OSError:
        pass
    return p.ppm()


def _wrap(text: str, room: int, measure: tkfont.Font) -> list[str]:
    """`text` on one line, or on two with the second cut short; the window has it whole."""
    if measure.measure(text) <= room:
        return [text]
    n = len(text)
    while measure.measure(text[:n]) > room:
        n -= 1
    n = text.rfind(" ", 0, n + 1) if " " in text[: n + 1] else n
    return [text[:n], hud.fit(text[n:].strip(), room, measure)]


class Pill:
    def __init__(self, root: tk.Misc, on_open):
        self.on_open = on_open  # called with the name of what the owner clicked
        self.alerts: list[str] = []  # came while the window was not in front, and not seen yet
        self.away: set[str] = set()  # what the owner put away with the cross
        self.shown: tuple[str, str, str] | None = None
        self.top = tk.Toplevel(root, bg=KEY)
        self.top.withdraw()
        self.top.title("")
        self.top.overrideredirect(True)  # no frame and no taskbar button; Tk shows it without activating it
        self.top.attributes("-topmost", True, "-transparentcolor", KEY)
        self.top.update_idletasks()
        window = ctypes.windll.user32.GetAncestor(self.top.winfo_id(), 2)
        style = ctypes.windll.user32.GetWindowLongW(window, -20)
        ctypes.windll.user32.SetWindowLongW(
            window, -20, style | 0x08000000
        )  # a click does not take the focus
        self.c = tk.Canvas(
            self.top, width=px(WIDE), height=px(LINE), bg=KEY, highlightthickness=0, cursor="hand2"
        )
        self.c.pack()
        self.c.bind("<Button-1>", self._click)
        self.c.bind("<Double-Button-1>", lambda _e: None)  # the second press must not reach the next thing

    def _click(self, event) -> None:
        if self.shown is None:  # it went away under the pointer
            return
        name = self.shown[0]
        if event.x < px(WIDE - LINE):
            self.alerts.clear()  # the window has them all
            self.on_open(name)
        elif name == "alert":
            self.alerts.remove(self.shown[1])  # the one before it is next
        else:
            self.away.add(name)

    def update(self, data: dict | None, in_front: bool) -> None:
        """Show the most important thing that was not put away, or nothing while the window is in front."""
        if in_front:
            self.alerts.clear()  # the window has them all
        found = candidates(self.alerts, data, datetime.now(UTC))
        if data and not data["core"].get("working"):  # that job is over: the next one may show
            self.away.discard("work")
        new = next((x for x in found if x[0] not in self.away), None)
        if new and (in_front or covered()):
            new = None  # what came meanwhile is kept, and shows when the screen is free again
        if new == self.shown:
            return
        same = new and self.shown and new[:2] == self.shown[:2]
        self.shown = new
        if same:  # only the clock moved on
            self.c.itemconfigure("extra", text=new[2])
        elif new:
            self._draw(*new)
            self.top.deiconify()
            self.top.lift()
        else:
            self.top.withdraw()

    def _draw(self, _name: str, text: str, extra: str) -> None:
        c, body, bold = self.c, hud.font(11), hud.font(11, bold=True)
        wide, right, left = px(WIDE), px(WIDE - LINE), px(48)
        beside = tkfont.Font(root=c, font=bold).measure(extra) + px(14) if extra else 0
        lines = _wrap(" ".join(text[:300].split()), right - left - beside, tkfont.Font(root=c, font=body))
        h = px(LINE + (len(lines) - 1) * 22)
        self.art = tk.PhotoImage(master=c, data=_art(h), format="PPM")
        c.delete("all")
        c.configure(height=h)
        c.create_image(0, 0, image=self.art, anchor="nw")
        c.create_text(left, h / 2, text="\n".join(lines), font=body, fill=hud.TEXT, anchor="w")
        c.create_text(right, h / 2, text=extra, font=bold, fill=hud.ACCENT, anchor="e", tags="extra")
        c.create_text(px(WIDE - LINE / 2), px(LINE / 2), text="\u2715", font=body, fill=hud.MUTED)
        self.top.geometry(f"{wide}x{h}+{(self.top.winfo_screenwidth() - wide) // 2}+{px(TOP)}")
