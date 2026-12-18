# Roadmap

What is planned next for Do It, grounded in current gaps and verified architecture notes in [docs/linux.md](docs/linux.md), [docs/safety.md](docs/safety.md), and [docs/demo.md](docs/demo.md).

## Near-term

- **Distribution packaging (AUR & native packages):** Publish an AUR `PKGBUILD` and streamline distro packaging so Linux users can install Do It and its GTK4 / layer-shell / PipeWire system dependencies without cloning manually.
- **Wayland demo recording for KDE Plasma:** Extend [scripts/demo/](scripts/demo/) (`record.sh` currently uses `wf-recorder` and `hyprctl monitors`) so one-take demo capture works natively on KDE Plasma / KWin Wayland as well as Hyprland.
- **AT-SPI direct presses (`press_at`) for GTK 3 and Qt:** Expand pointer-free accessibility button presses (`src/do_it/linux/atspi.py`) beyond GTK 4 so GTK 3 and Qt apps can also be pressed without borrowing the real pointer.

## Mid-term

- **GNOME Wayland window guard & focus:** Implement compositor window geometry, active-window lookup, `open`/`focus` window matching, and `protected_apps` enforcement on GNOME Wayland (currently `protected_apps` and window-kind rules only run on Hyprland and KDE Plasma Wayland), plus evaluate shell/overlay alternatives where `gtk4-layer-shell` is unsupported.
- **Other wlroots compositors (Sway, River):** Add virtual pointer/keyboard and window-guard integration for wlroots compositors that lack a `RemoteDesktop` portal.
- **KDE Plasma benchmark & regression suite:** Measure and document end-to-end voice, click-grid, and `RemoteDesktop` portal latencies on KDE Plasma 6 Wayland alongside the existing Hyprland numbers in [docs/benchmarks.md](docs/benchmarks.md).

Want to help with one of these? Open a [feature / desktop-support proposal](.github/ISSUE_TEMPLATE/feature.yml) or read [CONTRIBUTING.md](CONTRIBUTING.md).
