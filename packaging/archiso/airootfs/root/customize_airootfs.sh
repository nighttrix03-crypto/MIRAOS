#!/usr/bin/env bash
# MiraOS 2.0 airootfs customization (runs inside the archiso chroot as root).
# All comments are English by project policy.
set -euo pipefail

ZDE_SRC="/opt/miraos/zde"
LIVE_USER="mira"
LIVE_PASS="mira"

echo "==> Refreshing Arch keyring and package databases"
pacman-key --init || true
pacman-key --populate archlinux || true
pacman -Sy --noconfirm archlinux-keyring || true
pacman -S --noconfirm --needed archlinux-keyring

echo "==> Creating live user '${LIVE_USER}'"
if ! id "${LIVE_USER}" >/dev/null 2>&1; then
  useradd -m -G wheel,video,render,input,audio,storage "${LIVE_USER}"
fi
echo "${LIVE_USER}:${LIVE_PASS}" | chpasswd
echo "root:${LIVE_PASS}" | chpasswd
# Passwordless sudo for the live session only.
echo "${LIVE_USER} ALL=(ALL) NOPASSWD: ALL" > "/etc/sudoers.d/mira-live"
chmod 440 "/etc/sudoers.d/mira-live"

echo "==> Branding os-release as MiraOS 2.0"
cat > /etc/os-release <<'OSR'
NAME="MiraOS"
PRETTY_NAME="MiraOS 2.0 (ZDE Edition)"
ID=miraos
ID_LIKE=arch
BUILD_ID=2.0.0
VERSION_ID=2.0
HOME_URL="https://github.com/nighttrix03-crypto/MIRAOS"
DOCUMENTATION_URL="https://github.com/nighttrix03-crypto/MIRAOS"
SUPPORT_URL="https://github.com/nighttrix03-crypto/MIRAOS/issues"
BUG_REPORT_URL="https://github.com/nighttrix03-crypto/MIRAOS/issues"
LOGO=miraos-logo
OSR

echo "==> Installing ZDE desktop (compositor, shell, apps, icons)"
if [[ -d "${ZDE_SRC}" ]]; then
  # The release binary is prebuilt by the ISO build workflow and copied into
  # the airootfs overlay. Normalize its mode first: an overlay copy or a
  # host-side umask must never leave the compositor non-executable.
  COMP_BIN="${ZDE_SRC}/compositor/target/release/zde-compositor"
  if [[ -f "${COMP_BIN}" ]]; then
    chmod 0755 "${COMP_BIN}" || true
  else
    echo "WARNING: ${COMP_BIN} absent from the profile overlay" >&2
    ls -la "${ZDE_SRC}/compositor/target/release/" 2>&1 >&2 || true
  fi
  if [[ ! -x "${COMP_BIN}" ]]; then
    echo "WARNING: prebuilt compositor not executable; trying in-chroot build" >&2
    export CARGO_BUILD_JOBS=2 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
    # rust/cargo are part of packages.x86_64 (pacstrap), so this normally
    # needs no network; the mirror refresh here is best effort.
    pacman -Sy --noconfirm --needed rust cargo || true
    if command -v cargo >/dev/null 2>&1; then
      if (cd "${ZDE_SRC}/compositor" && cargo build --release); then
        install -Dm755 \
          "${ZDE_SRC}/compositor/target/release/zde-compositor" "${COMP_BIN}"
      else
        echo "WARNING: in-chroot compositor build failed; continuing ISO" >&2
      fi
    else
      echo "WARNING: cargo unavailable; ISO continues without a compositor binary" >&2
    fi
  fi
  PREFIX=/usr bash "${ZDE_SRC}/scripts/install.sh"
  PREFIX=/usr bash "${ZDE_SRC}/scripts/install-core-apps.sh"

  # Native Wayland session entry (used once the DRM/KMS backend lands).
  install -Dm755 "${ZDE_SRC}/session/zde-session" /usr/bin/zde-session
  install -Dm644 "${ZDE_SRC}/session/wayland-sessions/zde.desktop" \
    /usr/share/wayland-sessions/miraos.desktop
  sed -i -e 's/^Name=ZDE$/Name=MiraOS/' \
         -e 's/^Exec=zde-session$/Exec=zde-session/' \
         /usr/share/wayland-sessions/miraos.desktop
  # Brand icon for the session and the Start menu.
  install -Dm644 "${ZDE_SRC}/assets/icons/miraos-logo.svg" \
    /usr/share/icons/hicolor/scalable/apps/miraos-logo.svg
  gtk-update-icon-cache -f -t /usr/share/icons/hicolor || true
else
  echo "WARNING: ${ZDE_SRC} not found; ZDE was not installed into the image." >&2
fi

echo "==> Installing AUR packages (best effort; needs network during build)"
if command -v git >/dev/null && ! command -v yay >/dev/null; then
  if id builder >/dev/null 2>&1 || useradd -m builder; then
    echo "builder ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/builder-aur
    chmod 440 /etc/sudoers.d/builder-aur
    su - builder -c 'cd /tmp && rm -rf yay && git clone https://aur.archlinux.org/yay-bin.git && cd yay-bin && makepkg -si --noconfirm' \
      && yay -S --noconfirm --needed brave-bin ab-download-manager-bin \
      || echo "AUR step skipped (offline build); install Brave/AB DM from Mira Store on first boot."
    rm -f /etc/sudoers.d/builder-aur
  fi
fi

echo "==> Brave managed policy: force-install AB Download Manager extension"
install -Dm644 /dev/stdin /etc/brave/policies/managed/miraos-abdm.json <<'JSON'
{
  "ExtensionInstallForcelist": [
    "bbobopahenonfdgjgaleledndnnfhooj;https://clients2.google.com/service/update2/crx"
  ],
  "ExtensionInstallSources": [
    "https://abdownloadmanager.com/*",
    "https://chromewebstore.google.com/*"
  ]
}
JSON

