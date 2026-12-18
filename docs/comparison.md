# How Do It compares

A factual look at how **Do It** compares with **[OpenSky](https://github.com/saadkamal/opensky)** (which inspired Do It's command-bar design) and with **CLI / MCP-only computer-use tools**.

## At a glance

| Capability | Do It | OpenSky (`saadkamal/opensky`) | CLI / MCP-only computer-use tools |
|---|---|---|---|
| **Supported platforms** | **Linux only** (Hyprland, KDE Plasma 6 Wayland, X11; partial GNOME Wayland) | **macOS, Windows, and Linux** (x64 AppImage) | Usually cross-platform or headless; depends on tool |
| **UI & architecture** | Linux-native Python + GTK 4 / libadwaita + `gtk4-layer-shell` | Cross-platform Electron / web-tech desktop app | Terminal / headless server only (no overlay or tray) |
| **Desktop overlay** | Adaptive glass island (`ext-background-effect-v1` blur, auto dark/light from screen), own yellow cursor, canvas teaching (`ink`) | Compact command bar UI | None |
| **Compositor integration** | Hyprland 0.57 (Lua/IPC, virtual input) & KDE Plasma 6 (KWin D-Bus scripting, ScreenCast/RemoteDesktop portals, shortcuts in profile) | OS-level desktop automation across macOS / Windows / Linux | Typically raw screenshot + generic OS input only |
| **Brains & models** | **Claude Code** on your own login (MCP), **Gemini Live**, plus `openai:`, `anthropic:`, `gemini:`, `openrouter:`, `ollama:`, `lmstudio:`, `vllm:` | ChatGPT / Codex, **Gemini Live**, OpenRouter, local **Ollama** + Whisper | Varies; often tied to one API or caller agent |
| **MCP server mode** | Built in: `do-it mcp` (stdio or Bearer-authenticated `--http`) | Desktop app focused | Core purpose (stdio / HTTP MCP) |
| **Voice & live steering** | Deepgram, Sarvam (10 Indian languages), local `faster-whisper`; always-listening, wake word, barge-in steering, `when heard` orders | Voice & text control, Whisper local mode, Gemini Live | Usually text/tool-call only (no mic pipeline) |
| **Android phone in session** | Built in: `adb` + `scrcpy` OpenGL mirror (up to 120 fps USB / 60 fps Wi-Fi), `uiautomator` named taps, media/clipboard `transfer`, banking guard | Desktop focused | Rarely included |
| **Local fast loops** | Standing orders (`reflex` up to 30 fps, measured **875 clicks/min**), local fast-path commands, AT-SPI `<50 ms` named clicks | Model-driven step loop | Model-driven or caller-driven loop |
| **Kill switch & safety** | `evdev` hardware monitor (`Esc` x2 within 1 s, physical key/click takeover), `InputPort` lease model, 2-tier cross-family model review, `protected_apps`, `Never do it` default | Confirmation checks + `Esc` stop | Caller-dependent; often no hardware kill switch or protected-app guard |
| **Packaging** | Clone + `.venv` (`scripts/install.sh` / `pip`); AUR & native packages on [ROADMAP](../ROADMAP.md) | Signed macOS/Windows installers & Linux AppImage | `pip` / `uvx` / `npx` / binary |

## Where Do It differs from OpenSky

Both projects are MIT-licensed voice-and-screen desktop agents with support for local/offline speech and flexible model backends, and Do It draws design inspiration from OpenSky and OpenAI's Skydive demo. They make deliberately different engineering trade-offs:

- **Cross-platform reach vs. Linux-native depth:** OpenSky is built with Electron so one codebase runs on **macOS**, **Windows**, and **Linux** (distributed as signed installers and a Linux AppImage). Do It is **Linux-only** by design, using GTK 4, `gtk4-layer-shell`, PipeWire, D-Bus portals, `evdev`, AT-SPI, and direct Hyprland / KWin IPC.
- **Wayland compositors & desk awareness:** On Hyprland and KDE Plasma 6 Wayland, Do It reads your shortcuts, workspaces/virtual desktops, and window geometry (`do-it profile`), enforces `protected_apps` before every event, masks its own windows and protected windows out of screenshots, and keeps your real pointer free while drawing its own cursor (and pressing GTK 4 buttons directly via AT-SPI).
- **Phone + laptop in one voice session:** Do It treats a USB or Wi-Fi Android phone (`adb` + `scrcpy`) as part of the same desk—you can ask it to open an app on your phone, tap controls by accessibility name, or `transfer clipboard` to move a copied image from your laptop to your phone.
- **Zero-API-key Claude Code brain & local standing orders:** By default, Do It drives through **Claude Code** on your existing Claude subscription over MCP, and hands repetitive visual triggers (`reflex`) to a 30 fps local loop so high-frequency tasks (measured at 875 clicks/min in `scripts/click_grid.py`) do not wait on a model round-trip per click.

## Where Do It differs from CLI / MCP-only computer-use tools

Standalone computer-use MCP servers and CLI runners expose `screenshot` + `click`/`type` primitives to an agent, leaving interaction, safety, and interruption to the caller.

Do It includes that mode (`do-it mcp` and `do-it run`—see [cli.md](cli.md)), while wrapping every path—CLI, MCP, and `do-it app`—in the same safety and hardware-control layer:

1. **Hardware `evdev` stop & takeover:** `Esc` twice within 1 second (or any real key/click of yours) is observed directly from `/dev/input` rather than relying on the target window having focus.
2. **Two-tier safeguard + lease enforcement:** Every injected event must carry an `Allowed` lease issued by `safety/safeguard.py`, backed by Tier 1 deterministic rules (secrets, password fields via AT-SPI, protected apps, user plain-language rules) and Tier 2 cross-family second-model review (`safety.md`).
3. **Interactive desktop feedback:** When `do-it app` is running, the adaptive glass island displays live progress, action counts, and Yes/No confirmation cards for risky acts (`consequences = "ask"` or `"said"`), while `do-it mcp --live` without the app automatically denies consequential actions.

## Further reading

- [Linux desktop compatibility matrix](linux.md)
- [Safeguard & standing orders](safety.md)
- [CLI, MCP server & model backends](cli.md)
- [Benchmarks](benchmarks.md)
