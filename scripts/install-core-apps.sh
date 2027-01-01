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
term|ZDE Terminal|طرفية ZDE|Terminal ZDE|Terminal ZDE|System;TerminalEmulator;|term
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

while IFS='|' read -r key name_en name_ar name_fr name_es cats kind; do
  [[ -z "$key" ]] && continue

  if [[ "$kind" == "term" ]]; then
    cat > "$BIN_DST/zde-term" <<'TERM'
#!/usr/bin/env bash
# ZDE terminal with the active theme's colors (generate foot colors from the theme file).
set -euo pipefail
THEME="$(python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.config/zde/settings.json"))).get("theme","catppuccin-mocha"))' 2>/dev/null || echo catppuccin-mocha)"
CSS="$HOME/.local/share/zde/shell/zde_shell/themes/$THEME.css"
[[ -f "$CSS" ]] || CSS="$HOME/.local/share/zde/shell/zde_shell/themes/catppuccin-mocha.css"
hex() { grep -E "@define-color $1 " "$CSS" | grep -oE '#[0-9a-fA-F]{6}' | head -1 | tr -d '#'; }
BG="$(hex base)"; FG="$(hex text)"; R="$(hex danger)"; G="$(hex success)"; B="$(hex accent)"; M="$(hex accent_strong)"; C="$(hex accent)"
exec foot \
  -o "colors.background=$BG" -o "colors.foreground=$FG" \
  -o "colors.regular1=$R" -o "colors.regular2=$G" -o "colors.regular4=$B" \
  -o "colors.regular5=$M" -o "colors.regular6=$C" \
  "$@"
TERM
    chmod 755 "$BIN_DST/zde-term"
  else
    cat > "$BIN_DST/zde-$key" <<WRAP
#!/usr/bin/env bash
# ZDE launcher: $name_ar ($key) — one on-demand process.
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps "$key" "\$@"
WRAP
    chmod 755 "$BIN_DST/zde-$key"
  fi

  # .desktop file — the default name is English with Arabic/French/Spanish translations.
  cat > "$DESKTOP_DST/zde-$key.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=1.0
Name=$name_en
Name[ar]=$name_ar
Name[fr]=$name_fr
Name[es]=$name_es
Comment=$name_en — ZDE Core App
Comment[ar]=$name_ar
Exec=$BIN_DST/zde-$key
Icon=zde-$key
Terminal=false
Categories=$cats
StartupNotify=true
DESK
done <<< "$META"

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
#     User install -> ~/.config/autostart ; staged packaging -> <root>/etc/xdg/autostart.
case "$PREFIX" in
  "$HOME/.local") AUTOSTART_DST="${XDG_CONFIG_HOME:-$HOME/.config}/autostart" ;;
  *) AUTOSTART_DST="$(cd "$PREFIX/.." 2>/dev/null && pwd)/etc/xdg/autostart" ;;
esac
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

# 4) Refresh desktop and icon databases (safe to fail).
update-desktop-database "$DESKTOP_DST" 2>/dev/null || true
THEME_DIR="$PREFIX/share/icons/hicolor"
if [[ ! -f "$THEME_DIR/index.theme" ]]; then
  # index.theme is required for GTK to treat this directory as a complete hicolor theme;
  # every directory in Directories needs a matching section with Size/Context/Type.
  cat > "$THEME_DIR/index.theme" <<'IDX'
[Icon Theme]
Name=hicolor
Comment=Base icon theme for MiraOS/ZDE
Directories=scalable/apps,scalable/status,scalable/actions,scalable/categories,scalable/devices,scalable/emblems,scalable/mimetypes,scalable/places

[scalable/apps]
Size=48
MinSize=8
MaxSize=512
Context=Applications
Type=Scalable

[scalable/status]
Size=48
MinSize=8
MaxSize=512
Context=Status
Type=Scalable

[scalable/actions]
Size=48
MinSize=8
MaxSize=512
Context=Actions
Type=Scalable

[scalable/categories]
Size=48
MinSize=8
MaxSize=512
Context=Categories
Type=Scalable

[scalable/devices]
Size=48
MinSize=8
MaxSize=512
Context=Devices
Type=Scalable

[scalable/emblems]
Size=48
MinSize=8
MaxSize=512
Context=Emblems
Type=Scalable

[scalable/mimetypes]
Size=48
MinSize=8
MaxSize=512
Context=MimeTypes
Type=Scalable

[scalable/places]
Size=48
MinSize=8
MaxSize=512
Context=Places
Type=Scalable
IDX
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -f "$THEME_DIR/index.theme" ]]; then
  gtk-update-icon-cache -f -t "$THEME_DIR" 2>/dev/null || true
fi

echo "OK - Installed 10 ZDE apps + Mira Store + Mira AI + Welcome in $BIN_DST."
echo "   Icons are in $ICON_DST"
echo "   They will appear in the Start menu immediately (reopen the menu if it is open)."
