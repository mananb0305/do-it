# Wiring the phone into the session

This is the list of core edits that wave 2, and the core part of wave 1c, make so one voice session drives the laptop
and the user's Android phone. It follows the design rationale (the Synthesis table and "Core seams to edit"). No code
here is written yet. Each edit names the file, the function, an anchor quoted exactly from the code as it is now, the
lines to add, and why.

Already done in wave 0, so not listed below: `InputPort(..., planner=plan_events)` in `act/port.py`,
`Source.PHONE_TOUCH` in `control.py`, `Where.device` in `safety/consequence.py`, and `phone_enabled`,
`phone_max_size` and `"scrcpy"` in `DEFAULT_PROTECTED_APPS` in `config.py`.

## Rules every edit keeps

- Every phone hook sits behind `if self.phone` (or `on == "phone"`). With no phone, the laptop path runs the same lines
  as before. Where an edit restructures laptop lines, the laptop branch keeps them word for word.
- `do_it.phone` is imported lazily, inside the `if`, never at the top of a core module. `import do_it.server.session`
  must never import `do_it.phone`.
- Core imports only `Phone`, `PhoneNow`, `PhoneApp`, `Unavailable`, `refusal` from `do_it.phone`, or names from
  `do_it.phone.phone` and `do_it.phone.apps`. Never `do_it.phone._*` (tests/test_phone_scaffold.py enforces it).
- `on` is `""` or `"laptop"` for the laptop and `"phone"` for the phone. Core compares only `on == "phone"`.

## What these edits assume of wave 2's phone.py

The session edits call the frozen `Phone` API. They also rely on these facts about what `Phone.rig` returns. The
scaffold names them only in docstrings, so wave 2 must make them true:

- `Rig.sink` is a `WireSink` subclass with `on = "phone"`. It has `.hands` (a `Granted` over the phone's `InputPort`,
  with `.lease`), `.held`, `.stamps`, `.still`, and an `.aim` whose `seen` and `check` read the phone ring, not
  `session.ring`. Its `run` sends OPS verbs to `Phone.op`, draws SHOW_VERBS on the mirror through `Mirror.mapping`, and
  touches nothing in dry-run (`self.live` False: no touch, no adb op).
