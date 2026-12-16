# Do It on Linux

Everything the [README](../README.md) leaves out: what works on which desktop, the one-time setup, the app in detail, and how to check it on your machine. The safeguard has [its own page](safety.md); the command line and the MCP server are in [cli.md](cli.md).

## What works where

| | X11 | Wayland: KDE Plasma, GNOME | Wayland: Hyprland |
|---|---|---|---|
| Screen capture | `mss` | PipeWire stream from the ScreenCast portal, else `spectacle`, `grim`, `gnome-screenshot` or the Screenshot portal | same, through `xdg-desktop-portal-hyprland`, else `grim` |
| Clicks and keys (`--live`) | XTEST | RemoteDesktop portal | Hyprland's virtual pointer and keyboard (no dialog) |
| Esc twice, stop on touch | evdev, else XRecord | evdev | evdev |
| Never touch protected apps (`protected_apps`, Konsole by default) | not enforced | KDE: checked with KWin before every event. GNOME: not enforced | checked with Hyprland's IPC before every event |
| Accessibility (element under the pointer) | AT-SPI | AT-SPI (best effort: many Wayland apps do not know their screen position) | AT-SPI (best effort) |
| Display layout | RandR | `kscreen-doctor`, `wlr-randr`, else XWayland | `wlr-randr`, else XWayland |

**One-time setup.** `do-it doctor` checks each item and prints the fix for your desktop.

| What | Why | How |
|---|---|---|
| Read access to `/dev/input` | Esc twice and stop-on-touch. `--live` refuses to start without them | `sudo usermod -aG input $USER`, then log out and back in. Members of `input` can read every keyboard and mouse, so decide whether you trust that. On X11, XRecord works without it |
| PipeWire GStreamer plugin (Wayland, optional) | continuous capture instead of one screenshot per frame (about 0.5 s each) | Arch `gst-plugin-pipewire`, Debian/Ubuntu `gstreamer1.0-pipewire`, Fedora `pipewire-gstreamer` |
| Allow the portal dialog (Wayland) | the first `--live` run asks to share the screen and control input | allow it once; the grant is stored in `~/.local/state/do-it/portal.json` until you revoke it |
| Accessibility on (optional) | lets apps publish their controls over AT-SPI | `busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true`, then restart your apps |
| PortAudio (optional) | `--voice` from the microphone | `pip install -e ".[voice]"` plus your distribution's `portaudio` package |

**Keys.** The planner is told it drives a Linux desktop: `ctrl` shortcuts, `super` for the launcher, `alt+tab`. Key names are `ctrl`, `alt`, `shift` and `super` (`cmd` also means Super). Typed text and shortcuts follow your keyboard layout.

**Drive it from Claude Code (no API key).** With a Claude subscription, Claude Code itself can be the model: it looks at the screen and sends the clicks through Do It's safeguard.

```bash
claude mcp add do-it -- "$PWD/.venv/bin/do-it" mcp --live
```


Start a new Claude Code session and ask it to use do-it. `--live` needs the `input` group, like `run --live`. Esc twice ends driving until you reconnect the server (`/mcp`), a click or key press of yours cancels the step in progress (moving the mouse does not), and risky keys (quit, delete, lock, log out) wait for your yes on the app's island, so a plain `do-it mcp --live` with no app denies them (see [the safeguard](safety.md)). Without `--live` every command is a dry run.

## The desktop app

