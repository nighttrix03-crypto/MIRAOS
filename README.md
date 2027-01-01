# MiraOS 2.0 — ZDE (Zero-Freeze Desktop Environment)

A lightweight, standalone Wayland desktop designed for zero-freeze operation
on modest hardware (tested on a 6 GB RAM / 5900 RPM HDD / Intel HD 4600
machine). Everything runs on demand: apps and services start when opened and
exit completely when closed — no background daemons, no background indexing,
no continuous render loops.

## Architecture

| Layer | Technology | Notes |
|---|---|---|
| Compositor | Rust + Smithay 0.7.1 | EGL/GLES3 only (no Vulkan); on-demand rendering via a coalesced redraw channel |
| Shell | One Python process (GTK4 + PyGObject) | Panel/dock, launcher, Control Center, Settings — a single process |
| IPC | One Unix Domain Socket | `zde-ipc-v1`: 8-byte header + JSON payloads ≤ 64 KiB; no D-Bus on the hot path |
| Apps | Independent GTK4 processes | Each core app is its own process; exits fully on close |

## Features

- **Tiling + floating layout engine** — Master-Stack tiling, configurable
  gaps (0–64 px), 5 workspaces, fullscreen handling, bottom panel reserve.
- **Floating pill dock** — Start button (left), centered taskbar, unified
  Control Center capsule (right); spans the full output width.
- **Control Center** — Wi-Fi, Bluetooth, DND, volume/mute, power profiles,
  keyboard layout cycler, lock/restart/shutdown, clock.
- **Lock screen** (`zde-lock`) — Material 3 overlay with live clock and real
  Linux password verification via `unix_chkpwd` (PAM).
- **Power management** — Screen Blank and Auto-Suspend idle policies with
  wake-on-input; configurable in Settings → Power & Performance.
- **12 core apps** — Files, Terminal, Screenshot, System Monitor, Driver
  Manager, Notes, Calculator, Media Player, Image Viewer, Cleaner, ZDE
  Software store, and **Mira AI**.
- **Mira AI assistant** — GTK4 chat UI powered by Google Gemini 2.5 Flash
  (non-blocking `urllib.request` calls). Suggests terminal commands with a
  one-click "Run in Terminal" button. API key stored in
  `~/.config/miraos/ai.json` (mode 600).
- **14 themes** — Catppuccin (Mocha/Latte/Frappé/Macchiato), Dracula,
  Gruvbox, One Dark, Everforest, Kanagawa, Monokai Pro, Solarized Dark,
  Cyberpunk, macOS Sonoma — implemented as `@define-color` CSS tokens.
- **Internationalization** — English default, 100+ languages, automatic
  LTR/RTL, live XKB layout switching.
- **No emojis** — real GTK symbolic icons plus custom multi-layer SVGs.

## Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Mod+D` | Toggle launcher (start menu) |
| `Mod+A` | Open Mira AI assistant |
| `Mod+L` | Lock screen |
| `Mod+Space` | Toggle tiling / floating layout |
| `Mod+1..5` | Switch workspace |
| `Mod+Q` | Close active window |
| `Mod+Return` | Open terminal |
| `Print` / `Mod+Shift+S` | Screenshot |
| `XF86` volume keys | Volume up / down / mute |
| `Mod+Shift+Esc` | Quit the session |

## Building

```bash
# Compositor (Rust) — zero-freeze build flags:
export CARGO_BUILD_JOBS=3 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
cargo build --release --manifest-path compositor/Cargo.toml

# Shell + apps (Python, no build step):
python3 -m compileall -q shell/zde_shell apps/zde_apps
```

## Installing (user, no root)

```bash
./scripts/install.sh            # compositor + shell + launchers to ~/.local
./scripts/install-core-apps.sh  # core apps, Mira AI, icons, .desktop entries
```

Then start a nested session for testing:

```bash
~/.local/bin/zde-nested
```

## Packaging (Arch Linux / MiraOS 2.0)

```bash
makepkg -si -p packaging/arch/PKGBUILD
```

Installs to official system paths: `/usr/bin/zde-compositor`,
`/usr/bin/zde-session`, `/usr/share/zde/shell/`, apps and icons under
`/usr/share/`, and the session entry
`/usr/share/wayland-sessions/miraos.desktop` for display managers (SDDM/GDM).

## Mira AI setup

1. Get a free API key at <https://aistudio.google.com/apikey>.
2. Open Mira AI (`Mod+A` or the dock button), tap **API Key**, paste and save.
   The key is stored in `~/.config/miraos/ai.json`.

## Hardware notes

- Intel HD 4600 (Haswell): forced `GSK_RENDERER=gl` — Vulkan is incomplete
  and slow on this generation; EGL/GLES3 is used everywhere.
- Heavy swap / HDD: first GTK launches can take 30–90 s; rely on compile and
  smoke checks during development.
- Idle target: < 180–300 MiB for the full desktop (compositor + shell).

## Roadmap

- Direct DRM/KMS backend (currently nested winit backend ships first;
  live DRM testing requires a separate VT/seatd-logind session).
- Blood-based background state services (contract documented in
  `daemons/blood-state/`; app state currently persists via
  `~/.config/zde/settings.json`).

## License

MIT — see `LICENSE`.