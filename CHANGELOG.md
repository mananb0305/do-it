# Changelog

All notable changes to Do It are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - Unreleased

Current state of the `0.1.0` Linux release on `main`.

### Desktop & Compositor Support
- **Hyprland 0.57 (Wayland):** Full IPC integration (`hyprland.py`), Lua (`hyprland.lua`) and `hyprland.conf` bind parsing in `do-it profile`, virtual pointer/keyboard input (`wlvirtual.py`) with no portal dialog, PipeWire ScreenCast or `grim` capture, `wlr-randr` display layout, and workspace/window focus (`open`, `focus`).
- **KDE Plasma 6 (Wayland):** Automatic session detection (`kwin.py`) with one-shot KWin scripting D-Bus IPC (`org.kde.KWin /Scripting`), `RemoteDesktop` + `ScreenCast` portal integration, `spectacle` fallback capture, `kscreen-doctor` display layout, KDE Plasma global shortcuts in `do-it profile`, background window switching, and KWin placement/masking for the phone mirror and island.
- **X11 & partial Wayland:** X11 fallback via `mss`, `XTEST`, `XRecord`, and RandR; GNOME Wayland capture and `RemoteDesktop` portal support (without window-guard IPC yet).
- **`.env` auto-loading:** `do-it` loads `.env` from the current working directory or repo root at startup without overriding explicit environment variables (`cli.py`).

### Adaptive Desktop App & UI
- **Adaptive glass island:** Bottom-centre `gtk4-layer-shell` capsule (Hyprland and KDE Plasma) using GTK 4 / libadwaita (`ext-background-effect-v1` compositor blur, or frosted fallback), adapting dark/light contrast from captured screen pixels around the island.
- **Own cursor & panel:** Animated yellow cursor with ripple and action label while keeping the user's real pointer free; GTK 4 panel with forked correction paths, Settings window, onboarding screens, StatusNotifierItem tray icon, and `scripts/install_desktop_entry.sh` launcher installer.
- **On-screen teaching (`ink`):** `point`, `circle`, `arrow`, `highlight`, and `text` overlay annotations without clicking.

### Brains, Speech & CLI / MCP
- **Claude Code brain (default):** Runs on the user's Claude Code login via MCP (`do_it_observe`, `do_it_act`, `do_it_stop`), with persistent conversation state (20-minute idle / 120k-token rotation, 30-minute resume) and an 80-step "Keep going?" prompt.
- **Gemini Live brain:** Realtime audio + screen mode (`gemini-live:*`) with duplicate tool-call deduplication and post-act change check nudges.
- **Model-agnostic CLI & MCP server:** `do-it run`, `do-it serve`, and `do-it mcp` (stdio and Bearer-authenticated `--http`) supporting `openai:*`, `anthropic:*`, `gemini:*`, `gemini-computer-use:*`, `openrouter:*`, `ollama:*`, `lmstudio:*`, `vllm:*`, and `openai-compatible:*`.
- **Speech & TTS:** PipeWire microphone input (`pw-record` / `parec`), **Deepgram** streaming English STT & Aura 2 TTS, **Sarvam** Indian-language STT & Bulbul TTS, and offline **faster-whisper** (`[voice-local]`); always-listening mode with noise/cough filtering, optional wake word ("Do It"), live voice steering/corrections, and `when heard` orders.

### Automation, Speed & Phone
- **Standing orders (`reflex`):** Local screen-watching loop (up to 30 fps) for repeated actions (`reflex click like ...`, `reflex press ... when settles`, `when heard`, `when judged`), measured up to **875 clicks/min** (0 misses, 68.5 ms median reaction) and **712 clicks/min** while screen-recording (`scripts/click_grid.py`).
- **Fast-path commands:** Instant local execution with zero model turn for navigation and window commands (`scroll down`, `go to workspace N`, `close window`, `new tab`, `undo`, `open <app>`, `switch to <app>`).
- **AT-SPI accessibility:** Pointer-free direct presses on GTK 4 controls (`press_at`), named click resolution (`click "Name"`), numbered control badges (`"show numbers"` / `"click N"`), and Chromium `--force-renderer-accessibility` detection in `do-it doctor`.
- **Android phone + scrcpy mirror:** USB and Wi-Fi Wireless debugging (`adb` + `scrcpy`), OpenGL mirror (up to 120 fps USB / 60 fps Wi-Fi) with `mirror left | center | right | off`, Android UI control inspection (`uiautomator dump`), multi-language paste typing, `transfer` for files and laptop clipboard images, and protected banking/payment/authenticator app blocking.

### Safety, Privacy & Diagnostics
- **Two-tier safeguard (`safety/safeguard.py`):** Tier 1 deterministic rules (secrets/passwords/cards, dangerous shell lines, AT-SPI password fields, protected apps, user plain-language rules, `InputPort` lease model) + Tier 2 cross-family second-model review (`gemini` reviews Claude, Claude reviews Gemini) with configurable `review_timeout_s`.
- **Risky acts modes:** `Never do it` (test mode, default), `Ask me first` (island Yes/No card), and `Do it when I ask` (`consequences = "said"`).
- **Hardware kill switch & takeover:** `evdev` input monitor (`Esc` twice within 1 s, or Stop button / talk key) releases all held keys and buttons; user click or key press pauses Do It immediately (mouse motion alone does not).
- **Diagnostics & offline CI:** `do-it doctor`, `do-it profile` (`--json`), `do-it replay`, `do-it bench`, offline `pytest` suite (`make test`), and `gitleaks` secret-scan CI workflow.

[0.1.0]: https://github.com/mananb0305/do-it
