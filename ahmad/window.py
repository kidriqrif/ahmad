"""`ahmad-window`: the owner's chat window. Type to Ahmad, read the answers, and see reminders arrive.
A second tab, Dashboard, shows core's live status, read-only. It runs as the owner and talks to core only
through the pipe, like the voice frontend. See spec/SPEC-window.md."""

from __future__ import annotations

import asyncio
import queue
import sys
import threading
import tkinter as tk
import traceback
import webbrowser
from datetime import date, datetime
from tkinter import font as tkfont
from tkinter import scrolledtext, ttk

from ahmad.core.logfile import log_to
from ahmad.voice.client import CoreClient

RETRY = 5  # seconds between tries to reach core, which may start after the window does
MAX_TEXT = 2000  # core cuts a line off here (server.py), so a longer one is refused instead of half-sent
TITLE = "Ahmad"
DASH_EVERY = 5  # seconds between dashboard refreshes, while the Dashboard tab is showing
GREEN, RED, GREY = "#2e7d32", "#c62828", "#757b84"  # running, halted, not reachable (or not set up)
NOT_UNDERSTOOD = "Dashboard data not understood"  # core answered, but with a shape the window cannot draw
DOT = "\u25cf"
PAD = 10
LINKS = (
    ("telegram", "Telegram"),
    ("calendar", "Calendar"),
    ("youtube", "YouTube"),
    ("ringer", "Ringer"),
    ("nvidia", "NVIDIA"),
)