- `Rig.gate` is a `WireGate` subclass with `on = "phone"`. It overrides `point_of` (phone pixels to global points on the
  mirror, through `Mirror.mapping`, or None with no mirror), `fresh_frame` (the phone ring), `held_keys`, and
  `read_control` (always `Control()`: the phone has no AT-SPI, and the mirror's point on the laptop names no button).
- `Rig.ring` is the phone's own `FrameRing`. It is never `session.ring`.
- `phone.py` imports `server.dispatch` inside `rig()`, not at module top, so `do_it.phone` stays cheap to import from
  `safety.consequence`.
- `TouchWatch` calls `on_touch(mono)` with the laptop's `time.monotonic()` at the moment it read the touch line, not
  getevent's phone clock. `Authority.interrupt` compares it with `asked_mono`.

---

## src/do_it/server/session.py (13 edits)

### 1. Imports

Anchor (replace):

```python
from ..news import IslandFacts, Planned, plain
```

Change:

```python
from ..news import IslandFacts, Planned, PhoneStatus, on_phone, plain
```

Why: the island's "on the phone" wording and the phone status line come from `news` (edits in news.py below). This
imports nothing of `do_it.phone`.

### 2. `BothHands`, a new module-level class

Anchor (insert before):

```python
class Session:
    def __init__(self, cfg, ws=None, drive=False, app=False):
```

Change:

```python
class BothHands:
    """The one Authority's hands when a phone is enabled: a stop, a takeover or the user's words let go of what the
    laptop's port and the phone hold, at once, on the caller's thread (control.Hands)."""

    def __init__(self, port, phone):
        self.port, self.phone = port, phone

    @property
    def last_post_mono(self):
        return self.port.last_post_mono

    def release_held(self, put_back=False):
        self.phone.release()
        return self.port.release_held(put_back)
```

Why: the rationale says stop and takeover revoke the same lease. `Authority.interrupt` and `Authority.steer` call
`release_held` on their own thread and never reach `Session.stop` in Live mode or when the user's words cut a batch.
Without this, a touch held mid-drag on the phone would stay down.

### 3. `Session.__init__`: the `phone` attribute, built before the Authority

Anchor (replace):

```python
        self.authority = Authority(self.port)
```

Change:

```python
        self.phone = None  # the user's phone (do_it.phone.Phone) when cfg.phone_enabled; every phone hook is `if self.phone`
        self.phone_apps = ()  # the phone's app list the user's rules were last understood with
        if cfg.phone_enabled and self.local:
            from ..phone import Phone

            self.phone = Phone(cfg, rules=lambda: self.safeguard.rules, on_touch=self.on_phone_touch, clock=self.clock)
        self.authority = Authority(BothHands(self.port, self.phone) if self.phone else self.port)
```

Why: the rationale's session shape is `Session.phone: Phone | None`, with no device registry. `Phone(...)` builds and
starts nothing, so a session pays nothing until the first `on="phone"` call. `self.local` keeps remote (WebSocket)
sessions without a phone. `rules` is a lambda, so it reads `self.safeguard`, which is set two lines later, only when
called.

### 4. `Session.brain`: build the phone batch on `Phone.rig`

Anchor (replace the signature, and the lines from `sink = WireSink(` through `gate=WireGate(self, sink, by),`):

```python
    def brain(self, provider=None, decider=None, planning=False, lease=None, by="claude"):
```

```python
        sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider), lease=lease, actor=by)
        if not self.local:
            sink.held.keys = list(self.state.get("held", []))
        b = SessionBrain(
            provider=get_provider(provider or cfg.provider, cfg),
            decider=decision,
            ring=self.ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=WireGate(self, sink, by),
```

Change:

```python
    def brain(self, provider=None, decider=None, planning=False, lease=None, by="claude", on=""):
```

```python
        if on == "phone":
            rig = self.phone.rig(self, lease, by)
            ring, sink, gate = rig.ring, rig.sink, rig.gate
        else:
            sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider), lease=lease, actor=by)
            if not self.local:
                sink.held.keys = list(self.state.get("held", []))
            ring, gate = self.ring, WireGate(self, sink, by)
        b = SessionBrain(
            provider=get_provider(provider or cfg.provider, cfg),
            decider=decision,
            ring=ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=gate,
```

Why: the rationale runs phone hands through `InputPort(planner=plan_phone)` under the one Authority, with a phone-only
ring. `Phone.rig` is the frozen seam that returns that ring, sink and gate for one batch. The laptop branch keeps its
lines.

### 5. `Session.batch`: the `on` argument, the mirror-ink path and the wording

Anchor (replace):

```python
    async def batch(self, lines, received=None, by="claude"):
        if all(isinstance(c, Command) and c.verb in SHOW_VERBS for c in map(parse_line, lines)):
            return await self.brain(by=by).raw(lines, received)  # drawing needs no hands
```

Change:

```python
    async def batch(self, lines, received=None, by="claude", on=""):
        if on == "phone":
            await self.linked()
        if all(isinstance(c, Command) and c.verb in SHOW_VERBS for c in map(parse_line, lines)):
            return await self.brain(by=by, on=on).raw(lines, received)  # drawing needs no hands; on the phone, the mirror
```

Anchor (replace):

```python
            brain = self.running = self.brain(lease=lease, by=by)
            self.planned = tuple(plain(line) for line in lines)
```

Change:

```python
            brain = self.running = self.brain(lease=lease, by=by, on=on)
            self.planned = tuple((on_phone if on == "phone" else plain)(line) for line in lines)
```

Why: one call drives one device (`on=`, from the rationale's model surface). Draw lines with `on="phone"` take the
phone rig with no lease, and its sink draws them on the mirror through `Mirror.mapping`, so the ink lands on what the
user watches. The island says "Clicking Share on the phone".

### 6. `Session.on_phone_touch`, a new method after `on_input`

Anchor (insert after):

```python
    def on_input(self, cause: Cause):
        self.authority.interrupt(cause)
```

Change:

```python
    def on_phone_touch(self, mono: float):
        """A finger on the phone's glass while a phone batch runs or just ran (Phone.engaged): the user takes over, as
        with the laptop's mouse. Called on the touch watch's thread."""
        self.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.PHONE_TOUCH, mono))
```

Why: the rationale makes a touch on the phone a takeover only while the phone is engaged. `Phone` gates on
`engaged()` before it calls this, so touching the phone while Do It works the laptop does not pause the laptop.

### 7. `Session.stop`: release the phone first

Anchor (replace):

```python
    async def stop(self, notify=True):
        self.stopping = True
```

Change:

```python
    async def stop(self, notify=True):
        self.stopping = True
        if self.phone:
            self.phone.release()  # touch up, key up, adb ops in flight killed: before anything that may wait
```

Why: the rationale's stop row says `Session.stop()` calls `phone.release()`. This also covers the stops that do not
pass through the Authority (drive consent withdrawn, a task switched). `release` is idempotent, so edit 2 and this
edit may both run.

### 8. `Session.close`: close the phone

Anchor (replace):

```python
        await self.stop(False)
        await self.live_stop()
```

Change:

```python
        await self.stop(False)
        await self.live_stop()
        if self.phone:
            self.phone.close()  # our scrcpy server, ffmpeg, the watches and the mirror, by tracked handle
```

Why: the rationale's `close()` ends the server and the mirror by tracked handle at app exit.

### 9. `Session.frame_mask`: hide the mirror from laptop frames

Anchor (replace):

```python
        if not self.safeguard.rules.blocks or self.stacked is None or d is None:
            return rects
        try:
            hidden = covered(self.stacked(), self.safeguard.rules)
        except Exception:
            return ((0, 0, width, height),)
```

Change:

```python
        if not (self.safeguard.rules.blocks or self.phone) or self.stacked is None or d is None:
            return rects
        try:
            stack = self.stacked()
            hidden = covered(stack, self.safeguard.rules)
            if self.phone:  # the mirror shows the phone, fenced apps too: the phone is seen only through on="phone"
                hidden += [(*map(float, c["at"]), *map(float, c["size"])) for c in stack
                           if c.get("class", "").lower() == "scrcpy"]
        except Exception:
            return ((0, 0, width, height),)
```

Why: the rationale withholds a fenced app's picture (a grey frame). The scrcpy mirror on the laptop shows the same
banking app, so without this the laptop observe would leak it. With no phone, `not (blocks or None)` is `not blocks`
and `covered` returns the same list as before. See Open questions 6 and 7.

### 10. `Session.where`: the phone's window

Anchor (replace):

```python
    def where(self, point):
        """The window under `point` (screen logical pixels), or with the keyboard when `point` is None. Unknown
        where this desktop cannot name windows; WindowUnreadable where it can and did not."""
        from ..safety.consequence import Where, WindowUnreadable
```

Change:

```python
    def where(self, point, on=""):
        """The window under `point` (screen logical pixels), or with the keyboard when `point` is None. Unknown
        where this desktop cannot name windows; WindowUnreadable where it can and did not. On the phone (`on="phone"`),
        the app in front there, read now (PhoneNow.where); `point` does not matter. Blocking."""
        if on == "phone":
            return self.phone.now().where()
        from ..safety.consequence import Where, WindowUnreadable
```

Why: the rationale feeds `Where(device="phone", app=package, title="<Label> on the phone")` to tier 1, tier 2, the card
and `same_window`. The gate reaches every window through `session.where`, so the phone gate inherits `ask_here` and
`looks_the_same` unchanged (dispatch.py edits 2 to 4).

### 11. New methods `linked`, `observe_phone`, `understand_phone_apps`

Anchor (insert before):

```python
    async def call(self, op, **args):
```

Change:

```python
    async def linked(self):
        """The phone, linked, for an on="phone" call. ValueError with the user's fix when it cannot be used."""
        if self.phone is None:
            raise ValueError("no phone: the user turns on Phone in Do It's settings")
        from ..phone import Unavailable

        try:
            await self.phone.link()
        except Unavailable as exc:
            if self.tell:
                self.tell(PhoneStatus(f"Phone: {exc.reason}"))
            raise ValueError(f"{exc.reason}. Tell the user to {exc.fix}; do not retry" if exc.fix else exc.reason) from None
        if self.tell:
            self.tell(PhoneStatus("Phone connected"))
        if self.phone.apps is not self.phone_apps:
            self.phone_apps = self.phone.apps
            await self.understand_phone_apps()
        return self.phone

    async def observe_phone(self, settle=False):
        """do_it_observe(on="phone"): the phone's picture, grey and `withheld` while an app the model must not see is in
        front, with the app in front, why input would be refused now, and what this link cannot do."""
        phone = await self.linked()
        look = await asyncio.to_thread(phone.look, settle)
        f, now = look.frame, look.now
        lost = now.caps.lost()
        return dict(jpeg=f.b64(), seq=f.seq, label=self.status, mode=self.mode, tasks=await self.call("tasks"),
                    phone=dict(app=now.app.named() if now.app else "", size=[f.width, f.height],
                               **({"withheld": look.withheld} if look.withheld else {}),
                               **({"refused": now.refusal.why} if now.refusal else {}),
                               **({"lost": lost} if lost else {})))

    async def understand_phone_apps(self):
        """The user's rules understood again with the phone's apps, so a rule naming an app only the phone has ("Never
        open PhonePe") is enforced there. A Settings edit keeps them: DoItApp.understood adds the same apps."""
        items = [{"text": r.text, "on": r.on} for r in self.safeguard.rules.rules]
        if not items:
            return
        from ..phone.apps import known
        from ..safety.user_rules import compile_rules

        laptop = []
        if sys.platform.startswith("linux"):
            from ..linux.launch import known_apps

            laptop = await asyncio.to_thread(known_apps)
        self.safeguard.use_rules(compile_rules(items, [*laptop, *known(self.phone.apps)]))
```

Why: `link()` raises `Unavailable` with a reason and a fix. The rationale says the model is told the fix, not to retry.
`apps.known` is the frozen seam for rules about phone-only apps, and the app list is read once per link, so the rules
are recompiled once per link. `Look.withheld` and `PhoneNow.refusal` carry the fence to the model. `Caps.lost()` tells
it what a degraded link cannot do.

### 12. `Session.call`, observe: the phone branch

Anchor (insert before):

```python
            case "observe":
```

Change:

```python
            case "observe" if args.get("on") == "phone":
                return await self.observe_phone(bool(args.get("settle")))
```

Why: the rationale's `observe(on=)`. A guarded case placed first leaves the laptop's `case "observe":` body as it is.

### 13. `Session.call`, act: pass `on` through

Anchor (replace):

```python
                    return await self.batch(args["lines"], received)
```

Change:

```python
                    return await self.batch(args["lines"], received, on=args.get("on", ""))
```

Anchor (replace):

```python
                    self.acted_near = pointer_target(args["lines"])
```

Change:

```python
                    self.acted_near = None if args.get("on") == "phone" else pointer_target(args["lines"])
```

Why: `do_it_act(on="phone")` reaches `batch(on=)`. Phone pixels must not become the laptop's settle point for the next
laptop observe.

---

## src/do_it/server/dispatch.py (6 edits)

### 1. `WireGate`: an `on` class attribute

Anchor (insert between):

```python
class WireGate(Gate):
    def __init__(self, session, sink=None, actor="claude"):
```

Change:

```python
class WireGate(Gate):
    on = ""  # "phone" in the phone's gate (Phone.rig): every window it reads is the phone's

    def __init__(self, session, sink=None, actor="claude"):
```

Why: one gate class for both devices. The phone gate subclass sets `on = "phone"` and inherits the card and the
re-check after a yes.

### 2. `WireGate.read_where`

Anchor (replace):

```python
        return self.s.where(self.point_of(cmd, frame))
```

Change:

```python
        return self.s.where(self.point_of(cmd, frame), self.on)
```

### 3. `WireGate.ask_here`

Anchor (replace):

```python
            where = verdict.where or await asyncio.to_thread(s.where, at)
```

Change:

```python
            where = verdict.where or await asyncio.to_thread(s.where, at, self.on)
```

### 4. `WireGate.looks_the_same`

Anchor (replace):

```python
                here = await asyncio.to_thread(s.where, None)
```

Change:

```python
                here = await asyncio.to_thread(s.where, None, self.on)
```

Why (2 to 4): tier 1, the card text and `same_window` read the phone app on the phone. An app switch between the
question and the act re-judges, as the rationale's safety row requires. On the laptop `self.on` is `""`, the default.

### 5. `WireSink`: an `on` class attribute

Anchor (insert between):

```python
class WireSink:
    def __init__(self, session, scripted=False, lease=None, actor="claude"):
```

Change:

```python
class WireSink:
    on = ""  # "phone" in the phone's sink (Phone.rig): its lines are parsed with the phone's verbs

    def __init__(self, session, scripted=False, lease=None, actor="claude"):
```

Why: `SessionBrain.raw` asks its sink which grammar applies (next edit).

### 6. `SessionBrain.raw`: the phone grammar, and no standing orders on the phone

Anchor (replace):

```python
            if not is_reflex(line):
                commands.append(parse_line(line, width=frame.width, height=frame.height))
            elif i < len(lines):
```

Change:

```python
            if not is_reflex(line):
                commands.append(parse_line(line, width=frame.width, height=frame.height, on=self.executor.on))
            elif self.executor.on:
                commands.append(Rejected(line, "a standing order works only on the laptop"))
            elif i < len(lines):
```

Why: the rationale has one grammar plus `home`, `back`, `recents`, `transfer`, `open` on the phone, and refuses
standing orders on the phone for now. `standing_order` reads the laptop's capture, so it must not run for a phone line.

---

## src/do_it/commands.py (4 edits)

### 1. Module docstring: the phone's lines

Anchor (insert after):

```python
    open "app"          focus "app or window title"
                        (start an installed app, or raise a window: one step, no typing)
```

Change:

```python
    home | back | recents | transfer "path"
                        (with on="phone" only: the phone's keys, and a laptop file into its gallery; open "app"
                        opens a phone app there, and focus is refused)
```

### 2. The phone's verbs

Anchor (insert after):

```python
STRING_VERBS = {"type", "say", "done", "note", "text"}
```

Change:

```python
PHONE_VERBS = {"home", "back", "recents", "transfer"}  # parsed only with on="phone" (do_it.phone.phone.OPS, with open)
LAPTOP_ONLY = {"focus"}  # the phone has no windows to raise
MAX_PATH_CHARS = 4096
```

### 3. `parse_line`: the `on` keyword

Anchor (replace):

```python
def parse_line(line: str, *, width: int | None = None, height: int | None = None, index: int = 0) -> Parsed | None:
```

```python
    if verb not in VERBS:
        return None
```

Change:

```python
def parse_line(line: str, *, width: int | None = None, height: int | None = None, index: int = 0,
               on: str = "") -> Parsed | None:
```

```python
    if verb not in VERBS and not (on == "phone" and verb in PHONE_VERBS):
        return None
```

### 4. `parse_line`: the phone's lines

Anchor (insert before):

```python
    if verb == "point":
```

Change:

```python
    if on == "phone" and verb in LAPTOP_ONLY:
        return bad(f"{verb} works only on the laptop: on the phone, open \"App\" brings an app to the front")
    if on == "phone" and verb == "click" and rest.startswith("@"):
        return bad('click @"Name" works only on the laptop: on the phone, click X Y "what it is"')
    if on == "phone" and verb == "open" and URL_LIKE.match(_unquote(rest).strip()):
        return bad('open "https://..." works only on the laptop: on the phone, open the browser app and type the address')
    if verb == "transfer":
        quoted = re.fullmatch(r"([\"'])(?:\\.|(?!\1).)*\1", rest)
        path = _unquote(rest) if quoted else ""
        if not path or len(path) > MAX_PATH_CHARS or not path.isprintable():
            return bad('transfer needs one quoted path: transfer "/home/me/Videos/reel.mp4"')
        return Command("transfer", {"path": path}, raw, index)
    if verb in PHONE_VERBS:
        if rest:
            return None if m.group(1)[0].isupper() else bad(f"{verb} takes nothing after it")
        return Command(verb, {}, raw, index)
```

Why (1 to 4): the rationale's grammar row. With `on=""` a line starting `home` or `back` returns None as today, which
`SessionBrain.raw` already reports as "not a command", so laptop batches see no change. Right and middle taps are
refused by `plan_phone` (ValueError), not here. `click @"Name"` is refused on the phone here because
`SessionBrain.raw` hands every named click to `Session.place`, which reads the laptop's AT-SPI controls. With none left,
`place` returns the phone batch untouched and reads nothing. `open "https://..."` is refused because `Phone.op` opens
apps by name only (Open question 14).

---

## src/do_it/mcp/__init__.py (4 edits)

### 1. The `Device` type

Anchor (insert after):

```python
Mode = Literal["dry-run", "background", "drive"]
```

Change:

```python
Device = Literal["laptop", "phone"]
```

### 2. `build`: describe `on` only when a phone is enabled

Anchor (insert after the `screen` helper, before the first `@m.tool()`):

```python
    def screen(data, **extra):
```

Change (after the end of `screen`):

```python
    # The phone's `on` argument is told to the model only when a phone is enabled: with none, the tools are as before.
    phone = bridge.local.phone is not None if bridge.local else load_config().phone_enabled

    def at(on):
        return {"on": "phone"} if on == "phone" else {}
```

and module constants after `Device`:

```python
OBSERVE_ON = """
        With on="phone": the user's Android phone instead, its picture in phone pixels (what do_it_act taps in there).
        `phone` says the app in front, `size`, `withheld` (the picture is grey: an app you may not see is in front, so say
        so and stop), `refused` (why input would be refused now, such as a locked phone) and `lost` (what this link
        cannot do). There is no `desk` on the phone."""
ACT_ON = """
        With on="phone" the lines run on the user's Android phone, in the phone picture's pixels: click is a tap, scroll
        X Y DX DY a swipe, hold mouse, wait and release mouse a long press, drag a slow drag, type any language and emoji.
        Phone-only lines: home | back | recents | open "App" (by its name on the phone; several matches are listed and none
        opens) | transfer "path" (a laptop file into the phone's gallery, in Movies/Do It). focus and reflex are laptop
        only. Drawing lines draw on the phone's mirror window. One call is one device; the result is the phone's screen."""
```

### 3. `do_it_observe`

Anchor (replace the decorator only; the function and its docstring stay):

```python
    @m.tool()
    async def do_it_observe():
```

Change:

```python
    async def do_it_observe():
```

and after the function:

```python
    async def do_it_observe_on(on: Device = "laptop"):
        return screen(await bridge.call("observe", **at(on)))

    if phone:
        m.tool(name="do_it_observe", description=do_it_observe.__doc__ + OBSERVE_ON)(do_it_observe_on)
    else:
        m.tool()(do_it_observe)
```

### 4. `do_it_act`

Anchor (replace the decorator only; the function and its docstring stay):

```python
    @m.tool()
    async def do_it_act(lines: list[str]):
```

Change:

```python
    async def do_it_act(lines: list[str]):
```

and after the function:

```python
    async def do_it_act_on(lines: list[str], on: Device = "laptop"):
        results = await bridge.call("act", lines=lines, **at(on))
        return screen(await bridge.call("observe", settle=True, **at(on)), results=results)

    if phone:
        m.tool(name="do_it_act", description=do_it_act.__doc__ + ACT_ON)(do_it_act_on)
    else:
        m.tool()(do_it_act)
```

Why (1 to 4): the rationale's model surface is `on="phone"` on `do_it_observe` and `do_it_act`, one device per call.
`config.py` promises that with the phone off no prompt mentions a phone, and a tool's schema and docstring are prompt.
Registration keeps its place in the order, so the tool list reads the same. `at(on)` sends no `on` key for the laptop,
so the control socket's payload is unchanged too.

---

## src/do_it/linux/app/brains.py (6 edits)

### 1. `PHONE_GUIDE`

Anchor (insert before):

```python
NO_KEY = (
```

Change:

```python
PHONE_GUIDE = (
    "The user's Android phone is linked too. Pass on=\"phone\" to do_it_observe and do_it_act to see and act on it; "
    "without it they work on the laptop. One call is one device: look at the phone with on=\"phone\" before acting "
    "there. On the phone, coordinates are pixels of the phone picture, click is a tap, scroll is a swipe, hold mouse, "
    "wait and release mouse make a long press, and type takes any language and emoji. The phone also has home, back, "
    "recents, open \"App\" (its name on the phone) and transfer \"path\" (a file from this laptop into the phone's "
    "gallery). focus and reflex work only on the laptop. "
    "Never act on the phone's mirror window on the laptop: it is protected, and the phone is touched only with "
    "on=\"phone\". "
    "When the user asks you to do something on the phone, do it. When they ask how to do it or to be shown, do not act: "
    "draw on the phone with the drawing lines and on=\"phone\" (they appear on the mirror) and let them tap. "
    "A grey phone picture with `withheld` means an app you may not see or touch is in front (banking, payments, "
    "passwords, or one the user's rules name): say so and stop. A locked phone: ask the user to unlock it. "
    "When the result says what this link cannot do (`lost`), do not try it. When the phone cannot be reached, tell the "
    "user the fix the result gives and do not retry. "
    "The user's finger on the phone pauses you, as their mouse does on the laptop. Share, Post, Send, Delete and Pay "
    "on the phone go as on the laptop: Do It asks, does it or refuses, as the user's Risky acts setting says."
)
```

### 2. `guide`

Anchor (replace):

```python
def guide(name: str = "", rules: str = "") -> str:
```

```python
    return (GUIDE + " " + signoff(name) + (f"\n\nAbout this desk:\n{profile}" if profile else "")
            + (f"\n\n{rules}" if rules else ""))
```

Change:

```python
def guide(name: str = "", rules: str = "", phone: bool = False) -> str:
```

```python
    return (GUIDE + " " + signoff(name) + (f"\n\nAbout this desk:\n{profile}" if profile else "")
            + (f"\n\n{PHONE_GUIDE}" if phone else "") + (f"\n\n{rules}" if rules else ""))
```

### 3. `ClaudeRunner.phone`, a new method after `rules`

Anchor (insert after):

```python
        session = getattr(self.host, "session", None)
        return session.safeguard.rules.prompt() if session is not None else ""
```

Change:

```python
    def phone(self) -> bool:
        """A phone is enabled for this session: the brain is told how to reach it."""
        return getattr(getattr(self.host, "session", None), "phone", None) is not None
```

### 4. `ClaudeRunner.command`

Anchor (replace):

```python
               "--append-system-prompt", guide(self.user, self.told)]
```

Change:

```python
               "--append-system-prompt", guide(self.user, self.told, self.phone())]
```

Why (1 to 4): the rationale's act-vs-guide split is prompt policy in `PHONE_GUIDE`, appended only with a phone. Only
consequences, the fence and a locked screen are enforced in code. The rules stay last, so nothing after them weighs
more. See Open question 3 on "linked" against "enabled".

### 5. `ClaudeRunner.exact`: phone phrases need a phone

Anchor (replace):

```python
        cmd = fastpath.again(cmd, self.scrolled, time.monotonic())
        return cmd if cmd and self.host.screen_ready() else None
```

Change:

```python
        cmd = fastpath.again(cmd, self.scrolled, time.monotonic())
        if cmd and cmd.on == "phone":
            return cmd if self.phone() else None  # "... on my phone" with no phone: the model says so
        return cmd if cmd and self.host.screen_ready() else None
```

### 6. `ClaudeRunner.act_locally`: post to the phone

Anchor (replace):

```python
            results = self.host.post(plan.op, lines=list(plan.lines), unlooked=True).result()
```

Change:

```python
            results = self.host.post(plan.op, lines=list(plan.lines), unlooked=True,
                                     **({"on": plan.on} if plan.on else {})).result()
```

Why (5, 6): the rationale's `fastpath.py: "... on my phone"`. A fast phone command takes the model's own path (the
grammar, the gate, the port) through `act`, with `on`.

---

## src/do_it/linux/app/fastpath.py (6 edits)

### 1. `Command.on`

Anchor (insert after, inside `class Command`):

```python
    done: str = ""
```

Change:

```python
    on: str = ""  # "phone": the words ended "on my phone"
```

### 2. `Plan.on`

Anchor (insert after, inside `class Plan`):

```python
    op: str = "act"  # the session operation the lines go to: "numbers" draws the badges of "show numbers"
```

Change:

```python
    on: str = ""  # "phone": the lines go to do_it_act(on="phone")
```

`Plan` already has `op` as its third field, so every phone `Plan` names `on=` by keyword.

### 3. The phone's phrases

Anchor (insert after):

```python
PRESS = re.compile(r"(?:press|hit) (?:the )?(.+?)(?: key)?")
```

Change:

```python
ON_PHONE = re.compile(r"(.+?) (?:on|in) (?:my|the) phone")
PHONE_KEYS = {"go back": "back", "back": "back", "go home": "home", "home": "home", "go to the home screen": "home",
              "home screen": "home", "recent apps": "recents", "show recent apps": "recents",
              "open recent apps": "recents", "recents": "recents"}
PHONE_DONE = {"back": "Went back on the phone", "home": "On the phone's home screen",
              "recents": "Showing the phone's recent apps"}
```

### 4. `match`: "... on my phone"

Anchor (insert after, inside `match`):

```python
    s = spoken(utterance)
    if not s:
        return labels(utterance)
```

Change:

```python
    if m := ON_PHONE.fullmatch(s):
        said = m.group(1)
        if said in PHONE_KEYS:
            return Command("key", PHONE_KEYS[said], on="phone")
        cmd = match(said)
        return replace(cmd, on="phone") if cmd and cmd.kind in ("scroll", "open") else None
```

### 5. `phone_plan`, a new function

Anchor (insert before):

```python
# ---------------------------------------------------------------- the desk
```

Change:

```python
def phone_plan(cmd: Command, size: tuple[int, int] | None, apps) -> Plan | None:
    """`plan` on the phone: its keys, a swipe in the middle of the phone picture, or open by the app's name there. None
    when the phone cannot settle it (no picture, not one app by that name): the model gets the words."""
    match cmd.kind:
        case "key":
            return Plan((cmd.value,), PHONE_DONE[cmd.value], on="phone")
        case "scroll" if size:
            dy = NOTCHES[cmd.size] * NOTCH * (1 if cmd.value == "down" else -1)
            return Plan((f"scroll {size[0] // 2} {size[1] // 2} 0 {dy}",), f"Scrolled {cmd.value} on the phone",
                        on="phone")
        case "open":
            from ...phone.apps import resolve

            hits = resolve(cmd.value, apps)
            if len(hits) != 1:
                return None
            return Plan((f"open {quote(hits[0].package)}",), f"Opened {hits[0].named()} on the phone", on="phone")
    return None
```

### 6. `look`: read the phone for a phone command

Anchor (insert before, inside `look`):

```python
    from .. import hyprland
    from ..launch import read_entries
```

Change:

```python
    if cmd.on == "phone":
        phone = host.session.phone
        frame = phone.look().frame if cmd.kind == "scroll" else None
        return phone_plan(cmd, (frame.width, frame.height) if frame else None, phone.apps)
```

Why (1 to 6): the rationale's fast phrases. Today an utterance ending "on my phone" either returns None (extra words,
and "on" and "my" are in NOT_A_NAME) or becomes a `labels` click on a laptop control named "... on my phone". A
control of that name is unlikely (a guess, not measured), so such words reach the model today. With the new branch
they become a phone command, and edit 5 in brains.py sends them back to the model when no phone is enabled. The
recursive `match(said)` keeps only `scroll` and `open`, so a `url`, `labels` or `numbers` command never runs on the
phone. `look` already runs on the fast path's own thread, so the blocking `Phone.look` is allowed there. An unlinked
phone raises `Unavailable`, which `act_locally` already turns into "hand the words to the model".

---

## src/do_it/news.py (3 edits)

### 1. `PhoneStatus`, a snapshot item

Anchor (insert after):

```python
@dataclass(frozen=True)
class ChecksOff:
    on: bool
```

Change:

```python
@dataclass(frozen=True)
class PhoneStatus:
    """The phone's one status line (snapshot): "Phone connected", "Phone: no phone is connected"; "" for none."""
    text: str
```

### 2. The `News` union

Anchor (replace):

```python
News = Union[Requested, Thinking, Planned, Said, Finished, Failed, Halted, Idle, Voice, Speaking, Asking, ChecksOff,
             Cut, Note, You]
```

Change:

```python
News = Union[Requested, Thinking, Planned, Said, Finished, Failed, Halted, Idle, Voice, Speaking, Asking, ChecksOff,
             PhoneStatus, Cut, Note, You]
```

### 3. `on_phone`

Anchor (insert before):

```python
def halted(t: Transition) -> Halted | None:
```

Change:

```python
PHONE_KEYS = {"home": "Pressed Home", "back": "Pressed Back", "recents": "Pressed Recents"}


def on_phone(line: str) -> str:
    """`plain` for a line run on the phone: "Clicked Share on the phone", "Pressed Back on the phone"; "" as `plain`."""
    said = PHONE_KEYS.get(line.strip().lower()) or plain(line)
    return f"{said} on the phone" if said else ""
```

Why (1 to 3): the rationale's "on the phone" wording plus a phone status line. "Pressed" is already in the tag's
present-tense table, so the island reads "Pressing Back on the phone" with no change to `ink/tag.py`. `open` and
`transfer` stay unshown, as the laptop's `open` is today (Open question 12).

---

## src/do_it/island/model.py (5 edits)

### 1. Import

Anchor (replace):

```python
from ..news import (Asking, Card, ChecksOff, Cut, Failed, Finished, Halted, Idle, IslandFacts, News, Note, Planned,
                    Requested, Said, Speaking, Thinking, Voice, You)
```

Change:

```python
from ..news import (Asking, Card, ChecksOff, Cut, Failed, Finished, Halted, Idle, IslandFacts, News, Note, PhoneStatus,
                    Planned, Requested, Said, Speaking, Thinking, Voice, You)
```

### 2. `IslandModel.phone`

Anchor (replace):

```python
    speaking: bool = False
    checks_off: bool = False
    hovered: bool = False  # the pointer is on the island
```

Change:

```python
    speaking: bool = False
    checks_off: bool = False
    phone: str = ""  # PhoneStatus.text
    hovered: bool = False  # the pointer is on the island
```

### 3. `Look.phone`

Anchor (insert after):

```python
    checks_off: bool = False  # the striped "Checks off" mark, on every face while on
```

Change:

```python
    phone: str = ""  # the phone's status line, on every face; the panel shows it
```

### 4. `reduce`

Anchor (insert after):

```python
        case ChecksOff(on):
            return replace(m, checks_off=on)
```

Change:

```python
        case PhoneStatus(text):
            return replace(m, phone=text)
```

### 5. `look`

Anchor (replace):

```python
    base = dict(level=level, speaking=m.speaking, checks_off=m.checks_off)
```

```python
            return Look(Face.STOPPED, "Stopped", STOPPED_LINE, level=level, checks_off=m.checks_off)
        return Look(Face.PAUSED, "Paused", PAUSED_LINE, level=level, checks_off=m.checks_off)
```

```python
    return replace(HIDDEN, checks_off=m.checks_off)
```

Change:

```python
    base = dict(level=level, speaking=m.speaking, checks_off=m.checks_off, phone=m.phone)
```

```python
            return Look(Face.STOPPED, "Stopped", STOPPED_LINE, level=level, checks_off=m.checks_off, phone=m.phone)
        return Look(Face.PAUSED, "Paused", PAUSED_LINE, level=level, checks_off=m.checks_off, phone=m.phone)
```

```python
    return replace(HIDDEN, checks_off=m.checks_off, phone=m.phone)
```

Why (1 to 5): the status line travels the way "Checks off" does: a snapshot item, a model field, and a `Look` field on
every face. `reduce` ends in `assert_never`, so the new item must have its case. With no phone it stays `""`.

## src/do_it/linux/app/panel.py (2 edits)

### 1. `StatusBar.__init__`: the label

Anchor (replace):

```python
        for child in (mark, text, self.checks, self.stop_revealer):
```

Change:

```python
        self.phone = Gtk.Label(visible=False, valign=Gtk.Align.CENTER)
        self.phone.add_css_class("dim-label")
        for child in (mark, text, self.phone, self.checks, self.stop_revealer):
```

### 2. `PanelWindow.show`

Anchor (insert after):

```python
        self.status.checks.set_visible(look.checks_off)
```

Change:

```python
        self.status.phone.set_label(look.phone)
        self.status.phone.set_visible(bool(look.phone))
```

Why: the phone status line sits beside the "Checks off" mark. The compact island stays as it is.

---

## Settings: the "Phone" toggle

### src/do_it/linux/app/state.py (1 edit): `Settings.phone`

Anchor (insert after):

```python
    rules: list = field(default_factory=list)  # the user's own rules: {"text": "Never open my WhatsApp", "on": true}
```

Change:

```python
    phone: bool = False  # Do It may see and use the user's Android phone over USB (config phone_enabled)
```

### src/do_it/linux/app/preferences.py (2 edits)

1. `SettingsWindow.__init__`. Anchor (insert after):

```python
        self.rule_rows: list[Adw.ActionRow] = []
        self._show_rules()
```

Change:

```python
        self.phone = Adw.SwitchRow(title="Phone", active=s.phone,
                                   subtitle=f"{APP_NAME} may see and use your Android phone, plugged in by USB with USB "
                                            "debugging on. Banking, payments and passwords stay off limits.")
        self.phone.connect("notify::active", lambda row, _: self._change(phone=row.get_active()))
        devices = Adw.PreferencesGroup(title="Phone")
        devices.add(self.phone)
```

2. The page. Anchor (replace):

```python
        for group in (careful, self.yours, listening, thinking, you, keys, shortcuts):  # what it may do comes first
```

Change:

```python
        for group in (careful, self.yours, devices, listening, thinking, you, keys, shortcuts):  # what it may do comes first
```

### src/do_it/linux/app/ui.py (2 edits)

1. `RealBackends.runner`: the host's config. Anchor (replace):

```python
            self.host = self.host or Host(on_escape=self.escaped, ink=self.ink, tell=self.tell, island=self.island,
                                          aimed=self.aimed)
```

Change:

```python
            self.host = self.host or Host(cfg=load_config(overrides={"phone_enabled": self.settings.phone}),
                                          on_escape=self.escaped, ink=self.ink, tell=self.tell, island=self.island,
                                          aimed=self.aimed)
```

2. `DoItApp.understood`: the phone's apps. Anchor (replace):

```python
        return compile_rules(self.settings.rules, self.known or ())
```

Change:

```python
        phone = getattr(getattr(getattr(self._backends, "host", None), "session", None), "phone", None)
        extra = []
        if phone is not None and phone.apps:
            from ...phone.apps import known

            extra = known(phone.apps)
        return compile_rules(self.settings.rules, [*(self.known or ()), *extra])
```

Why (Settings): the rationale's Settings "Phone" toggle, bound to `cfg.phone_enabled`. The Host builds its Session
inside `Host.__init__`, so the value must be in the config passed to it. Setting it later on `host.cfg` would be too
late. `_change` goes through `DoItApp.change`, which drops the built brains, so the next request builds a Host with the
phone on or off. `understood` keeps the phone's apps when the user edits a rule, so a rule about a phone-only app stays
enforced after the edit (session edit 11 does the same at link time).

---

## Wave 1c core edits: src/do_it/safety/consequence.py (2 edits)

### 1. `Where.kinds`: the phone's kinds

Anchor (insert after the `def` line, before `page = ...`):

```python
    @property
    def kinds(self) -> frozenset[str]:
        page = (BROWSER_ANY if BROWSER_CLASS.search(self.app) else BROWSER_TAIL).sub("", self.title)
```

Change:

```python
    @property
    def kinds(self) -> frozenset[str]:
        if self.device == "phone":  # the app in front on the phone: its package is its kind
            from ..phone.apps import PHONE_KINDS  # lazy: do_it.phone.apps imports this module

            return frozenset({PHONE_KINDS[self.app]} if self.app in PHONE_KINDS else ())
        page = (BROWSER_ANY if BROWSER_CLASS.search(self.app) else BROWSER_TAIL).sub("", self.title)
```

Why: the rationale's `PHONE_KINDS` (package to feed, chat, mail) makes Instagram on the phone a feed window and
WhatsApp a chat, so tier 1 and tier 2 treat them as on the laptop. Laptop windows have `device == ""` and skip this.

### 2. `judge`: the phone's consequence words

Anchor (insert between):

```python
            place = look()
            for kind, (consequence, pattern) in IN_A_KIND.items():
```

Change:

```python
            place = look()
            if place.device == "phone":  # the phone's own words for an act with consequences ("Share", "Add to story")
                from ..phone.apps import PHONE_CONSEQUENCE

                for consequence, pattern in PHONE_CONSEQUENCE.items():
                    if pattern.search(label.strip()):
                        return _ask(consequence, describe(cmd), place)
            for kind, (consequence, pattern) in IN_A_KIND.items():
```

Why: the rationale's phone vocabulary (Share, Share to, Post, Publish, Upload, Add to story, Send, Delete, Discard,
Remove, Pay, Boost, Promote) applies only when `device == "phone"`. `LABELS` still runs first for both devices. The
import is lazy because `do_it.phone.apps` imports `Consequence` from this module. By the time `judge` runs, both modules
are loaded, so there is no cycle at import time. The first call imports the whole `do_it.phone` package (its
`__init__` loads `phone.py`), which is one reason `phone.py` must import `server.dispatch` lazily.

