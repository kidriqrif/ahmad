"""`ahmad-window`: the owner's chat window. Type to Ahmad, read the answers, and see reminders arrive.
It runs as the owner and talks to core only through the pipe, like the voice frontend. See
spec/SPEC-window.md."""

from __future__ import annotations

import asyncio
import queue
import sys
import threading
import tkinter as tk
from tkinter import scrolledtext

from ahmad.core.logfile import log_to
from ahmad.voice.client import CoreClient

RETRY = 5  # seconds between tries to reach core, which may start after the window does
MAX_TEXT = 2000  # core cuts a line off here (server.py), so a longer one is refused instead of half-sent
TITLE = "Ahmad"


class Chat:
    """The Tk widgets live on the main thread; the pipe client lives on its own asyncio loop in a second
    thread. They meet in `inbox` (loop to window) and `run_coroutine_threadsafe` (window to loop)."""

    def __init__(self, root: tk.Tk, core: CoreClient | None = None):
        self.root, self.core = root, core or CoreClient()
        self.inbox: queue.Queue[tuple[str, str]] = queue.Queue()
        # a voice turn is shown here as it happens: what was heard, then what Ahmad said
        self.core.on_heard = lambda who, text: self.inbox.put(("say" if who == "ahmad" else "heard", text))
        root.title(TITLE)
        self.log = scrolledtext.ScrolledText(root, state="disabled", wrap="word", width=80, height=24)
        self.log.pack(fill="both", expand=True)
        self.entry = tk.Entry(root)
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", self.on_enter)
        self.entry.focus_set()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.watcher = asyncio.run_coroutine_threadsafe(self.watch(), self.loop)
        root.after(100, self.pump)

    def close(self) -> None:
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
            self.show({"say": "ahmad", "alert": "ahmad", "heard": "you (voice)"}.get(kind, "note"), text)
            if kind == "alert":
                self.summon()
        self.root.after(100, self.pump)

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