def clip(text, n: int = 80) -> str:
    """One line of at most n characters, for a label or a table cell."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "\u2026"


def fmt_uptime(seconds: int) -> str:
    """'up 3h 12m'; days once it is over a day."""
    d, rest = divmod(max(int(seconds), 0) // 60, 1440)
    h, m = divmod(rest, 60)
    return f"up {d}d {h}h" if d else f"up {h}h {m}m" if h else f"up {m}m"


def fmt_age(seconds: int | None) -> str:
    """How long something has waited: '4 min', '2h 5m', '3d 1h'. '-' when nothing waits."""
    if seconds is None:
        return "-"
    d, rest = divmod(max(int(seconds), 0) // 60, 1440)
    h, m = divmod(rest, 60)
    if d:
        return f"{d}d {h}h"
    return f"{h}h {m}m" if h else f"{m} min" if m else "under 1 min"


def local_today() -> date:
    return date.today()


def local_when(iso, today: date | None = None) -> str:
    """An ISO time in the owner's timezone: 'HH:MM' on today, '21 Dec 09:30' on any other day. The raw text
    if it does not parse."""
    try:
        t = datetime.fromisoformat(iso).astimezone()
        return t.strftime("%H:%M" if t.date() == (today or local_today()) else "%d %b %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):  # a bad time must not blank the dashboard
        return clip(iso or "-", 16)


def fmt_posts(posts: dict | None) -> str:
    """One line per crossposting platform the owner switched on; empty text when there are none."""
    return "\n".join(
        f"{name.capitalize()}: " + ", ".join(f"{p.get(k, 0)} {k}" for k in ("posted", "waiting", "failed"))
        for name, p in (posts or {}).items()
    )


def status_of(data: dict | None) -> tuple[str, str]:
    """The dot colour and the words for the header. None means core did not answer."""
    if data is None:
        return GREY, "Core not reachable"
    if data["core"]["halted"]:
        return RED, "Halted: 'stop everything' was used"
    return GREEN, "Running"


class Dashboard:
    """The read-only status tab. Main thread only: `fill` takes the dict core sent, or None when core did
    not answer (odd: core did answer, but the window could not draw it). It has no buttons; the one click
    is a double click on a video that opens its link."""

    def __init__(self, parent: ttk.Frame):
        family = tkfont.nametofont("TkDefaultFont", root=parent).actual()["family"]
        style = ttk.Style(parent)
        style.configure("Dash.TLabel", font=(family, 11))
        style.configure("DashBold.TLabel", font=(family, 11, "bold"))
        style.configure("DashBig.TLabel", font=(family, 20, "bold"))
        style.configure("Card.TLabelframe", padding=PAD)
        style.configure("Card.TLabelframe.Label", font=(family, 11, "bold"))
        style.configure("Dash.Treeview", font=(family, 11), rowheight=22)
        style.configure("Dash.Treeview.Heading", font=(family, 11, "bold"))
        self.links: dict[str, str] = {}  # video row -> link, opened on a double click
        head = ttk.Frame(parent, padding=PAD)
        head.pack(fill="x")
        self.dot = ttk.Label(head, text=DOT, font=(family, 24))
        self.dot.pack(side="left")
        self.status = ttk.Label(head, style="DashBig.TLabel")
        self.status.pack(side="left", padx=PAD)
        self.uptime = ttk.Label(head, style="Dash.TLabel")
        self.uptime.pack(side="left", padx=PAD)
        self.chips = {}
        for key, name in reversed(LINKS):
            self.chips[key] = ttk.Label(head, text=name, foreground="white", padding=(8, 3))
            self.chips[key].pack(side="right", padx=3)
        grid = ttk.Frame(parent, padding=(PAD, 0))
        grid.pack(fill="both", expand=True)
        grid.columnconfigure((0, 1), weight=1, uniform="cards")
        self.v = {}  # value labels, by their caption
        self.card(grid, "Approvals", 0, 0, ("Waiting", "Urgent", "Oldest waiting"))
        reminders = self.card(grid, "Reminders", 0, 1)
        self.reminders = ttk.Label(reminders, style="Dash.TLabel", justify="left", wraplength=420)
        self.reminders.pack(anchor="w")
        videos = self.card(grid, "Videos", 1, 0, ("Privacy", "Uploaded today", "Counts"))
        self.posts = ttk.Label(videos, style="Dash.TLabel", justify="left")  # shown only when there are any
        self.videos = self.table(videos, ("id", "state", "title", "when"), (40, 90, 220, 100), 6)
        self.videos.bind("<Double-1>", self.open_link)
        activity = self.card(grid, "Activity, last 24 h", 1, 1, ("Total", "Refused", "Failed"), across=True)
        self.activity = self.table(activity, ("time", "who", "kind", "decision"), (100, 90, 190, 90), 12)
        self.fill(None)

    def card(self, grid, title, row, col, captions=(), across=False) -> ttk.LabelFrame:
        """A titled box in the grid, with one caption and value label per name in `captions`, one under
        the other or (across) side by side on one line."""
        box = ttk.LabelFrame(grid, text=title, style="Card.TLabelframe")
        box.grid(row=row, column=col, sticky="nsew", padx=PAD // 2, pady=PAD // 2)
        grid.rowconfigure(row, weight=1)
        lines = ttk.Frame(box)
        lines.pack(fill="x")
        for i, caption in enumerate(captions):
            r, c = (0, 2 * i) if across else (i, 0)
            ttk.Label(lines, text=caption, style="Dash.TLabel").grid(
                row=r, column=c, sticky="w", padx=(0, PAD)
            )
            self.v[caption] = ttk.Label(lines, style="DashBold.TLabel")
            self.v[caption].grid(row=r, column=c + 1, sticky="w", padx=(0, 3 * PAD if across else 0))
        return box

    @staticmethod
    def table(box, columns, widths, height) -> ttk.Treeview:
        tree = ttk.Treeview(
            box, columns=columns, show="headings", height=height, style="Dash.Treeview", selectmode="browse"
        )
        for i, (name, width) in enumerate(zip(columns, widths, strict=True)):
            tree.heading(name, text=name.capitalize(), anchor="w")
            tree.column(name, width=width, anchor="w", stretch=i == 2)
        tree.pack(fill="both", expand=True, pady=(PAD, 0))
        return tree

    def open_link(self, event) -> None:
        link = self.links.get(self.videos.identify_row(event.y), "")
        if link.startswith("https://"):  # core builds these, but only ever open a secure web address
            webbrowser.open(link)

    def fill(self, data: dict | None, odd: bool = False) -> None:
        colour, words = status_of(data)
        self.dot.configure(foreground=colour)
        self.status.configure(text=NOT_UNDERSTOOD if odd else words)
        links = data["links"] if data else {}
        for key, chip in self.chips.items():
            chip.configure(background=GREEN if links.get(key) else GREY)
        self.links.clear()
        for tree in (self.videos, self.activity):
            tree.delete(*tree.get_children())
        if data is None:  # nothing known: show blanks, not the last numbers as if they were live
            self.uptime.configure(text="")
            self.reminders.configure(text="-")
            self.posts.pack_forget()
            for label in self.v.values():
                label.configure(text="-")
            return
        self.uptime.configure(text=fmt_uptime(data["core"]["uptime_s"]))
        ap, vd, act = data["approvals"], data["videos"], data["activity"]
        self.v["Waiting"].configure(text=str(ap["waiting"]))
        self.v["Urgent"].configure(text=str(ap["urgent"]))
        self.v["Oldest waiting"].configure(text=fmt_age(ap["oldest_s"]))
        self.reminders.configure(
            text="\n".join(f"{local_when(r['due'])}  {clip(r['text'])}" for r in data["reminders"])
            or "Nothing scheduled"
        )
        self.v["Privacy"].configure(text=clip(vd["privacy"]) if vd["configured"] else "YouTube not set up")
        self.v["Uploaded today"].configure(text=f"{vd['today']} of {vd['cap']}")
        self.v["Counts"].configure(text=", ".join(f"{k} {n}" for k, n in vd["counts"].items()))
        if posts := fmt_posts(vd.get("posts")):  # an older core sends none
            self.posts.configure(text=posts)
            self.posts.pack(anchor="w", pady=(PAD, 0), before=self.videos)
        else:
            self.posts.pack_forget()
        for v in vd.get("recent", []):
            row = self.videos.insert(
                "", "end", values=(v["id"], clip(v["state"]), clip(v["title"]), local_when(v["at"]))
            )
            self.links[row] = v.get("link", "")
        self.v["Total"].configure(text=str(act["day"]["total"]))
        self.v["Refused"].configure(text=str(act["day"]["refused"]))
        self.v["Failed"].configure(text=str(act["day"]["failed"]))
        for a in act.get("recent", []):
            values = (local_when(a["ts"]), clip(a["actor"]), clip(a["kind"]), clip(a["decision"]))
            self.activity.insert("", "end", values=values)


class Chat:
    """The Tk widgets live on the main thread; the pipe client lives on its own asyncio loop in a second
    thread. They meet in `inbox` (loop to window) and `run_coroutine_threadsafe` (window to loop)."""

    def __init__(self, root: tk.Tk, core: CoreClient | None = None):
        self.root, self.core = root, core or CoreClient()
        # (kind, text), or ("dash", the dashboard dict, or None when core did not answer)
        self.inbox: queue.Queue[tuple[str, str | dict | None]] = queue.Queue()
        # a voice turn is shown here as it happens: what was heard, then what Ahmad said
        self.core.on_heard = lambda who, text: self.inbox.put(("say" if who == "ahmad" else "heard", text))
        root.title(TITLE)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True)
        chat_tab, self.dash_tab = ttk.Frame(self.tabs), ttk.Frame(self.tabs)
        self.tabs.add(chat_tab, text="Chat")
        self.tabs.add(self.dash_tab, text="Dashboard")
        self.log = scrolledtext.ScrolledText(chat_tab, state="disabled", wrap="word", width=80, height=24)
        self.log.pack(fill="both", expand=True)
        self.entry = tk.Entry(chat_tab)
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", self.on_enter)
        self.entry.focus_set()
        self.dash = Dashboard(self.dash_tab)
        self.dash_asked, self.closed = False, False  # one dashboard request at a time
        self.traced = False  # a dashboard traceback is printed once per run, not on every refresh
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.watcher = asyncio.run_coroutine_threadsafe(self.watch(), self.loop)
        self.tabs.bind("<<NotebookTabChanged>>", self.on_tab)
        root.after(100, self.pump)
        root.after(round(DASH_EVERY * 1000), self.dash_tick)

    def close(self) -> None:
        self.closed = True  # stops the dashboard timer
        self.watcher.cancel()
        asyncio.run_coroutine_threadsafe(self.core.close(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)

    def on_enter(self, _event=None) -> None:
        text = self.entry.get().strip()
        if len(text) > MAX_TEXT:
            self.show("note", f"That is {len(text)} characters; the limit is {MAX_TEXT}. Shorten it.")
            return  # the draft stays in the entry
        if text:
            self.entry.delete(0, "end")
            self.show("you", text)
            asyncio.run_coroutine_threadsafe(self.ask(text), self.loop)

    def show(self, who: str, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{who}: {text}\n")
        self.log.configure(state="disabled")
        self.log.see("end")

    def pump(self) -> None:
        """Move what the loop thread queued into the window. An alert also brings the window forward."""
        while True:
            try:
                kind, text = self.inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "dash":
                self.show_dash(text)
                continue
            self.show({"say": "ahmad", "alert": "ahmad", "heard": "you (voice)"}.get(kind, "note"), text)
            if kind == "alert":
                self.tabs.select(0)  # the text went to the Chat tab, so show that tab, not the Dashboard
                self.summon()
        self.root.after(100, self.pump)

    def on_tab(self, _event=None) -> None:
        """The chat tab keeps the typing focus; the dashboard tab refreshes as soon as it is shown."""
        if self.tabs.select() == str(self.dash_tab):
            self.refresh_dash()
        else:
            self.entry.focus_set()

    def dash_tick(self) -> None:
        if self.closed:
            return
        if self.tabs.select() == str(self.dash_tab) and self.dash_tab.winfo_viewable():  # not if minimized
            self.refresh_dash()
        self.root.after(round(DASH_EVERY * 1000), self.dash_tick)

    def refresh_dash(self) -> None:
        if not self.dash_asked:
            self.dash_asked = True
            asyncio.run_coroutine_threadsafe(self.fetch_dash(), self.loop)

    def show_dash(self, data: dict | None) -> None:
        self.dash_asked = False
        try:
            self.dash.fill(data)
        except Exception:  # anything else would end the pump, and the chat with it
            if not self.traced:  # window.log never rotates and this would repeat every few seconds
                self.traced = True
                traceback.print_exc()
            self.dash.fill(None, odd=True)

    def summon(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)  # raised above other windows, then released
        self.root.after(2000, lambda: self.root.attributes("-topmost", False))
        self.root.bell()

    async def ask(self, text: str) -> None:
        if not self.core.connected:
            self.inbox.put(("note", "I couldn't reach Ahmad's core. Is it running?"))
            return
        try:
            async for line in self.core.ask(text):
                self.inbox.put(("say", line))
        except OSError:
            self.inbox.put(("note", "I couldn't reach Ahmad's core. Is it running?"))

    async def fetch_dash(self) -> None:
        data = None  # stays None if core does not answer, which the dashboard shows as not reachable
        try:
            data = await self.core.dash()
        finally:
            self.inbox.put(("dash", data))

    async def watch(self) -> None:
        """Stay subscribed to reminders for as long as the window lives, reconnecting if core restarts."""
        said = False  # one "not running" note per outage, not one every RETRY seconds
        while True:
            try:
                await self.core.connect(alerts=True)
                said = False
                self.inbox.put(("note", "Connected to Ahmad."))
                while self.core.connected:
                    try:
                        self.inbox.put(("alert", await asyncio.wait_for(self.core.alerts.get(), 1)))
                    except TimeoutError:
                        pass
                self.inbox.put(("note", "Lost the connection to Ahmad's core."))
                said = True
            except OSError:  # core is not up yet, or the pipe was not made by its account
                if not said:
                    self.inbox.put(("note", "Ahmad's core is not reachable yet. I will keep trying."))
                    said = True
            await asyncio.sleep(RETRY)


def main() -> None:
    if sys.stderr is None:  # started at sign-in with no console
        from ahmad.voice.cli import APP_DIR

        log_to(APP_DIR / "window.log")
    root = tk.Tk()
    chat = Chat(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (chat.close(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
