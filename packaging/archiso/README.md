# MiraOS 2.0 — Arch ISO Profile

Reproducible [`archiso`](https://gitlab.archlinux.org/archlinux/archiso) profile
for MiraOS 2.0 (ZDE Edition), updated for current Arch Linux packages and
virtual machines.

## ISO forensics — the three legacy builds

The three ISOs shipped in `Miraos files.7z` were inspected (package lists,
rootfs manifests, boot configs and installers). Full evidence:
`~/miraos-workspace/ISO-REPORT.md`.

| | MiraOS 1.0 | MiraOS 2.0 GOLD-V2 | MiraOS 2.0 ULTIMATE-FIXED |
|---|---|---|---|
| ISO size | 2.29 GB | 3.01 GB | 3.96 GB |
| Build / `arch/version` | **2026-09-17 (newest)** | 2026-08-08 | 2026-08-08 |
| Packages | 861 | 917 (exact) | 917 listed / **1324 in rootfs** |
| Kernel | **linux 7.2.6** | linux 7.1.6 | linux 7.1.6 |
| Desktop | LXQt + Openbox + **SDDM (valid)** | Cinnamon + LightDM packages, **dangling DM symlink → boots to console** | **Plasma 6.7.4 + SDDM (valid)**, plus Cinnamon/LightDM leftovers |
| Installer | **Real 212-line bash/dialog + pacstrap** | 2-line stub | Tkinter→archinstall wrapper (wrong 4.4 schema, no TTY) |
| Gaming / Android | Wine 11.17 | Steam, Lutris, Wine-Staging, MangoHud | same + **Waydroid 1.6.3 (no images)**, emulators |
| VM support | open-vm-tools, qemu-ga, VirtualBox, SPICE/QXL | open-vm-tools, qemu-ga, NVIDIA utils (no module) | same + VESA/vmware DDX |
| Mira software | `/opt/mira-store` + `mira-pkg` | GTK store + Pro updater | GTK store + two Tk stores + autostart updater |
| Brave / AB DM / ZDE | none | none | icons only; **no policies, no ZDE** |

**Conclusions**

- **1.0** is the newest and most coherent build; its `miraos-install` is the
  only trustworthy installer and is the reference for the one in this profile.
- **GOLD-V2** has the cleanest package baseline but its display-manager
  symlink is broken and its installer is a stub — it does not reach a desktop.
- **ULTIMATE-FIXED** is the most complete and the only 2.0 whose enabled GUI
  stack actually exists (Plasma/SDDM), but it is bloated (407 unlisted
  packages, 11 newer than the manifest), ships two competing stores and a
  broken installer.

This profile replaces all three with one reproducible, ZDE-based image.

## What was fixed / added

- Refreshed `packages.x86_64` against current Arch: kernel/firmware,
  `archlinux-keyring`, GTK4 + `gtk4-layer-shell`, PipeWire, NetworkManager,
  Bluetooth, power profiles, Flatpak, Wine/Wine-Mono/Gecko/Winetricks,
  Lutris, Steam (multilib), Waydroid, and **all VM guest stacks**
  (`qemu-guest-agent`, `spice-vdagent`, `virtualbox-guest-utils`, QXL/vmware
  DDX, Mesa, Vulkan/Intel media).
- `pacman.conf` enables **multilib** (Steam/Wine) and parallel downloads;
  the customization script re-initializes and populates the keyring and
  upgrades `archlinux-keyring` before installs.
- **Brave + AB Download Manager**: Brave (AUR `brave-bin`) and
  `ab-download-manager-bin` are installed best-effort; a managed policy at
  `/etc/brave/policies/managed/miraos-abdm.json` force-installs the
  [AB DM browser extension](https://chromewebstore.google.com/detail/bbobopahenonfdgjgaleledndnnfhooj)
  (`bbobopahenonfdgjgaleledndnnfhooj`).
- **Mira Store** replaces `zde-software`: distro/hardware detection and the
  source chain `pacman/dnf/apt → yay(AUR) → Flatpak → Snap → AppImage`,
  plus Wine prefix/`.exe`, Waydroid init and the Brave/AB DM policy action.
- **MiraOS Welcome** first-boot wizard (language, theme, Gemini key,
  dock/power preferences) with an XDG autostart entry.
- **VM compatibility**: guest agents and SPICE/VirtualBox/QXL drivers are in
  the package list and their services are enabled (best-effort).

## Graphics architecture note (important)

The ZDE compositor currently ships the **nested winit backend** (it opens a
window on an existing display); the native DRM/KMS backend is still on the
roadmap. To deliver the real ZDE desktop on the ISO *today*, the live session
uses a transparent **X11/Openbox bridge**:

```
tty1 autologin (mira/mira) -> startx -> Openbox -> zde-nested (fullscreen)
```

An Openbox per-app rule forces the `zde-compositor` window to fullscreen.
The native Wayland session file is also installed
(`/usr/share/wayland-sessions/miraos.desktop`) for the future DRM backend.

## Build

On an Arch host with `archiso` and a prebuilt ZDE release binary:

```bash
# 1. Build ZDE first (zero-freeze flags)
cd /path/to/MIRAOS
CARGO_BUILD_JOBS=3 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 \
  cargo build --release --manifest-path compositor/Cargo.toml

# 2. Stage the tree into the profile overlay
mkdir -p packaging/archiso/airootfs/opt/miraos
cp -a . packaging/archiso/airootfs/opt/miraos/zde

# 3. Build the ISO
sudo mkarchiso -v -w /tmp/miraos-work -o /tmp/miraos-out packaging/archiso
```

Output: `/tmp/miraos-out/MiraOS-2.0.0-x86_64.iso`.

## Boot experience

- **Boot menu**: the ISO is labelled `MiraOS 2.0 Live Session`
  (`iso_application` in `profiledef.sh`).
- **Plymouth splash**: `airootfs/usr/share/plymouth/themes/miraos` is a full
  script theme — navy gradient, the MiraOS sphere with a sweeping cyan light
  ray, the wordmark revealed letter by letter with a cyan glow, and a thin
  progress bar. `customize_airootfs.sh` sets it as the default and adds the
  `plymouth` initramfs hook. The splash artwork is generated by
  `scripts/make-boot-assets.py` (pure Python, no imaging dependencies).
- **GRUB theme**: `airootfs/usr/share/miraos/grub-theme` (navy/cyan, branded
  background) is installed to `/boot/grub/themes/miraos` on the target disk
  by `miraos-install`, which also sets `GRUB_THEME` and the
  `splash quiet loglevel=3` kernel cmdline.
- **Direct to desktop**: the live session autologins `mira` on tty1 and
  starts the graphical ZDE session automatically (X11/Openbox bridge with
  the nested compositor). The black `archinstall` TUI is never launched at
  boot; it remains only as a manual fallback inside the live session.

## Install

- **Live session**: user `mira`, password `mira` (root password is also `mira`).
  The desktop opens automatically; **MiraOS Installer** is pinned to the dock
  and the Welcome wizard runs once on first boot.
- **Installer**: launch **MiraOS Installer** from the Start menu/dock, or run
  `sudo miraos-install` (disk selection + typed `ERASE` confirmation).
  `archinstall` is available manually as an alternative but never autostarts.
- In a VM, install/update the guest stack from **Mira Store → System →
  Virtual Machine Guest Tools** if needed.

## Testing the ISO

QEMU (KVM-accelerated, works on Intel/AMD hosts with `/dev/kvm`):

```bash
qemu-system-x86_64 \
  -enable-kvm -cpu host -m 2048 \
  -cdrom ~/Downloads/MiraOS-2.0-x86_64.iso -boot d \
  -vga qxl -device intel-hda -device hda-duplex \
  -netdev user,id=net0 -device e1000,netdev=net0 \
  -usb -device usb-tablet
```

(`-soundhw` was removed in QEMU 7+; the explicit HDA pair above works on
QEMU 8/9/10/11. Add `-audiodev pipewire,id=aud0` before the devices if you
run PipeWire/PulseAudio and want VM sound.)

Notes for modest hosts (6 GB RAM): keep `-m 2048` (raise to 3072 when the
desktop is otherwise idle); `-vga qxl` uses the QXL driver shipped in the
image — switch to `-vga virtio -display gtk,gl=on` for virtio-gpu/virgl
hardware acceleration when available. The live session renders through
llvmpipe when no 3D path exists.

VirtualBox: New -> Linux -> Arch Linux (64-bit), 2048 MB RAM, attach the
ISO to a SATA/optical controller, boot order CD-first.

The ISO boots through syslinux (BIOS) or systemd-boot (UEFI) labelled
"MiraOS 2.0 Live Session" and lands directly in the graphical live
session — never in the text archinstall prompt.

## Remaining roadmap

- Native Smithay DRM/KMS backend (removes the X11/Openbox bridge).
- Waydroid image bundling or first-boot image download UI.
- Calamares module (the current installer is bash/archinstall-based).
