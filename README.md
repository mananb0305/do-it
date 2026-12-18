<h1 align="center">Do It</h1>

<p align="center"><b>Talk to your Linux desktop. It does it.</b></p>

<p align="center">
  <a href="https://mananb0305.github.io/do-it/"><img src="https://img.shields.io/badge/demo-live%20site-111827?logo=githubpages&logoColor=white" alt="Live Demo Site"></a>
  <a href="https://github.com/mananb0305/do-it/actions/workflows/ci.yml"><img src="https://github.com/mananb0305/do-it/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776ab?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Linux-Hyprland%20%7C%20KDE%20Plasma%20%7C%20Wayland%20%7C%20X11-black?logo=linux&logoColor=white" alt="Linux: Hyprland, KDE Plasma, Wayland, X11">
</p>

<p align="center">
  <a href="docs/media/do-it-click-grid.mp4"><img src="docs/media/do-it-demo.gif" alt="Do It in a real-time, one-take recording: the user says &quot;click the lit square as fast as you can until the timer ends&quot;, Claude plans it in one turn, arms a standing order, and Do It clicks each new blue square by itself with no AI call per click." width="860"></a>
  <br>
  <sub>One take, real time. <a href="docs/media/do-it-click-grid.mp4">Watch the full 82 s video with sound</a>: 712 clicks a minute, 0 misses, while screen-recording.<br>Recorded with an earlier build, where the status sat in a corner pill; it now lives in the island at the bottom centre.</sub>
</p>

<p align="center">
  <a href="https://mananb0305.github.io/do-it/">Live demo site</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#kde-plasma-and-hyprland">KDE Plasma &amp; Hyprland</a> ·
  <a href="#phone">Phone</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#safety-and-privacy">Safety</a> ·
  <a href="#how-do-it-compares">Compare</a> ·
  <a href="#docs">Docs</a>
</p>

Do It is a voice and screen agent for the Linux desktop. Say what you want; it looks at your screen, plans with **Claude Code** on your own Claude subscription (or **Gemini Live**), and clicks, types, scrolls, and switches apps for you.

It auto-detects **Hyprland** and **KDE Plasma 6 Wayland**, also works on other Wayland desktops and X11, and stops the moment you press `Esc` twice or click. Your own mouse stays free while it works.

## Features

<p align="center">
  <img src="docs/media/do-it-island-faces.png" alt="The Do It island in seven states: Listening; Thinking, looking in Downloads; Typing lo-fi, step 2 of 3; Clicking by itself, 342 clicks; Done, opened Downloads; a red Stopped, nothing is held down; and a Waiting for you card asking Send this? with No and Yes buttons." width="860">
</p>