---

## Not edited, on purpose

- `island_mask`: phone frames never show the island, and the phone's withheld frame is made by `Phone` (the fence).
- `ensure_capture` and `first_frame` in `Session.call`: they still run for `on="phone"` (Open question 9).
- `linux/guard.py`: the mirror is already refused through `"scrcpy"`'s place in `DEFAULT_PROTECTED_APPS`, and
  load_config adds a config file's list to the defaults, so no config drops it. The phone's own guard is
  `apps.refusal`, inside the package.
- `live/` and `Session.live_start`: Gemini Live wiring is rejected for now in the rationale. `live_act` calls
  `batch(lines, by=...)`, so `on` defaults to the laptop.
- `consequence.says` and `rules.named`: the button-name check compares an AT-SPI name with the model's label. The phone
  gate's `read_control` returns `Control()`, whose empty name skips that check, so `says` needs no phone words.
- `Session.place`, `Session.show_numbers` and the `numbers` op: laptop only. The grammar refuses `click @"Name"` on
  the phone (commands.py edit 4), so `place` finds no named click in a phone batch.

## Open questions

1. A dead `TouchWatch` (`Caps.touches` False). The rationale does not say whether phone input is then refused, or the
   model is only told. A dead watch means a takeover on the glass is not seen, much as the laptop's
   `Source.WATCHER_DIED` makes the session deaf. Refusing is the safer choice. Telling is the more usable one.
