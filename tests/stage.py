import threading
import permit
import time

from PIL import Image, ImageDraw

from do_it.act.events import OSEvent
from do_it.act.port import InputPort
from do_it.capture.feed import Feed
from do_it.control import Asked, Authority, Grant
from do_it.reflex import parse
from do_it.reflex.run import Running
from do_it.reflex.see import image_pixels, sample
from do_it.types import DisplayGeometry, Frame

W, H = 640, 400
SCALE = 1.5
DISPLAY = DisplayGeometry(1, 0, 0, W * SCALE, H * SCALE, 1)
BLUE, GREY, RED = (30, 110, 235), (200, 200, 200), (220, 60, 40)
STEP_S = 1 / 60


class Hand:
    name = "stage"
    mod_hold_ms = 0

    def __init__(self):
        self.posted: list[tuple[OSEvent, float]] = []
        self.on_click = lambda x, y: None
        self.on_key = lambda key: None

    def ensure_open(self):
        pass

    def release_all(self):
        pass

    def post(self, e):
        self.gate()
        self.posted.append((e, time.monotonic()))
        if e.kind == "mouse_down":
            self.on_click(e.x / SCALE, e.y / SCALE)
        elif e.kind == "key_down":
            self.on_key(e.key)

    def count(self, kind):
        return sum(e.kind == kind for e, _ in self.posted)

    @property
    def clicks(self):
        return [(e.x / SCALE, e.y / SCALE) for e, _ in self.posted if e.kind == "mouse_down"]


class Stage:
    def __init__(self, things=(), guard=None, late_s=0.0, frames=True):
        self.things = list(things)
        self.late_s = late_s
        self.feed, self.hand = Feed(), Hand()
        self.port = InputPort(self.hand, guard=guard)
        self.authority = Authority(self.port)
        self.authority.post(Asked(time.monotonic()))
        self.lease = self.authority.post(Grant()).lease
        self.running = None
        self.show()
        self._stop = threading.Event()
        if frames:
            threading.Thread(target=self._roll, daemon=True).start()

    def _roll(self):
        while not self._stop.wait(STEP_S):
            self.show()

    def image(self):
        img = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(img)
        for x, y, w, h, color in list(self.things):
            d.rectangle((x, y, x + w - 1, y + h - 1), fill=color)
        return img

    def show(self, captured=None):
        data = self.image().convert("RGBX").tobytes()
        captured = time.monotonic() if captured is None else captured
        if self.late_s:
            time.sleep(self.late_s)
        self.feed.publish(W, H, data, captured)

    def frame(self):
        return Frame(b"", W, H, 0.0, seq=7, display=DISPLAY)

    def start(self, line, scope=None, judge=None, allowed=None):
        order = parse(line, 7)
        look = None if order.keys else sample(image_pixels(self.image()), order.at, order.within)
        kinds = {"key_down", "key_up"} if order.keys else {"mouse_move", "mouse_down", "mouse_up"}
        allowed = allowed or permit.allowed(self.lease, kinds, frozenset(order.keys) if order.keys else None, seconds=order.seconds + 5)
        self.running = Running(order, look, self.frame(), self.feed, self.port, allowed, scope, judge).start()
        return self.running

    def close(self):
        self._stop.set()
        if self.running:
            self.running.cancel("the test is over")
            assert self.running.wait(2)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def wait_for(cond, what, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, what
        time.sleep(0.001)