- **The island.** A see-through glass capsule, dark over dark windows and light over bright ones, at the bottom centre of your screen, just above the panel or dock, shows what Do It is doing: your words as you say them (the apps and things you name in blue), thinking, the step in progress and how far along it is, "Clicking by itself · N" while it repeats something, a Yes/No question before anything risky, done, and a red Stopped. Long answers wrap to a few lines and stay up long enough to read; hover to keep one open, click to dismiss it.
- **Your pointer stays free.** Do It draws its own yellow cursor that glides to each target and ripples when it clicks. Buttons in apps that support accessibility (GTK 4) are pressed directly, without touching your pointer. Everything else borrows your real pointer for a few milliseconds, once your hand is still, and puts it back exactly where you left it.
- **Your Claude subscription is the brain.** By default Do It runs Claude Code on your own login and gives it three tools over MCP: look, act, stop. No API key. Requests share one conversation, so "now open the second result" works; it starts fresh after 20 idle minutes or once it grows large, picks up again if you restart within 30 minutes, and asks "Keep going?" every 80 steps so a loop cannot use up your allowance. Switch to Gemini Live for a realtime voice that talks back.
- **Speech in your language.** Deepgram for fast streaming English, Sarvam for Hindi, Gujarati, Marathi, Tamil, Telugu, Kannada, Bengali, Malayalam, and Punjabi, or Whisper on your own machine (`faster-whisper`) with no key at all.
- **Always listening, or push to talk.** Hold a key to talk, or leave the mic open and just speak. A DC-offset filter handles noisy laptop mics, coughs and stray chatter are ignored while idle (turn on **Wake word** to wait for "Do It"; "stop" always works), and a plain spoken "yes" answers an open confirmation card. Talk while it works to steer it: "open Firefox... no, Chromium instead" cuts what it was doing and redirects, and the moment you start talking its next act waits up to 1.5 s to hear you.
- **Fast from your last word.** Transcription starts during your pause, so the request leaves sooner, and a short command such as "scroll down" goes after 300 ms of quiet.
- **Instant simple commands.** "Scroll down", "switch to workspace 3", "close window", "new tab", "undo" run the moment the words are heard, with no model call.
- **Click by name.** "Click Save" runs with no model, in under 50 ms from your words to the press, when exactly one control in the window in front has that name (GTK and Qt apps on Hyprland and KDE Plasma, and Chromium with `--force-renderer-accessibility`; `do-it doctor` says how). Say "show numbers" to badge every control, then "click 7". On a linked Android phone, Do It reads interactive UI controls too so `click @"Name"` taps phone buttons by name. "Go to example.com" opens the page in the browser you use.
- **Repeats by itself.** For one step done over and over (a click game, a key pressed on every change), the model arms a *standing order* (`reflex`) and Do It watches the screen at up to 30 frames a second and acts with no model turn per action. That is how it reaches 875 clicks a minute.
- **Knows your desk.** It reads your Hyprland binds or KDE Plasma shortcuts, workspaces / virtual desktops, and windows, opens or focuses apps by name ("open Spotify", "switch to Firefox") in one step instead of typing into a launcher, and keeps apps it opens in its own workspace so windows never land under the phone mirror or beside protected apps.
- **Draws to teach.** Ask how to do something and it circles, points, highlights, and labels on screen, one step at a time, without clicking anything.
- **Watches for a moment.** "Take the photo when we both smile" arms an order that asks a vision model about part of the screen and presses the shutter once it is true (needs a Gemini key).
- **Doesn't click what moved.** Right before a click, Do It checks that the target still looks the way the model saw it (tolerating continuously animating video previews/thumbnails so media editors stay clickable); if the page shifted, it looks again instead of clicking the wrong thing. With Gemini Live a tool call sent twice still acts once, and a "done" after an act that changed nothing gets a note to check first.
- **Your rules, in your words.** Add "never open my WhatsApp" or "never open .env files" in Settings and it holds for every act, with both brains and on the phone; windows a rule covers are greyed out of every picture the model sees.
- **Sounds and a launcher entry.** Soft sounds for listening, heard, done, and stopped (switch them off in Settings), and `scripts/install_desktop_entry.sh` puts Do It in your app launcher.
- **Careful by design.** A second model checks risky acts, sends and payments wait for your Yes, protected apps are never touched, and Do It's own windows are masked out of every screenshot the model sees. See [Safety and privacy](#safety-and-privacy).

<p align="center">
  <img src="docs/media/do-it-settings.png" alt="Do It settings: Before it acts, with the Checks switch and Risky acts set to Never do it (test mode); Listening, with Always listening, Speak answers, Language and Speech engine; Thinking, with the brain set to Claude; You; and Keys." width="760">
</p>

## How it works

