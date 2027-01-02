#!/usr/bin/env bash
# Install ZDE Core Apps (10 tools + ZDE Software store) into ~/.local.
# - Package:  ~/.local/share/zde/apps/zde_apps
# - Icons: ~/.local/share/icons/hicolor/scalable/apps/zde-*.svg
# - Launchers: ~/.local/bin/zde-*
# - Application menus: ~/.local/share/applications/zde-*.desktop
# Each app is a standalone process that exits completely on close (no background services).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# PREFIX can be overridden (e.g. for PKGBUILD packaging: PREFIX="$pkgdir/usr").
PREFIX="${PREFIX:-$HOME/.local}"
APPS_DST="$PREFIX/share/zde/apps"
ICON_DST="$PREFIX/share/icons/hicolor/scalable/apps"
DESKTOP_DST="$PREFIX/share/applications"
BIN_DST="$PREFIX/bin"

mkdir -p "$APPS_DST" "$ICON_DST" "$DESKTOP_DST" "$BIN_DST"

# 1) Application code
rm -rf "$APPS_DST/zde_apps"
cp -a "$ROOT/apps/zde_apps" "$APPS_DST/"
find "$APPS_DST" -type d -name __pycache__ -prune -exec rm -rf {} +

# 2) Icons
cp -f "$ROOT"/assets/icons/zde-*.svg "$ICON_DST/"
# MiraOS brand + new Mira apps.
for icon in miraos-logo mira-store mira-welcome mira-ai; do
  [[ -f "$ROOT/assets/icons/$icon.svg" ]] && cp -f "$ROOT/assets/icons/$icon.svg" "$ICON_DST/"
done
# Never override the host distribution's own start-here icon; MiraOS keeps
# its brand in miraos-logo.svg only, so the system menu icon stays native.
rm -f "$ICON_DST/start-here.svg" 2>/dev/null || true
# Remove the retired ZDE Software store (replaced by Mira Store).
rm -f "$BIN_DST/zde-software" "$DESKTOP_DST/zde-software.desktop" \
      "$ICON_DST/zde-software.svg" "$ICON_DST/zde-software.png" 2>/dev/null || true

# 3) Metadata: key|English|Arabic|Français|Español|Categories|Kind
META="
files|ZDE Files|ملفات ZDE|Fichiers ZDE|Archivos ZDE|System;FileManager;|py
term|Mira Terminal|طرفية Mira|Terminal Mira|Terminal Mira|System;TerminalEmulator;|py
shot|ZDE Screenshot|لقطات ZDE|Captures ZDE|Capturas ZDE|Graphics;Photography;|py
monitor|ZDE System Monitor|مراقب ZDE|Moniteur ZDE|Monitor ZDE|System;Monitor;|py
drivers|ZDE Drivers|تعريفات ZDE|Pilotes ZDE|Controladores ZDE|System;Settings;HardwareSettings;|py
notes|ZDE Notes|مفكرة ZDE|Notes ZDE|Notas ZDE|Office;TextEditor;|py
calc|ZDE Calculator|آلة حاسبة ZDE|Calculatrice ZDE|Calculadora ZDE|Office;Calculator;|py
media|ZDE Media Player|مشغل ZDE|Lecteur ZDE|Reproductor ZDE|AudioVideo;Player;Audio;Video;|py
viewer|ZDE Image Viewer|عارض الصور ZDE|Visionneuse ZDE|Visor ZDE|Graphics;Viewer;|py
cleaner|ZDE Cleaner|منظف ZDE|Nettoyeur ZDE|Limpiador ZDE|System;Utility;|py
booster|Mira Booster|معزز Mira|Boost Mira|Impulsor Mira|System;Utility;Game;|py
guard|Mira Smart Guard|حارس Mira الذكي|Garde Mira Intelligent|Guard Inteligente Mira|System;Utility;Security;|py
wine|Mira Wine Studio|استوديو Mira Wine|Studio Mira Wine|Estudio Mira Wine|System;Emulator;Wine;|py
installer|MiraOS Installer|مثبت MiraOS|Installeur MiraOS|Instalador MiraOS|System;Settings;|py
"