2. Resolved in wave 0: load_config makes `protected_apps` the defaults plus the config's list, so a user config can
   no longer drop `"scrcpy"`. No session edit is needed.
3. "Appended only when a phone is linked". Claude Code gets its system prompt once, at spawn, and the phone links
   lazily on the first `on="phone"` call. So the edits above append `PHONE_GUIDE` when the phone is enabled. Linking at
   spawn instead would add an adb round trip and a mirror window to every app start.
4. Resolved in wave 0: `Phone.look(settle=True)` waits for the screen to go quiet after the last phone act, and
   `observe_phone(settle)` passes it (session edits 11 and 12).
5. The stdio MCP server (`do-it mcp`, forwarding to the app's socket) decides whether to describe `on` from the config
   file, not from the app's Settings toggle. An external client then sees no phone even when the app has one.
6. Settings against the config file. Edit (ui.py 1) makes the Settings toggle win over `phone_enabled` in the config
   file inside the app. `do-it mcp --live` reads the config file only.
7. Masking the mirror in laptop frames (session edit 9) is not in the rationale. It depends on Hyprland
   (`self.stacked`), and on the mirror's class being `scrcpy`, which `_mirror.SCRCPY_CLASS` marks as unverified. On KDE
   the mirror stays visible in laptop frames. The same unverified class decides whether the laptop guard refuses the
   mirror at all.
8. With no mirror on screen, the Yes card for a phone act has nowhere to ring its target (`point_of` returns None). The
   rationale does not say whether a consequence on the phone is then refused, as with no overlay (`NO_OVERLAY`), or
   asked with an unanchored card.
9. `Session.call` still runs `ensure_capture` and `first_frame` for `on="phone"`. On a desktop with a screen-share
   dialog, a phone-only first call waits for it. Skipping them for the phone would change `call`'s prologue.
10. The rules recompile (session edit 11) rebuilds items from `Rule.text` and `Rule.on`. `understand` already cleans and
    caps the text, so this should match the saved items. A Settings edit that lands between reading the rules and
    `use_rules` is lost until the next edit.
11. The fast path can open a phone app only after the first link, because `Phone.apps` is empty before it. "Open
    Instagram on my phone" goes to the model until then.
12. Island wording for `open` and `transfer` on the phone. They stay unshown, as the laptop's `open` is today. Showing
    "Opening Instagram on the phone" would need a present-tense entry in `ink/tag.py`. An entry like "Opened" or
    "Sent" would also match laptop labels such as "Sent Items".
13. Live mode (Gemini) gets no `on` and no `PHONE_GUIDE` now. A Live session cannot reach the phone until that wiring
    lands.
14. `open "https://..."` on the phone. The laptop's `open` takes a web address now, and the edits above refuse one on
    the phone, because `Phone.op` resolves app names only. Opening a link on the phone (a VIEW intent over adb) is
    small but is not in the rationale.
15. The 80-act checkpoint (`Session.checkpoint`) counts phone acts with laptop acts, and anchors its card with the
    laptop's newest frame. That seems right for one request across two devices, but the card then shows on the laptop
    while the user may be watching the mirror.