```mermaid
flowchart LR
    you([You speak]) --> mic[Mic]
    mic --> stt[Speech to text<br/>Deepgram, Sarvam or local Whisper]
    stt -->|exact command| fast[Fast path<br/>no model]
    stt -->|request| claude[Claude Code<br/>MCP: observe, act, stop]
    mic -->|audio| gemini[Gemini Live<br/>hears and sees directly]
    screen[Screen capture<br/>own windows masked] --> claude
    screen --> gemini
    claude --> lines[Act lines<br/>click, type, open, focus, reflex]
    gemini --> lines
    fast --> guard
    lines --> guard[Safeguard<br/>rules, second look, Yes or No]
    guard --> input[Input<br/>Hyprland virtual input, portal or XTEST]
    input --> desk[Your desktop]
    desk --> screen
    guard -.-> island[Island and Do It's cursor]
    stop([Esc twice, Stop button,<br/>or your own click]) -.->|stop or take over| input
```

1. **Hear.** The mic is read with PipeWire. Speech becomes text through Deepgram, Sarvam, or Whisper; Gemini Live takes the audio itself.
2. **Think.** Exact simple commands take a local fast path. Everything else goes to the brain with the current screen already attached, so its first turn can be the act itself.
3. **Act.** The brain writes one command per line (`click`, `type`, `press`, `scroll`, `open "app"`, `focus "window"`, `reflex ...`), and each line runs as soon as it is complete.
4. **Check.** Every act passes the safeguard first: local rules, a second model for anything risky, and your Yes for sends, deletes, and payments.
5. **Stop.** `Esc` twice or the island's Stop button stops everything and lets go of held keys. A click or a key press of yours hands the desk back to you; moving or scrolling your mouse does not interrupt it.

## Quick start

Tested on **Arch Linux** with **Hyprland 0.57** and **KDE Plasma 6 Wayland**, and CI runs on **Ubuntu 26.04** (the desktop app requires `libadwaita` 1.7 or newer). `do-it doctor` prints the exact fix for anything missing on your desktop.

### 1. System packages

**Arch Linux (Hyprland or KDE Plasma):**

```bash
# Hyprland: include grim; KDE Plasma: include spectacle and xdg-desktop-portal-kde
sudo pacman -S --needed python gtk4 libadwaita gtk4-layer-shell gobject-introspection \
    cairo pkgconf base-devel pipewire gst-plugin-pipewire grim spectacle
```

**Debian / Ubuntu (26.04+ for libadwaita 1.7+):**

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv pkg-config libcairo2-dev libgirepository-2.0-dev \
    gir1.2-gtk-4.0 gir1.2-adw-1 libgtk-4-bin gir1.2-gstreamer-1.0 \
    gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-base gstreamer1.0-pipewire
```

Also install `gtk4-layer-shell` (for the floating island) and `grim` (Hyprland) or `spectacle` + `xdg-desktop-portal-kde` (KDE Plasma).

**Fedora:**

```bash
sudo dnf install -y python3 gtk4-devel libadwaita-devel gtk4-layer-shell-devel \
    gobject-introspection-devel cairo-devel pkgconf pipewire-gstreamer
```

Also install `grim` (Hyprland) or `spectacle` + `xdg-desktop-portal-kde` (KDE Plasma).

### 2. Permissions, brain, and install

```bash
# 1. Esc twice and stop-on-touch read /dev/input. Log out and back in afterwards.
sudo usermod -aG input $USER

# 2. The default brain: install Claude Code and log in once
claude

# 3. Clone and set up .venv (scripts/install.sh installs the brain with pinned deps)
git clone https://github.com/mananb0305/do-it && cd do-it
scripts/install.sh
.venv/bin/pip install -e ".[app,voice-local]"   # adds the GTK4 desktop app and local Whisper

# 4. Optional: copy .env.example if you use Deepgram, Sarvam, Gemini, or other API keys
cp .env.example .env

