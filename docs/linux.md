# Do It on Linux

Everything the [README](../README.md) leaves out: what works on which desktop, the one-time setup, the app in detail, and how to check it on your machine. The safeguard has [its own page](safety.md); the command line and the MCP server are in [cli.md](cli.md).

## What works where

| | X11 | Wayland: KDE Plasma | Wayland: GNOME | Wayland: Hyprland |
|---|---|---|---|
| Screen capture | `mss` | PipeWire stream from the ScreenCast portal, else `spectacle`, `grim` or the Screenshot portal | PipeWire stream from the ScreenCast portal, else `gnome-screenshot` or the Screenshot portal | same, through `xdg-desktop-portal-hyprland`, else `grim` |
| Clicks and keys (`--live`) | XTEST | RemoteDesktop portal | RemoteDesktop portal | Hyprland's virtual pointer and keyboard (no dialog) |
| Esc twice, stop on touch | evdev, else XRecord | evdev | evdev | evdev |
| Never touch protected apps (`protected_apps`, Konsole by default) | not enforced | checked with KWin before every event | not enforced | checked with Hyprland's IPC before every event |
| Accessibility (element under the pointer) | AT-SPI | AT-SPI (best effort: many Wayland apps do not know their screen position) | AT-SPI (best effort: many Wayland apps do not know their screen position) | AT-SPI (best effort) |
| Display layout | RandR | `kscreen-doctor`, `wlr-randr`, else XWayland | `wlr-randr`, else XWayland | `wlr-randr`, else XWayland |
| The island, ink & phone mirror (`do-it app`) | panel and tray only (no layer-shell) | `gtk4-layer-shell` (KWin blurs behind it, floats above Plasma panels); KWin mirror placement | panel and tray only (no `gtk4-layer-shell`) | `gtk4-layer-shell` (Hyprland blurs behind it, floats above docks); Hyprland mirror placement |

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