# Short OS-style descriptions for desktop files (one line, no marketing copy).
comment_for() {
  case "$1" in
    files)   echo "Browse and organize files" ;;
    term)    echo "Tabbed terminal with split panes" ;;
    shot)    echo "Capture screen or region" ;;
    monitor) echo "Processes, resources and services" ;;
    drivers) echo "Hardware and driver management" ;;
    notes)   echo "Notes and source code editor" ;;
    calc)    echo "Standard, scientific and programmer calculator" ;;
    media)   echo "Play audio and video" ;;
    viewer)  echo "Browse and edit images" ;;
    cleaner) echo "Free disk space and clear caches" ;;
    *)       echo "$2" ;;
  esac
}

while IFS='|' read -r key name_en name_ar name_fr name_es cats kind; do
  [[ -z "$key" ]] && continue
  comment_en="$(comment_for "$key" "$name_en")"

  # Every core app (including the tabbed/split terminal) is a Python module
  # launched on demand; the process exits completely when its window closes.
  cat > "$BIN_DST/zde-$key" <<WRAP
#!/usr/bin/env bash
# MiraOS launcher: $name_en ($key) — one on-demand process.
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps "$key" "\$@"
WRAP
  chmod 755 "$BIN_DST/zde-$key"

  # .desktop file — the default name is English with Arabic/French/Spanish translations.
  cat > "$DESKTOP_DST/zde-$key.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=1.0
Name=$name_en
Name[ar]=$name_ar
Name[fr]=$name_fr
Name[es]=$name_es
Comment=$comment_en
Comment[ar]=$name_ar
Comment[fr]=$name_fr
Comment[es]=$name_es
Exec=$BIN_DST/zde-$key
Icon=zde-$key
Terminal=false
Categories=$cats
StartupNotify=true
DESK
done <<< "$META"

# 3a) Mira-branded command aliases for the ten core applications, so both
#     `mira-files` and `zde-files` style invocations work in terminals,
#     documentation and user habits. Relative symlinks stay valid under
#     PREFIX packaging and inside the live ISO.
alias_pair() { ln -sfn "$1" "$BIN_DST/$2"; }
alias_pair zde-files    mira-files
alias_pair zde-term     mira-terminal
alias_pair zde-term     zde-terminal
alias_pair zde-notes    mira-notes
alias_pair zde-calc     mira-calc
alias_pair zde-monitor  mira-monitor
alias_pair zde-media    mira-media
alias_pair zde-viewer   mira-viewer
alias_pair zde-shot     mira-shot
alias_pair zde-cleaner  mira-cleaner
alias_pair zde-drivers  mira-drivers

# 3e) MiraOS OTA updater — standalone cloud-update tool tracking the
#     official GitHub repository (check / changelog / install in place).
cat > "$BIN_DST/mira-update" <<MUP
#!/usr/bin/env bash
# MiraOS OTA Updater: cloud updates from the official repository.
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps.mira_update "\$@"
MUP
chmod 755 "$BIN_DST/mira-update"

cat > "$DESKTOP_DST/mira-update.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=1.0
Name=MiraOS Updater
Comment=Cloud updates from the official MiraOS repository
Exec=$BIN_DST/mira-update
Icon=system-software-update
Terminal=false
Categories=System;Settings;
StartupNotify=true
DESK

