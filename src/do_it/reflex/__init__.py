"""Standing orders: what a model asks for once and Do It then does by itself, on every frame, until a bound.

    reflex click like X Y ["what it is"] for Ns [fastest] [N times] [in X Y W H] [on FRAME]
    reflex press KEY[,KEY...] when settles at X Y for Ns [fastest] [N times] [in X Y W H] [on FRAME]
    reflex press KEY[,KEY...] when heard at X Y for Ns [N times] [in X Y W H] [on FRAME]
    reflex press KEY when judged "CONDITION" in X Y W H for Ns [on FRAME]

`like X Y` points at an example on a frame the model was shown; Do It takes the look (colour, size, solidity)
from that frame itself.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..act.keys import MODIFIERS, normalize_key
from ..commands import MAX_LABEL_CHARS, split_label

Box = tuple[int, int, int, int]  # x, y, w, h in frame pixels


@dataclass(frozen=True)
class Tuning:
    """A value changes only if scripts/click_grid.py and scripts/dots_grid.py both gain from it."""
    max_seconds: float = 300.0
    max_times: int = 3000
    tolerance: float = 10.0  # Lab distance from the example's colour
    side: tuple[float, float] = (1 / 3, 3.0)  # width and height, as multiples of the example's
    solidity: float = 0.6  # share of its box a match fills, as a multiple of the example's
    stride: int = 2
    patch_px: int = 6
    min_side_px: int = 6
    background: float = 0.25  # an example bigger than this share of the frame is the background
    max_runs: int = 4000
    change_stride: int = 4
    change_level: int = 16
    scene_change: float = 0.4
    moved: float = 0.002  # share of the place that must change for it to have moved
    settle_s: float = 0.15
    unmoved_s: float = 0.25  # a key that changed nothing for this long does nothing
    retry_s: float = 1.0
    idle_s: float = 10.0
    glide_s: float = 0.12  # the longest the drawn cursor takes to the next target at the default pace
    patience_s: float = 0.15  # the longest a click waits for the user's own pointer to be still (act/borrow.py)
    id_chars: int = 8
    heard_poll_s: float = 0.05  # how often a heard order looks at its lease and clock while no word comes
    reported_keys: int = 12
    judge_hz: float = 1.5  # the most questions it asks in a second
    judge_inflight: int = 3  # questions it keeps out at once: an answer takes longer than a second
    judge_yes: float = 0.7  # the probability from which an answer is a yes
    judge_blocks: int = 64  # blocks along the long side of the coarse picture a change is told from
    judge_samples: int = 5  # pixels read along a block's side
    judge_luma: tuple[float, float, float] = (0.25, 0.5, 0.25)  # red, green, blue
    judge_dark: float = 8.0  # blocks darker than this do not count towards how bright the whole picture is
    judge_gain: float = 0.25  # the most a flicker or fade is taken to change the whole picture's brightness
    judge_level: float = 12.0  # how far a block must move, in levels of 255, to count as changed
    judge_changed: float = 0.004  # share of blocks that changed since the last question: ask again
    judge_stale: float = 0.25  # share of blocks that changed while a question was out: the yes is about another scene
    judge_look_s: float = 0.1  # how often the newest picture is compared with the last one asked about
    judge_watch_s: float = 0.25  # how often it checks that its window would still take the key
    judge_timeout_s: float = 8.0
    judge_failures: int = 4  # failed questions in a row that end the order
    judge_edge: int = 1024  # longest side of the picture it sends
    judge_jpeg: int = 80


TUNING = Tuning()


@dataclass(frozen=True)
class Order:
    line: str
    keys: tuple[str, ...] | None
    at: tuple[int, int]
    within: Box | None
    frame_seq: int
    seconds: float
    times: int
    fast: bool
    label: str = ""
    heard: bool = False
    judged: str = ""  # the condition, in the user's words, that a vision model must find true before the key is pressed

    def must_fit(self, width: int, height: int) -> None:
        x, y, w, h = self.within or (0, 0, 0, 0)
        if not (0 <= self.at[0] < width and 0 <= self.at[1] < height and x + w <= width and y + h <= height):
            raise ValueError(f"{self.line!r} points off that {width}x{height} frame")


CLAUSES = {
    "like": r"like (-?\d+) (-?\d+)",
    "settles": r"when settles",
    "heard": r"when heard",
    "judged": r"when judged",
    "at": r"at (-?\d+) (-?\d+)",
    "within": r"in (\d+) (\d+) (\d+) (\d+)",
    "frame": r"on (\d+)",
    "times": r"(\d+) times?",
    "seconds": r"for (\d+(?:\.\d+)?) ?(?:s|sec|seconds?)?",
    "fast": r"fastest",
}
USAGE = {
    "like": "`like X Y` needs a point on the frame you saw",
    "at": "`at X Y` needs a point on the frame you saw",
    "in": "`in X Y W H` needs a box on the frame you saw",
    "when": "only `when settles`, `when heard` and `when judged` are known",
    "for": "`for Ns` needs a number of seconds",
}


SENDS_OR_ERASES = frozenset({"return", "delete", "forwarddelete"})


def _plain(name: str) -> str | None:
    key = normalize_key(name)
    return None if key in MODIFIERS else key


def _clauses(rest: str) -> dict[str, tuple[str, ...]]:
    got: dict[str, tuple[str, ...]] = {}
    while rest:
        for name, pattern in CLAUSES.items():
            if name not in got and (m := re.match(rf"{pattern}(?: |$)", rest, re.I)):
                got[name], rest = m.groups(), rest[m.end():]
                break
        else:
            raise ValueError(USAGE.get(rest.split()[0].lower(), f"cannot read {rest!r}"))
    return got


def parse(line: str, seen: int | None) -> Order:
    """`seen`: the frame the model was last shown, which the line means unless it says `on FRAME`."""
    m = re.fullmatch(r"reflex (click|press)(?: (.*))?", " ".join(line.split()), re.I)
    if not m:
        raise ValueError("a reflex does click or press: reflex click like X Y for Ns")
    verb, rest = m[1].lower(), m[2] or ""
    if (got := split_label(rest)) is None:
        if re.search(r"when judged", rest, re.I):
            raise ValueError(f'`when judged` takes its condition as one quoted string of at most {MAX_LABEL_CHARS} '
                             'characters: when judged "both people are smiling"')
        raise ValueError('the label is one short quoted string: reflex click like X Y "what it is" for 60s')
    label, rest = got
    keys: tuple[str, ...] | None = None
    if verb == "press":
        names, _, rest = re.sub(r" ?, ?", ",", rest).partition(" ")
        keys = tuple(k for k in map(_plain, names.split(",")) if k)
        if len(keys) != len(names.split(",")):
            raise ValueError(f"{names!r}: a reflex presses plain keys only, e.g. press up,right")
        if SENDS_OR_ERASES.intersection(keys):
            raise ValueError("a reflex never presses enter, return, delete or backspace: act step by step instead")
    got = _clauses(" ".join(rest.replace(",", " ").split()))
    if "seconds" not in got:
        raise ValueError("a reflex needs `for Ns`")
    seconds, times = float(got["seconds"][0]), int(got["times"][0]) if "times" in got else TUNING.max_times
    if not 0 < seconds <= TUNING.max_seconds:
        raise ValueError(f"a reflex runs for at most {TUNING.max_seconds:g} s")
    if not 0 < times <= TUNING.max_times:
        raise ValueError(f"a reflex acts 1 to {TUNING.max_times} times")
    within = tuple(map(int, got["within"])) if "within" in got else None
    if within and 0 in within[2:]:
        raise ValueError(USAGE["in"])
    if verb == "click":
        if "like" not in got or {"settles", "heard", "judged", "at"} & got.keys():
            raise ValueError("reflex click needs `like X Y`, a point on the frame you saw")
        at = tuple(map(int, got["like"]))
    elif sum(w in got for w in ("settles", "heard", "judged")) > 1:
        raise ValueError("a reflex press waits for one of `when settles`, `when heard` or `when judged`, not more")
    elif not ("settles" in got or "heard" in got or "judged" in got) or "like" in got or not (within or "at" in got):
        raise ValueError("reflex press needs `when settles`, `when heard` or `when judged`, "
                         "with `at X Y` or `in X Y W H`")
    elif "judged" in got and not label:
        raise ValueError('`when judged` needs the condition in quotes: when judged "both people are smiling"')
    elif "judged" in got and len(keys) > 1:
        raise ValueError("`when judged` presses one key, once")
    elif "judged" in got and ("fast" in got or "times" in got):
        raise ValueError("`fastest` and `N times` do nothing for `when judged`: it presses once, on a yes")
    elif "heard" in got and "fast" in got:
        raise ValueError("`fastest` does nothing for `when heard`: the key goes out as the word is heard")
    elif "at" in got:
        at = tuple(map(int, got["at"]))
    else:
        x, y, w, h = within
        at = (x + w // 2, y + h // 2)
    frame = int(got["frame"][0]) if "frame" in got else seen
    if frame is None:
        raise ValueError("look at the screen first: a reflex points at a frame you saw")
    judged = label if "judged" in got else ""
    return Order(line, keys, at, within, frame, seconds, times, "fast" in got, "" if judged else label,
                 "heard" in got, judged)