`do-it app` runs Do It as a desktop app (GTK4 and libadwaita through PyGObject: `pip install -e ".[app]"` on top of your distribution's `gtk4`, `libadwaita` and `gtk4-layer-shell`). It has five surfaces:

- **The island**, a capsule at the top centre of the screen (a `gtk4-layer-shell` surface, so it needs a Wayland compositor with layer-shell, such as Hyprland). It shows listening, thinking, the step in progress with its count, "Clicking by itself · N" while a standing order runs, a Yes/No question before a consequence, done, and a red "Stopped". Its Stop button stops everything. Without layer-shell (X11) there is no island; the tray and the panel show the same state.
- **Do It's cursor**: a yellow cursor that glides to each target and ripples on a click, with a name tag beside it ("Clicking Send", "Clicking by itself", "Stopped. It is yours."). Your own pointer is borrowed for a few milliseconds per click and put back where you left it; GTK 4 buttons are pressed through accessibility without touching it.
- **The panel**, a chat where each request is a path of steps, with a text entry and a mic button. A correction forks the path and leaves what was cut beside it, struck through.
- **Settings**: the brain, the speech language and engine, Always listening, Speak answers, risky acts and keys.
- **The tray icon** (a StatusNotifierItem: quickshell, waybar, KDE, or GNOME with the AppIndicator extension).

A first run shows three skippable screens: the mic, how to talk, and a first thing to say.

**Brains.** *Claude* (the default) runs one `claude -p` process on your own Claude Code login, with Do It's MCP tools (`do_it_observe`, `do_it_act`, `do_it_stop`); no API key. *Gemini Live* is the realtime voice and screen mode and needs a Gemini API key (Settings, stored in `~/.do-it/app.json`, readable only by you, or `GEMINI_API_KEY` / `GOOGLE_API_KEY` in the environment).

**Speech.** The mic is read with `pw-record` (or `parec`). Speech goes to Sarvam or Deepgram when `SARVAM_API_KEY` or `DEEPGRAM_API_KEY` is set and takes your language, else it is transcribed on this computer with faster-whisper (`pip install -e ".[voice-local]"`). Settings has the language: English, Auto-detect, Hindi, Gujarati, Marathi, Tamil, Telugu, Kannada, Bengali, Malayalam and Punjabi. With a Deepgram key and Always listening on, the words stream while you speak.

**Always listening.** The mic stays open: what you say starts a task, and what you say while it works steers it (your words go to the same Claude Code conversation at once, the rest of the batch it was acting on is cut, a repeating order ends so it reads them). The talk key then stops Do It while it works and mutes or unmutes the mic when it is idle. A stop drops everything you said before it. Confirming a send or a delete never comes from speech.

**Corrections.** Say "open Firefox... no, do Chromium instead" and the second sentence cuts what Do It was doing: no event is sent after it, held keys and buttons are let go, and Claude is told which lines of its batch ran and which were cut, so it redirects from there.

**Simple commands skip the model.** Exact phrases run at once with no model turn: "scroll down" (also "a little", "a lot", "more", and Hinglish "neeche scroll karo"), "go to workspace 3", "close window", "full screen", "press enter", "undo", "copy", "paste", "select all", "new tab", "close tab", "next tab", and "open firefox" / "switch to firefox" for an installed app. They take the model's own path through the safeguard. Anything with extra words, a question or a "don't" goes to the model.

**Opening and switching apps.** The act lines `open "app"` and `focus "app or window title"` do it in one step. `open` matches the installed desktop entries by name, generic name, command or id ("chrome" finds Chromium when no Chrome is installed), starts that entry and waits for its window; several matches start nothing and are listed. `focus` raises the window with Hyprland `focuswindow`. Apps in `protected_apps` are refused by both, and `open` never starts a terminal emulator.

**Knows your desk.** Before it looks at the screen the model gets a short profile of this machine: Hyprland binds and workspaces, the windows on each, and the installed apps. `do-it profile` prints exactly what it gets. Only read-only, non-secret sources are used: never the environment, `.env`, other home files, a bind's command, the hostname or the user name.

**Spoken answers.** **Speak answers** in Settings reads aloud Claude's final answer, an error, or the question it is waiting on (never the steps). It is off by default, because the text is sent to Deepgram (English, Aura 2) or Sarvam (Indian languages, Bulbul) and uses your credit. Playback is `pw-play` (or `pacat`). While it speaks, and for 0.3 s after, the mic hears silence, so it never takes its own voice for you.

### Key binds

Push to talk works from a key bind. A second `do-it app --talk-start` hands the command to the running app over D-Bus; `--talk-stop`, `--toggle-panel`, `--stop`, `--confirm` and `--quit` work the same way, and `--talk-start` and `--toggle-panel` also start the app if it is not running.

Hyprland 0.57 (Lua config, `hyprland.lua`):

```lua
hl.bind("SUPER + Z", hl.dsp.exec_cmd("do-it app --talk-start"))
hl.bind("SUPER + Z", hl.dsp.exec_cmd("do-it app --talk-stop"), { release = true })
```

Older Hyprland (`hyprland.conf`):

```ini
bind = SUPER, Z, exec, do-it app --talk-start
bindr = SUPER, Z, exec, do-it app --talk-stop
```

Use the full path (`$PWD/.venv/bin/do-it`) if `do-it` is not on your `PATH`. Esc twice and the island's Stop button need no bind.

**Check it on your desktop.** `.venv/bin/python scripts/live_check.py` opens a test window, clicks, types and scrolls inside it, checks that Do It's own input is not mistaken for yours, and asks you to press Esc twice. Each check prints PASS or FAIL.

**Known limit.** On KDE Wayland, characters outside your keyboard layout (for example `ü` on a US layout) reach native Wayland apps; the X11 test window under XWayland dropped them. On Hyprland they reach X11 apps too (checked with GTK under XWayland). Tk 9 windows drop them everywhere: the key arrives, Tk gives it no character. Plain ASCII works in all of these.

**Not on Linux yet.** Other wlroots compositors (sway, river) have no RemoteDesktop portal and are not wired to the virtual input protocols yet, so `--live` there needs an X11 session.
