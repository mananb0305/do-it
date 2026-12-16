"""Live check of Linux input on this desktop: clicks, typing, scrolling and the stop key.

Run it yourself, watching the screen:  .venv/bin/python scripts/live_check.py
It opens a small test window, asks the desktop for input control (one dialog on
Wayland), then clicks, types and scrolls inside that window only. At the end it
asks you to press Esc twice. Every check prints PASS or FAIL.
"""
import asyncio
import queue
import sys
import threading
import time
import tkinter as tk

from do_it.act.interrupt import UserInputMonitor
from do_it.act.port import Granted, InputPort
from do_it.capture.displays import pick_display
from do_it.clock import SessionClock
from do_it.commands import parse_line
from do_it.control import Asked, Authority, Phase
from do_it.types import Frame

TEXT = "Hello, World! 123 @#$ ü"
SCROLL_PX = 400
results: "queue.Queue[tuple[str, bool, str]]" = queue.Queue()


def check(name, ok, detail=""):
    results.put((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)


def say(ui, text):
    print(text, flush=True)
    ui.put(("say", text))


def drive(spots, ui):
    from do_it.linux.inject import make_live_backend

    say(ui, "Asking the desktop for input control: click Allow if a dialog appears")
    backend = make_live_backend()
    port = InputPort(backend, clock=SessionClock())
    authority = Authority(port)
    monitor = UserInputMonitor(authority.interrupt).start()
    if monitor.error:
        check("watcher", False, monitor.error)
        return
    display = pick_display(0)
    frame = Frame(b"", int(display.width_pt), int(display.height_pt), 0, display=display)
    ex = Granted(port, authority)
    from do_it.config import Config
    from do_it.safety.safeguard import Gate, Safeguard

    gate = Gate(Safeguard(Config()), live=False)  # the test window is no one's mail: tier 1 only, no model
    say(ui, "Let go of the mouse and keyboard. Starting after 2 s of no input...")
    deadline = time.monotonic() + 60
    while monitor.idle_for() < 2.0 and time.monotonic() < deadline:
        time.sleep(0.1)
    say(ui, "Hands off: clicking, typing and scrolling in this window")
    authority.post(Asked(time.monotonic()))
    before = monitor.user_events

    async def run(line):
        cmd = parse_line(line)
        verdict = await gate.finalize(cmd, await gate.assess(cmd, frame))
        res = await ex.execute(cmd, frame, verdict.allowed)
        await asyncio.sleep(0.4)
        return res

    ex_x, ex_y = spots["entry"]
    lx, ly = spots["list"]
    for line in (f"click {ex_x} {ex_y}", f'type "{TEXT}"', f"scroll {lx} {ly} 0 {SCROLL_PX}"):
        res = asyncio.run(run(line))
        if res.error:
            check(line, False, res.error)
    own = monitor.user_events - before
    if hasattr(backend, "close"):
        backend.close()
    ui.put(("read", own))
    say(ui, "Now press Esc twice, quickly (within 1 s). Waiting 20 s...")
    deadline = time.monotonic() + 20
    while authority.state.phase is not Phase.STOPPED and time.monotonic() < deadline:
        time.sleep(0.05)
    check("Esc twice stops", authority.state.phase is Phase.STOPPED, "" if authority.state.cause else "not seen in 20 s")
    monitor.stop()
    ui.put(("done", None))


def main():
    root = tk.Tk()
    root.title("Do It live check")
    root.geometry("700x460+200+150")
    root.attributes("-topmost", True)
    status = tk.Label(root, text="Do It live check: starting", font=("Sans", 14, "bold"), fg="#b00020")
    status.pack(pady=6)
    entry = tk.Entry(root, width=50, font=("Sans", 14))
    entry.pack(pady=8)
    clicks = []
    entry.bind("<Button-1>", lambda e: clicks.append((e.x_root, e.y_root)))
    keys = []  # (keysym number, description) of what the window received
    entry.bind("<KeyPress>", lambda e: keys.append((e.keysym_num, f"{e.keysym}/{e.keycode}/{e.char!r}")))
    box = tk.Listbox(root, height=12, font=("Sans", 12))
    for i in range(300):
        box.insert("end", f"line {i}")
    box.pack(fill="both", expand=True, padx=10, pady=8)
    ui: "queue.Queue[tuple[str, object]]" = queue.Queue()

    def center(w):
        return (w.winfo_rootx() + w.winfo_width() // 2, w.winfo_rooty() + w.winfo_height() // 2)

    def start():
        spots = {"entry": center(entry), "list": center(box)}
        threading.Thread(target=drive, args=(spots, ui), daemon=True).start()
        root.after(100, poll, spots)

    def poll(spots):
        try:
            kind, value = ui.get_nowait()
        except queue.Empty:
            root.after(100, poll, spots)
            return
        if kind == "say":
            status.config(text=value)
        if kind == "read":
            want = spots["entry"]
            got = clicks[-1] if clicks else None
            off = f"aimed {want}, landed {got}" if got else "the entry saw no click"
            check("click lands", bool(got) and abs(got[0] - want[0]) <= 3 and abs(got[1] - want[1]) <= 3, off)
            # Tk 9 receives the right key for a non-ASCII letter but gives it no
            # character (a GTK app under XWayland types it fine), so count the key.
            ascii_part = "".join(c for c in TEXT if ord(c) < 0x80)
            extra = [ord(c) for c in TEXT if ord(c) >= 0x80]
            tk_drop = entry.get() == ascii_part and [k for k, _ in keys[-len(extra):]] == extra
            check("typing is exact", entry.get() == TEXT or tk_drop,
                  repr(entry.get()) + (" (ü arrived as the right key; Tk 9 drops its character)" if tk_drop else ""))
            if entry.get() != TEXT and not tk_drop:
                print("      keys received (keysym/keycode/char):", " ".join(d for _, d in keys[-6:]), flush=True)
            top = box.nearest(0)
            row = (box.bbox(0) or box.bbox(top) or (0, 0, 0, 20))[3]
            moved = top * row
            check("scroll distance", SCROLL_PX * 0.4 <= moved <= SCROLL_PX * 3,
                  f"asked {SCROLL_PX} px, moved {top} rows = about {moved} px")
            check("own input is not mistaken for yours", value == 0, f"{value} events counted as yours")
        if kind == "done":
            failed = sum(not r[1] for r in list(results.queue))
            status.config(text=f"Done: {len(list(results.queue)) - failed} passed, {failed} failed")
            root.after(4000, root.destroy)
            return
        root.after(100, poll, spots)

    root.after(1500, start)
    root.mainloop()
    failed = [r for r in list(results.queue) if not r[1]]
    print(f"\n{len(list(results.queue)) - len(failed)} passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