- **The island**, a see-through glass capsule at the bottom centre of the screen, just above a panel or dock (a `gtk4-layer-shell` surface, so it needs a Wayland compositor with layer-shell, such as Hyprland or KDE Plasma / KWin; the compositor blurs what is behind it, through GTK 4.24's ext-background-effect-v1, with no compositor rule to add; without that blur the glass is frosty instead). On both Hyprland and KDE Plasma it tracks the focused monitor and floats above any bottom panel or dock. It turns dark over dark windows and light over bright ones, read from the screen just around it in the frames Do It already captures; before there is a frame it follows the desktop's dark or light preference. It shows listening, thinking, the step in progress with its count, "Clicking by itself · N" while a standing order runs, a Yes/No question before a consequence, done, and a red "Stopped". Its Stop button stops everything. Without layer-shell (X11 or GNOME) there is no island; the tray and the panel show the same state.
- **Do It's cursor**: a yellow cursor that glides to each target and ripples on a click, with a name tag beside it ("Clicking Send", "Clicking by itself", "Stopped. It is yours."). Your own pointer is borrowed for a few milliseconds per click and put back where you left it; GTK 4 buttons are pressed through accessibility without touching it.
- **The panel**, a chat where each request is a path of steps, with a text entry and a mic button. A correction forks the path and leaves what was cut beside it, struck through.
- **Settings**: the brain, the speech language and engine, Always listening, Speak answers, risky acts and keys.
- **The tray icon** (a StatusNotifierItem: quickshell, waybar, KDE, or GNOME with the AppIndicator extension).

A first run shows three skippable screens: the mic, how to talk, and a first thing to say.

**Brains.** *Claude* (the default) runs one `claude -p` process on your own Claude Code login, with Do It's MCP tools (`do_it_observe`, `do_it_act`, `do_it_stop`); no API key. *Gemini Live* is the realtime voice and screen mode and needs a Gemini API key (Settings, stored in `~/.do-it/app.json`, readable only by you, or `GEMINI_API_KEY` / `GOOGLE_API_KEY` in the environment).

**Claude's conversation.** Requests share one Claude Code conversation, so "now open the second result" works. Every screenshot stays in it, so it is closed after 20 idle minutes, or once a request's last model call read 120k tokens. The next request then starts a fresh conversation, and its first message carries two lines on the last three requests and how they ended. The process is replaced as soon as the conversation is closed, so the next request does not wait for a start-up. The conversation id is saved in `~/.do-it/app.json`. If it ended less than 30 minutes ago, the next start of the app resumes it. A stop forgets the saved id. `~/.do-it/app.log` gets one line per request with its tokens (input, output, cache read and written) and tool calls. `DO_IT_TIMING` gets the same as a `claude_usage` record. After every 80 acts in one request the island asks "80 steps so far. Keep going?". Going on takes a click on its Yes, as a send does. No, or no answer, stops the request, so a model that loops cannot use up your Claude allowance while you are away.

**Speech.** The mic is read with `pw-record` (or `parec`). Speech goes to Sarvam or Deepgram when `SARVAM_API_KEY` or `DEEPGRAM_API_KEY` is set and takes your language, else it is transcribed on this computer with faster-whisper (`pip install -e ".[voice-local]"`). Settings has the language: English, Auto-detect, Hindi, Gujarati, Marathi, Tamil, Telugu, Kannada, Bengali, Malayalam and Punjabi. With a Deepgram key and Always listening on, the words stream while you speak.

**Always listening.** The mic stays open: what you say starts a task, and what you say while it works steers it (your words go to the same Claude Code conversation at once, the rest of the batch it was acting on is cut, a repeating order ends so it reads them). The talk key then stops Do It while it works and mutes or unmutes the mic when it is idle. A stop drops everything you said before it. Confirming a send or a delete never comes from speech.

**What it ignores.** Words a speech engine makes of a cough or silence are dropped before they start a task or cut one: Whisper's "Thank you.", "you", "[BLANK_AUDIO]" and the like, and on any engine an utterance of only "um" or punctuation. Short commands such as "stop", "undo" and "yes" are never dropped. When nothing is running, a new task starts only from words that read as one: an instruction ("open…", "can you…"), a question to Do It ("why can't you…"), a correction ("no, …", "actually…", "…instead"), or words about your phone, laptop or screen. The start of every sentence and clause is checked, so "Yeah, hi. Can you close it?" counts. Within 30 seconds of Do It's answer, anything you say counts ("I don't understand", "the other window"). Words kept only for that reason do not reopen the window, and what follows their answer must read as a request, so a TV or video playing in the room cannot keep starting tasks. Narration or someone else's words ("she said click…") are ignored and only logged. This check is English only and applies only while idle: while a task runs, everything you say steers it, so dictation and corrections get through. **Wake word** in Settings, off by default, is for a shared room: only words that start with "Do It" count, and the name is taken off ("Do it, open Firefox"). Words that only say stop ("stop", "no, stop", "wait", "cancel", "never mind") count without it.

**Timing.** A pause of 400 ms ends a finished sentence and 900 ms one that stops short. When the words so far are a whole command ("scroll down", "stop", "open Firefox"), 300 ms ends them; words that cannot end there (a trailing "and", "then", "the", or an open quote) wait the 900 ms even after a full stop. When you start to speak while a batch acts, its next line waits for your words instead of running: a correction then cuts the batch at that line, and a cough or ignored words let it go on. The wait never passes 1.5 s, so a noisy room slows a batch but cannot freeze it. A repeating order's own clicks never wait.

**Corrections.** Say "open Firefox... no, do Chromium instead" and the second sentence cuts what Do It was doing: no event is sent after it, held keys and buttons are let go, and Claude is told which lines of its batch ran and which were cut, so it redirects from there.

**Simple commands skip the model.** Exact phrases run at once with no model turn: "scroll down" (also "a little", "a lot", "more", and Hinglish "neeche scroll karo"), "go to workspace 3", "close window", "full screen", "press enter", "undo", "copy", "paste", "select all", "new tab", "close tab", "next tab", and "open firefox" / "switch to firefox" for an installed app. They take the model's own path through the safeguard. Anything with extra words, a question or a "don't" goes to the model.

**Opening and switching apps.** The act lines `open "app"` and `focus "app or window title"` do it in one step. `open` matches the installed desktop entries by name, generic name, command or id ("chrome" finds Chromium when no Chrome is installed), starts that entry and waits for its window; several matches start nothing and are listed. `focus` raises the window with Hyprland `focuswindow`. Apps in `protected_apps` are refused by both, and `open` never starts a terminal emulator.

**Knows your desk.** Before it looks at the screen the model gets a short profile of this machine: Hyprland binds and workspaces or KDE Plasma global shortcuts and virtual desktops, the windows on each, and the installed apps. `do-it profile` prints exactly what it gets. Only read-only, non-secret sources are used: never the environment, `.env`, other home files, a bind's command, the hostname or the user name.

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

KDE Plasma (**System Settings -> Keyboard -> Shortcuts -> Add New -> Command or Script**):

- Add a shortcut (for example `Meta+Z`) running `do-it app --talk-start` and another shortcut (or a release/script wrapper) running `do-it app --talk-stop`, since Plasma command shortcuts trigger on key press. `--toggle-panel`, `--stop`, `--confirm` and `--quit` can be bound the same way, or you can invoke the app's `talk-toggle` action over D-Bus (`gdbus call --session --dest dev.doit.app --object-path /dev/doit/app --method org.gtk.Actions.Activate talk-toggle '[]' '{}'`).

Use the full path (`$PWD/.venv/bin/do-it`) if `do-it` is not on your `PATH`. Esc twice and the island's Stop button need no bind.

**Check it on your desktop.** `.venv/bin/python scripts/live_check.py` opens a test window, clicks, types and scrolls inside it, checks that Do It's own input is not mistaken for yours, and asks you to press Esc twice. Each check prints PASS or FAIL.

**Known limit.** On KDE Wayland, characters outside your keyboard layout (for example `ü` on a US layout) reach native Wayland apps; the X11 test window under XWayland dropped them. On Hyprland they reach X11 apps too (checked with GTK under XWayland). Tk 9 windows drop them everywhere: the key arrives, Tk gives it no character. Plain ASCII works in all of these.

**Not on Linux yet.** Other wlroots compositors (sway, river) have no RemoteDesktop portal and are not wired to the virtual input protocols yet, so `--live` there needs an X11 session.

## Phone

Do It can see and use an Android phone plugged in by USB, or over Wi-Fi with Wireless debugging: tap, swipe, type, open apps, and copy a photo or video from your laptop into the phone's gallery. It is off by default. Turn on **Phone** in Settings (from the app's next start), or set `phone_enabled = true` in `~/.config/do-it/config.toml` for `do-it mcp --live`. Then ask for it by name: "open Instagram on my phone", "send this video to my phone and make a reel of it".