# 3b) Settings and Control Center icons (sourced from shell/data/icons).
for f in "$ROOT"/shell/data/icons/settings/*.svg; do
  cp -f "$f" "$ICON_DST/zde-set-$(basename "$f")"
done
for f in "$ROOT"/shell/data/icons/control/*.svg; do
  cp -f "$f" "$ICON_DST/zde-ic-$(basename "$f")"
done

# 3c) Mira AI — the AI assistant (Google Gemini 2.5 Flash).
#     Installed under its own name (mira-ai) plus the zde-mira-ai name for the window icon.
if [[ -f "$ROOT/assets/icons/mira-ai.svg" ]]; then
  cp -f "$ROOT/assets/icons/mira-ai.svg" "$ICON_DST/mira-ai.svg"
  cp -f "$ROOT/assets/icons/mira-ai.svg" "$ICON_DST/zde-mira-ai.svg"
fi
cat > "$BIN_DST/mira-ai" <<WRAP
#!/usr/bin/env bash
# Mira AI — ZDE/MiraOS assistant: one on-demand process (Mod+A or the bar button).
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps mira-ai "\$@"
WRAP
chmod 755 "$BIN_DST/mira-ai"
cat > "$DESKTOP_DST/mira-ai.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=1.0
Name=Mira AI
Name[ar]=مساعد Mira
Name[fr]=Assistant Mira
Name[es]=Asistente Mira
Comment=AI assistant powered by Google Gemini 2.5 Flash
Comment[ar]=مساعد ذكي مدعوم من Google Gemini 2.5 Flash
Exec=$BIN_DST/mira-ai
Icon=mira-ai
Terminal=false
Categories=Office;TextEditor;Utility;
StartupNotify=true
DESK

# 3d) Mira Store — unified software center (distro/hardware aware).
cat > "$BIN_DST/mira-store" <<WRAP
#!/usr/bin/env bash
# Mira Store — unified package center: one on-demand process.
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps store "\$@"
WRAP
chmod 755 "$BIN_DST/mira-store"
cat > "$DESKTOP_DST/mira-store.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=2.0
Name=Mira Store
Name[ar]=متجر Mira
Name[fr]=Logithèque Mira
Name[es]=Tienda Mira
Comment=Unified software center with Wine, Android and VM support
Exec=$BIN_DST/mira-store
Icon=mira-store
Terminal=false
Categories=System;PackageManager;Software;
StartupNotify=true
DESK

# 3e) MiraOS Welcome — first-boot onboarding wizard.
cat > "$BIN_DST/mira-welcome" <<WRAP
#!/usr/bin/env bash
# MiraOS Welcome — first-boot wizard (language, theme, AI key, preferences).
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps welcome "\$@"
WRAP
chmod 755 "$BIN_DST/mira-welcome"
cat > "$DESKTOP_DST/mira-welcome.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=2.0
Name=MiraOS Welcome
Name[ar]=ترحيب MiraOS
Name[fr]=Bienvenue MiraOS
Name[es]=Bienvenida MiraOS
Comment=Set up language, theme and Mira AI
Exec=$BIN_DST/mira-welcome
Icon=mira-welcome
Terminal=false
Categories=System;Settings;
StartupNotify=true
DESK

# 3f) Autostart entry for the Welcome wizard.
#     Only staged packaging (ISO / system installs) gets the entry, staged
#     into <root>/etc/xdg/autostart. A user-level install into ~/.local must
#     NOT autostart the wizard on the host desktop; the live ISO seeds it via
#     /etc/skel/.config/autostart instead (see packaging/archiso).
if [[ "$PREFIX" != "$HOME/.local" ]]; then
  AUTOSTART_DST="$(cd "$PREFIX/.." 2>/dev/null && pwd)/etc/xdg/autostart"
  mkdir -p "$AUTOSTART_DST"
  cat > "$AUTOSTART_DST/mira-welcome.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=MiraOS Welcome
Exec=$BIN_DST/mira-welcome
Icon=mira-welcome
Terminal=false
X-GNOME-Autostart-enabled=true
DESK
fi

# 4) Refresh desktop and icon databases (safe to fail).
update-desktop-database "$DESKTOP_DST" 2>/dev/null || true
THEME_DIR="$PREFIX/share/icons/hicolor"

# 4a) Sync system hicolor icons into the local hicolor theme (user installs
# only). GTK consults just the FIRST "hicolor" directory on the icon search
# path, so a local hicolor holding only MiraOS icons would shadow every
# system icon (firefox, web-browser-symbolic, ...). Mirroring the system
# icons as symlinks — never overwriting a local MiraOS icon — and rebuilding
# index.theme from the union of both trees lets ZDE apps see the full system
# icon set alongside the brand icons.
if [[ "$PREFIX" == "$HOME/.local" ]] && command -v python3 >/dev/null 2>&1 \
   && [[ -d /usr/share/icons/hicolor ]]; then
  python3 - "$THEME_DIR" <<'SYNC' || echo "icon sync skipped"
import re
import sys
from pathlib import Path

local = Path(sys.argv[1])
system = Path("/usr/share/icons/hicolor")

# System index.theme section bodies, keyed by "size/context".
sec: dict = {}
cur = None
if (system / "index.theme").is_file():
    for line in (system / "index.theme").read_text(errors="ignore").splitlines():
        stripped = line.strip()
        m = re.match(r"^\[(.+)\]$", stripped)
        if m:
            cur = m.group(1)
            sec[cur] = []
        elif cur and re.match(r"^(Size|Scale|MinSize|MaxSize|Context|Type)=", stripped):
            sec[cur].append(stripped)


def dirs_of(root: Path):
    out = set()
    if not root.is_dir():
        return out
    for size in root.iterdir():
        if not size.is_dir():
            continue
        for ctx in size.iterdir():
            # "stock" holds legacy multi-level dirs; skip them.
            if ctx.is_dir() and ctx.name != "stock":
                out.add((size.name, ctx.name))
    return out


union = dirs_of(local) | dirs_of(system)

# Symlink missing system icons; local MiraOS icons always win.
for size, ctx in union:
    src_dir = system / size / ctx
    if not src_dir.is_dir():
        continue
    dst_dir = local / size / ctx
    dst_dir.mkdir(parents=True, exist_ok=True)
    for f in src_dir.iterdir():
        if f.is_file():
            dst = dst_dir / f.name
            if not dst.exists() and not dst.is_symlink():
                dst.symlink_to(f)


def context_for(ctx: str) -> str:
    table = {
        "apps": "Applications", "actions": "Actions", "status": "Status",
        "mimetypes": "MimeTypes", "places": "Places", "devices": "Devices",
        "categories": "Categories", "emblems": "Emblems",
        "filesystems": "Filesystems", "intl": "Intl",
        "animations": "Animations", "emotes": "Emotes",
    }
    return table.get(ctx.split("/")[0], "Applications")


lines = [
    "[Icon Theme]",
    "Name=hicolor",
    "Comment=Base icon theme for MiraOS/ZDE (superset of the system hicolor)",
    "Directories=" + ",".join(f"{s}/{c}" for s, c in sorted(union)),
    "",
]
for size, ctx in sorted(union):
    key = f"{size}/{ctx}"
    lines.append(f"[{key}]")
    if key in sec:
        lines.extend(sec[key])
    elif size.startswith("scalable") or size.startswith("symbolic"):
        lines += ["MinSize=8", "Size=48", "MaxSize=512",
                  f"Context={context_for(ctx)}", "Type=Scalable"]
    else:
        # Directory names look like "48x48" or "128x128@2"; the Size field
        # must be the plain pixel number.
        lines.append(f"Size={size.split('@')[0].split('x')[0]}")
        if "@" in size:
            lines.append("Scale=2")
        lines.append(f"Context={context_for(ctx)}")
        lines.append("Type=Threshold")
    lines.append("")
(local / "index.theme").write_text("\n".join(lines))
print(f"hicolor synced: {len(union)} directories")
SYNC
fi

if [[ ! -f "$THEME_DIR/index.theme" ]]; then
  # Fallback index.theme for hosts without a system hicolor to merge with;
  # every directory in Directories needs a matching section.
  mkdir -p "$THEME_DIR/scalable/apps"
  cat > "$THEME_DIR/index.theme" <<'IDX'
[Icon Theme]
Name=hicolor
Comment=Base icon theme for MiraOS/ZDE
Directories=scalable/apps

[scalable/apps]
Size=48
MinSize=8
MaxSize=512
Context=Applications
Type=Scalable
IDX
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -f "$THEME_DIR/index.theme" ]]; then
  gtk-update-icon-cache -f -t "$THEME_DIR" 2>/dev/null || true
fi

echo "OK - Installed 10 ZDE apps + Mira Store + Mira AI + Welcome in $BIN_DST."
echo "   Icons are in $ICON_DST"
echo "   They will appear in the Start menu immediately (reopen the menu if it is open)."