# 5. Verify your desktop and launch the app
.venv/bin/do-it doctor        # checks portals, KWin/Hyprland IPC, evdev, AT-SPI, and env keys
.venv/bin/do-it app           # the island, the panel, and the tray icon
```

Do It automatically loads `.env` from your current working directory or the repo root at startup without overriding explicit environment variables.

The first run shows three short screens (the mic, how to talk, a first thing to say). Then bind a talk key ([below](#keys)) or click the mic in the panel. Run `scripts/install_desktop_entry.sh` once to add Do It to your app launcher.

`make install` (or `scripts/install.sh`) sets up the command-line brain only (no `[app]` extras); `make doctor` and `make test` work out of the box.

## KDE Plasma and Hyprland

Do It automatically detects your session and selects the matching compositor backend (see [docs/linux.md](docs/linux.md) for the full desktop matrix):

| Capability | KDE Plasma 6 (Wayland) | Hyprland 0.57 (Wayland) |
|---|---|---|
| **Window & desk guard** | One-shot KWin D-Bus scripting (`org.kde.KWin /Scripting`) for windows, active window, `open`/`focus`, and `protected_apps` | Hyprland Unix socket IPC (`hyprctl`) |
| **Screen capture** | PipeWire stream (`ScreenCast` portal), else `spectacle` or Screenshot portal | PipeWire stream (`xdg-desktop-portal-hyprland`), else `grim` |
| **Input injection (`--live`)** | `RemoteDesktop` portal (remembers grant in `~/.local/state/do-it/portal.json`) | Hyprland virtual pointer and keyboard (no portal prompt) |
| **Adaptive glass island** | `gtk4-layer-shell` capsule, KWin blur behind it, floats above Plasma panels | `gtk4-layer-shell` capsule, Hyprland blur behind it, floats above docks |
| **Displays & shortcuts** | `kscreen-doctor` displays; Plasma global shortcuts in `do-it profile` | `wlr-randr` displays; `hyprland.lua` / `hyprland.conf` binds in `do-it profile` |
| **Phone mirror** | KWin placement (`mirror left \| center \| right \| off`) + masked from screenshots | Hyprland placement with rounded corners + masked from screenshots |

On **X11**, Do It falls back to `mss`, `XTEST`, `XRecord`, RandR, and the panel/tray UI (no layer-shell island). On **GNOME Wayland**, capture and `RemoteDesktop` portals work, while compositor window-guard IPC and `gtk4-layer-shell` are not yet supported (see [ROADMAP.md](ROADMAP.md)).

## Phone

Link an Android phone over USB or Wi-Fi (Android 11+ Wireless debugging) and turn on **Phone** in Settings (or `phone_enabled = true` in `~/.config/do-it/config.toml` for `do-it mcp --live`). Do It lets you control both your desktop and your phone in one voice session:

- **Live OpenGL mirror:** Up to 120 fps over USB and 60 fps over Wi-Fi via `adb` + `scrcpy`, placed cleanly on Hyprland and KDE Plasma (`mirror left | center | right | off`) and masked out of laptop screenshots.
- **Native UI actions & transfers:** Tap, double-tap, long-press, swipe, drag, read Android UI controls (`click @"Name"` via `uiautomator dump`), type in any language/emoji, open apps by name, and copy media or your laptop's copied image (`transfer` / `transfer clipboard`).
- **Mobile safety:** Banking, payment, wallet, password, authenticator apps, and security settings pages are blocked (greyed out to the model), your Settings rules apply on the phone too, and sends/posts still wait for your Yes.

See [docs/linux.md#phone](docs/linux.md#phone) for the one-time USB and Wi-Fi Wireless debugging setup.

## Keys

| Key | What it does |
|---|---|
| **Super+Z** (hold) | Push to talk. You bind it once; see below |
| **Super+Z** (tap, with Always listening on) | Stop while it works; mute or unmute the mic when idle |
| **Esc Esc** (within 1 s) | Stop everything and let go of held keys and buttons |
| Island **Stop** button | The same |
| Your own click or key press | Take over: Do It pauses ("You have the desk. Speak to go on"). Moving or scrolling the mouse does not |

Push to talk sends commands to the running app over D-Bus (`--talk-start`, `--talk-stop`, `--toggle-panel`, `--stop`, `--confirm`, `--quit`).

**KDE Plasma** (**System Settings → Keyboard → Shortcuts → Add New → Command or Script**):

- Add a shortcut (for example `Meta+Z`) running `do-it app --talk-start` and another shortcut running `do-it app --talk-stop`, or bind a single toggle shortcut using D-Bus:
  ```bash
  gdbus call --session --dest dev.doit.app --object-path /dev/doit/app \
      --method org.gtk.Actions.Activate talk-toggle '[]' '{}'
  ```

**Hyprland 0.57** (`hyprland.lua`):

```lua
hl.bind("SUPER + Z", hl.dsp.exec_cmd("do-it app --talk-start"))
hl.bind("SUPER + Z", hl.dsp.exec_cmd("do-it app --talk-stop"), { release = true })
```

**Older Hyprland** (`hyprland.conf`):

```ini
bind = SUPER, Z, exec, do-it app --talk-start
bindr = SUPER, Z, exec, do-it app --talk-stop
```

Use the full path (e.g. `$PWD/.venv/bin/do-it`) if `do-it` is not on your `PATH`.

## Configuration

**Environment keys.** Do It loads `.env` from the current directory or repo root (without overriding explicit shell/session variables), or reads variables from your shell, `~/.config/environment.d/*.conf` (KDE Plasma), or `env =` lines (Hyprland). Copy `.env.example` to `.env` and set only what you use:

| Variable | Used for |
|---|---|
| none | Claude brain (your Claude Code login), local Whisper speech |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | Gemini Live, the second look at risky acts, and "when it looks like..." orders. Can also be pasted in Settings |
| `DEEPGRAM_API_KEY` | Fast streaming speech in English, and spoken answers |
| `SARVAM_API_KEY` | Speech and spoken answers in Indian languages |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY` | Other models for the terminal agent (`do-it run`); see [docs/cli.md](docs/cli.md) |

Without a Gemini key, risky acts by Claude are reviewed by a separate Claude session instead.

**Settings** (from the panel or the tray) hold the brain, the Claude model, the speech language and engine, Always listening and Wake word, Speak answers, your name for signing messages, your rules, the Phone switch, and what to do before risky acts: **Never do it** (test mode, the default), **Ask me first**, or **Do it when I ask**. They are saved in `~/.do-it/app.json`, readable only by you.

**Advanced.** A TOML config file (`~/.config/do-it/config.toml`) and `DO_IT_<FIELD>` environment variables set the rest, such as `protected_apps` (Konsole, Orca, Do It's own windows, password managers, polkit agents, and pinentry by default; your list adds to these), `consequences`, `reviewer`, and `review_timeout_s` (default 10 s, so a timed-out review counts as no). See [docs/linux.md](docs/linux.md) and [docs/safety.md](docs/safety.md).

## Benchmarks

On one Linux laptop with Hyprland 0.57 and the Claude brain. Details and how to reproduce them: [docs/benchmarks.md](docs/benchmarks.md).

| Test | Result |
|---|---|
| Click the lit square, 60 s, by voice (`scripts/click_grid.py`) | **875 clicks/min**, 0 misses, median reaction 68.5 ms |
| The same, while screen-recording (the demo above) | **712 clicks/min**, 0 misses, median 75 ms, p90 97 ms |
| End of your speech → request reaches the brain | median **588 ms** (p90 900 ms) |
| Request → first act | median **2.55 s** |
| "Scroll down", "switch to workspace 3", "close window" | no model call at all |

## Safety and privacy

Do It can see your screen and use your mouse and keyboard. It is built so you stay in charge.

- **You can always stop it.** `Esc` twice or the island's Stop button ends everything and lets go of held keys (so does the talk key, with Always listening on). A click or key press of yours pauses it; your mouse can move freely while it works.
- **Two checks before it acts.** Local rules refuse passwords, codes, card numbers, and dangerous shell lines, never type into a field accessibility marks as a password, refuse a click on a button accessibility names "Send" when the model called it "Archive", and hold back the desktop's log-out, lock, and kill keys. Anything they cannot settle goes to a second model from the other family (Gemini reviews Claude, Claude reviews Gemini), including a web page whose site you did not name.
- **Sends, deletes, payments, and posts wait.** By default they never happen (test mode). Choose **Ask me first** and the island asks Yes or No (click Yes, or say a plain "yes" after the card appears). **Do it when I ask** lets a send through only when your own words ordered that one send.
- **Protected apps and your rules.** Konsole, Orca, Do It's own windows, password managers, polkit agents, and pinentry prompts are never clicked or typed into; add your own to `protected_apps`, or write a rule in Settings.
- **Your screen goes only to the brain you chose.** Screenshots go to Anthropic through Claude Code, or to Google for Gemini Live and the second look. Do It's island, cursor, and phone mirror are masked out first, and the model is told to ignore them. There is no telemetry; logs stay in `~/.do-it/`.
- **Keys stay out of logs.** Keys are read from the environment at call time; the Gemini key saved in Settings is stored in a file only you can read.

The full rules, including what still gets through, are in [docs/safety.md](docs/safety.md). Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).

## How Do It compares

Do It is built specifically for Linux Wayland desktops (Hyprland and KDE Plasma 6) rather than cross-platform Electron packaging. It pairs a native GTK 4 / `gtk4-layer-shell` island with hardware `evdev` stop guarantees, two-tier cross-family safety checks, `reflex` standing orders (875 clicks/min), Claude Code MCP + Gemini Live brains, and an integrated Android `scrcpy` mirror in the same voice session.

See [docs/comparison.md](docs/comparison.md) for a factual comparison against **OpenSky** and **CLI / MCP-only computer-use tools**.

## Coming next

- Packaging (AUR and native distro packages) so you can install without cloning
- Accessibility direct presses (`press_at`) for GTK 3 and Qt beyond GTK 4
- Wayland demo recording support for KDE Plasma and GNOME Wayland window-guard/focus

See [ROADMAP.md](ROADMAP.md) for the full near-term and mid-term plan, and [CHANGELOG.md](CHANGELOG.md) for what is already shipped.

## Docs

- [docs/linux.md](docs/linux.md): what works on which desktop, one-time setup, the app, and Phone setup
- [docs/safety.md](docs/safety.md): the safeguard, standing orders, and what still gets through
- [docs/cli.md](docs/cli.md): the terminal agent (`do-it run`), the MCP server (`do-it mcp`), any model, and the act grammar
- [docs/benchmarks.md](docs/benchmarks.md): how the benchmark numbers were measured
- [docs/comparison.md](docs/comparison.md): Do It vs OpenSky vs CLI/MCP-only tools
- [docs/demo.md](docs/demo.md): recording and redacting a one-take demo video
- [CHANGELOG.md](CHANGELOG.md): shipped capabilities for `0.1.0`
- [ROADMAP.md](ROADMAP.md): near-term and mid-term roadmap

## Contributing

Pull requests are welcome. Tests run offline, with no network and no real input. Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup and the rules that keep this safe to run on people's machines.

```bash
make test
```

## Credits

- Built on MIT-licensed work by [Walid Boulanouar](https://github.com/walidboulanouar): the screen, model, and safety core this Linux app grew from.
- Design inspiration from [OpenSky](https://github.com/saadkamal/opensky) by [saadkamal](https://github.com/saadkamal), and from OpenAI's Skydive demo.
- Built with [Claude Code](https://docs.anthropic.com/en/docs/claude-code), [Gemini Live](https://ai.google.dev/gemini-api/docs/live), [Deepgram](https://deepgram.com), [Sarvam](https://www.sarvam.ai), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), GTK4, libadwaita, and [gtk4-layer-shell](https://github.com/wmww/gtk4-layer-shell) through PyGObject, the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk), jeepney, python-xlib, mss, NumPy, and Pillow.

## License

MIT. See [LICENSE](LICENSE).