echo "==> Seeding Welcome wizard autostart (MiraOS media only)"
# The wizard autostarts on MiraOS media and on accounts created from skel;
# host-desktop user installs never get it (install-core-apps.sh skips
# ~/.local). This keeps Fedora and other hosts free of MiraOS autostart.
mkdir -p /etc/skel/.config/autostart
cat > /etc/skel/.config/autostart/mira-welcome.desktop <<'WELCOME'
[Desktop Entry]
Type=Application
Name=MiraOS Welcome
Exec=/usr/bin/mira-welcome
Icon=mira-welcome
Terminal=false
X-GNOME-Autostart-enabled=true
WELCOME
mkdir -p "/home/${LIVE_USER}/.config/autostart" "/home/${LIVE_USER}/.config/zde"
cp /etc/skel/.config/autostart/mira-welcome.desktop "/home/${LIVE_USER}/.config/autostart/"

echo "==> Seeding the live session (layout + MiraOS Installer dock pin)"
# The graphical installer ships in the Start menu; pin it to the dock so the
# live desktop leads with "MiraOS Installer" instead of any text installer.
if [[ ! -f "/home/${LIVE_USER}/.config/zde/settings.json" ]]; then
  cat > "/home/${LIVE_USER}/.config/zde/settings.json" <<'SETTINGS'
{
  "theme": "catppuccin-mocha",
  "layout_mode": "master_stack",
  "sound_effects": true,
  "pinned_apps": [
    {"name": "MiraOS Installer", "icon": "zde-installer", "cmd": "zde-installer"}
  ]
}
SETTINGS
fi
chown -R "${LIVE_USER}:${LIVE_USER}" "/home/${LIVE_USER}/.config"

echo "==> X11/Openbox compatibility bridge for the nested ZDE session"
# Autologin on tty1 -> startx -> Openbox -> fullscreen ZDE nested session.
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty -o '-p -f mira' --autologin mira --noclear %I $TERM
EOF

install -d -o "${LIVE_USER}" -g "${LIVE_USER}" "/home/${LIVE_USER}/.config/openbox"
cat > "/home/${LIVE_USER}/.xinitrc" <<'XINITRC'
#!/usr/bin/env bash
# MiraOS compatibility bridge: host Openbox + fullscreen nested ZDE.
xset s off
xset -dpms
xset s noblank
# Force the compositor window fullscreen via the Openbox rule below.
openbox &
# First-boot welcome wizard (once per user home).
if [[ ! -f "$HOME/.config/miraos/welcome-done" ]]; then
  ( sleep 3; mira-welcome ) &
fi
exec zde-nested
XINITRC
chmod +x "/home/${LIVE_USER}/.xinitrc"
chown "${LIVE_USER}:${LIVE_USER}" "/home/${LIVE_USER}/.xinitrc"

cat > "/home/${LIVE_USER}/.config/openbox/rc.xml" <<'RCXML'
<?xml version="1.0" encoding="UTF-8"?>
<openbox_config xmlns="http://openbox.org/3.4/rc">
  <applications>
    <application class="zde-compositor" name="zde-compositor">
      <fullscreen>yes</fullscreen>
      <focus>yes</focus>
      <layer>normal</layer>
    </application>
    <application title="zde*">
      <fullscreen>yes</fullscreen>
    </application>
  </applications>
</openbox_config>
RCXML
chown -R "${LIVE_USER}:${LIVE_USER}" "/home/${LIVE_USER}/.config"

# Start X automatically on tty1 for the live user.
cat > "/home/${LIVE_USER}/.bash_profile" <<'BASH'
# MiraOS live session: launch the graphical bridge on tty1.
if [[ -z "${DISPLAY:-}" && "$(tty)" == "/dev/tty1" ]]; then
  exec startx -- -nolisten tcp
fi
BASH
chown "${LIVE_USER}:${LIVE_USER}" "/home/${LIVE_USER}/.bash_profile"

echo "==> Enabling system services"
for svc in NetworkManager bluetooth power-profiles-daemon qemu-guest-agent \
           spice-vdagentd vboxservice; do
  systemctl enable "${svc}.service" 2>/dev/null || true
done

echo "==> Waydroid note: images initialize on first boot via Mira Store"
cat > /etc/miraos-firstboot <<'NOTE'
MiraOS 2.0 first boot:
- Mira Store installs Wine/Waydroid/VM tools and Brave + AB Download Manager.
- Waydroid: run "pkexec waydroid init" once, then "waydroid show-full-ui".
- MiraOS Updater (mira-update): cloud updates from the official GitHub
  repository — check, read the changelog and install without re-installing.
- The current ZDE compositor is the nested (winit) build; the native
  DRM/KMS backend is on the roadmap. The X11/Openbox bridge is transparent.
NOTE

echo "==> Activating the MiraOS Plymouth boot splash"
# The theme ships in the image at /usr/share/plymouth/themes/miraos; make it
# the default and add the plymouth hook so the splash covers the initramfs.
plymouth-set-default-theme miraos 2>/dev/null || true
if [[ -f /etc/mkinitcpio.conf ]]; then
  if ! grep -q "plymouth" /etc/mkinitcpio.conf; then
    sed -i 's/^HOOKS=(\(.*\))$/HOOKS=(\1 plymouth)/' /etc/mkinitcpio.conf
  fi
  mkinitcpio -P 2>/dev/null || true
fi

echo "==> Cleaning package cache"
pacman -Scc --noconfirm || true
rm -rf /var/cache/pacman/pkg/* /root/.cache /home/mira/.cache 2>/dev/null || true

echo "==> MiraOS airootfs customization complete"