**One-time setup.**

| What | How |
|---|---|
| `adb` and scrcpy 5.1 on the laptop | Arch `android-tools scrcpy`; other distributions: your package manager or [scrcpy's releases](https://github.com/Genymobile/scrcpy/releases) |
| USB debugging on the phone | Settings > About phone > Software information, tap Build number seven times, then Developer options > USB debugging. On a Samsung phone where it is greyed out, turn off **Auto Blocker** first (Settings > Security and privacy) |
| The Allow prompt | plug the phone in, unlock it, and tap **Allow** on "Allow USB debugging?" with Always allow ticked. Do It never answers this prompt for you |

**Over Wi-Fi.** With the phone on Wi-Fi, the laptop's USB-C port stays free for earphones. Android 11 and later pair over Wi-Fi with a code. You pair once per laptop, and you type the code yourself.

1. Put the phone and the laptop on the same Wi-Fi network.
2. On the phone, open Developer options > **Wireless debugging**, turn it on, and tap **Pair device with pairing code**. The phone shows a six-digit code and an IP address and port, such as `192.0.2.10:37099`.
3. On the laptop, run `adb pair 192.0.2.10:37099` in a terminal, with the address the phone shows and no code. adb asks `Enter pairing code:`, and you type the code there. A code typed on the command line would stay in your shell history. Do It never asks for the code and never types it.
4. Connect. adb connects a paired phone by itself when it sees the phone's Wireless debugging on the network (mDNS; adb 37 does this unless `ADB_MDNS_AUTO_CONNECT` says otherwise). If `adb devices` does not list the phone, run `adb connect 192.0.2.10:41234` with the **IP address & Port** at the top of the Wireless debugging screen. That port is not the pairing port.
5. Check that `adb devices` lists the phone, as `192.0.2.10:41234` or as `adb-<serial>-<letters>._adb-tls-connect._tcp`.

Android turns Wireless debugging off when the phone leaves that Wi-Fi network, and its port changes each time it is turned on. When the phone drops off, Do It asks adb to connect it again where its Wireless debugging listens now, and only for the phone it linked last. It retries at most every few seconds. If the phone still does not answer, Do It tells you to turn on Wireless debugging, with both on the same Wi-Fi. When the same phone is on USB and on Wi-Fi, Do It uses USB, which is faster. You can plug it in for a long `transfer` and unplug it for your earphones. Over Wi-Fi, Do It's picture of the phone and the mirror stream at 4 Mbps each with a long edge of at most 1280 pixels, instead of USB's 8 Mbps and 1600 pixels, so expect a little more lag. Two different phones at once are still one too many: `adb disconnect <address>` drops the one Do It should not use.

**The less safe way.** With the phone plugged in by USB, `adb tcpip 5555`, then unplugging it and running `adb connect <phone-ip>:5555`, also works and needs no pairing. It opens adb on port 5555 to every device on that network, unencrypted, until the phone restarts. Only the Allow prompt stands between another device on that network and your phone. Do It never runs it. Prefer Wireless debugging.

If the phone is not ready, Do It says why and what to do ("unlock the phone and tap Allow...") instead of retrying. With the phone linked, a mirror of its screen opens near the top right of your screen on Hyprland and KDE Plasma (up to 120 fps over USB and 60 fps over Wi-Fi, with OpenGL, zero video buffer and `SDL_RENDER_VSYNC=0`), floating, pinned across desktops, borderless, kept above other windows (with rounded corners on Hyprland) and your phone's name in a small pill just above it; that is where you watch it work. Ask Do It to close the mirror and it does (`mirror off`); ask again and it comes back (`mirror on`). Ask it to put the mirror on the left, in the middle or on the right of your screen and it moves it there (`mirror left`, `mirror center`, `mirror right`), with the name pill above it; the mirror comes back on that side when it is shown again. Drawing on the phone opens it again too.

**What it does on the phone.** Taps, double taps, long presses, swipes and slow drags (a video's trim handles), interactive UI controls listed via Android accessibility (`uiautomator dump`, so `click @"Name"` taps phone buttons by name and password fields are detected), typing in any language and emoji (each text goes in as one paste, so it lands whole; it stays in the phone's clipboard), `press ctrl+a` to select a text field's text (then `press backspace` clears it), Home, Back and Recents, `open "App"` by the name on your phone, and `transfer "~/Videos/goa.mp4"`, which copies a photo, video or music file from your home folder into the phone's Movies/Do It folder, where the gallery and Instagram's picker find it. `transfer clipboard` sends the picture you copied on the laptop (it needs `wl-paste`, from wl-clipboard): it is saved in ~/Pictures/Do It first, then sent the same way. When the phone's screen stays completely static on a live stream, Do It falls back to a masked `screencap` instead of reporting no picture. Posting, sharing, sending, deleting and paying follow Risky acts, the same as on the laptop: a card waits for your Yes on the island, with its ring drawn round the button on the mirror. Ask "how do I..." and it draws on the mirror for you to tap yourself. "Go back on my phone", "go home on my phone" and "scroll down on my phone" skip the model.

If Do It's own link to the phone cannot start, it falls back to plain `adb`: each look is a screenshot of about a second, a long press cannot be held, and only plain ASCII can be typed. The model is told so.

**What it never touches.** Banking, payment, wallet, password and authenticator apps, and the security pages of Settings: while one is in front the model gets a grey picture and every tap, key and `open` is refused. Your own rules in Settings apply to the phone's apps too ("Never open WhatsApp"). A locked phone, or an app Do It cannot tell, is refused. `transfer` sends nothing from a hidden folder, nothing your rules cover, and no file or folder whose name holds a secret. From the laptop side, the mirror window is a protected app: Do It never clicks or types into it, and it is masked out of the laptop pictures the model sees.

**Stopping it.** Esc twice, the island's Stop button or the talk key lift its finger off the phone at once, and nothing more is sent. Touching the phone's screen while Do It is working on it (or in the 3 seconds after) is a takeover, as moving your mouse is on the laptop; using your phone at any other time is not. If Do It cannot see your finger on the phone, it refuses to touch the phone (drawing and `transfer` still work) and asks you to plug the phone in again.
