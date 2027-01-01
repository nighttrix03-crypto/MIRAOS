#!/usr/bin/env bash
# تثبيت ZDE Core Apps (10 أدوات + متجر ZDE Software) في ~/.local.
# - الحزمة:  ~/.local/share/zde/apps/zde_apps
# - الأيقونات: ~/.local/share/icons/hicolor/scalable/apps/zde-*.svg
# - المُشغّلات: ~/.local/bin/zde-*
# - قوائم التطبيقات: ~/.local/share/applications/zde-*.desktop
# كل تطبيق عملية مستقلة تُغلق تماماً عند الخروج (لا خدمات خلفية).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# PREFIX قابل للتجاوز (مثلاً لتغليف PKGBUILD: PREFIX="$pkgdir/usr").
PREFIX="${PREFIX:-$HOME/.local}"
APPS_DST="$PREFIX/share/zde/apps"
ICON_DST="$PREFIX/share/icons/hicolor/scalable/apps"
DESKTOP_DST="$PREFIX/share/applications"
BIN_DST="$PREFIX/bin"

mkdir -p "$APPS_DST" "$ICON_DST" "$DESKTOP_DST" "$BIN_DST"

# 1) كود التطبيقات
rm -rf "$APPS_DST/zde_apps"
cp -a "$ROOT/apps/zde_apps" "$APPS_DST/"
find "$APPS_DST" -type d -name __pycache__ -prune -exec rm -rf {} +

# 2) الأيقونات
cp -f "$ROOT"/assets/icons/zde-*.svg "$ICON_DST/"

# 3) البيانات الوصفية: key|English|العربية|Français|Español|Categories|Kind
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
software|ZDE Software|متجر ZDE|Logithèque ZDE|Tienda ZDE|System;PackageManager;Software;|py
"

while IFS='|' read -r key name_en name_ar name_fr name_es cats kind; do
  [[ -z "$key" ]] && continue

  if [[ "$kind" == "term" ]]; then
    cat > "$BIN_DST/zde-term" <<'TERM'
#!/usr/bin/env bash
# طرفية ZDE بألوان الثيم النشط (توليد ألوان foot من ملف الثيم).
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
# مُشغّل ZDE: $name_ar ($key) — عملية واحدة عند الطلب.
export PYTHONPATH="$APPS_DST\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m zde_apps "$key" "\$@"
WRAP
    chmod 755 "$BIN_DST/zde-$key"
  fi

  # ملف .desktop — الاسم الافتراضي إنجليزي مع ترجمات عربية/فرنسية/إسبانية.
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

# 3b) أيقونات الإعدادات ومركز التحكم (مصدرها shell/data/icons).
for f in "$ROOT"/shell/data/icons/settings/*.svg; do
  cp -f "$f" "$ICON_DST/zde-set-$(basename "$f")"
done
for f in "$ROOT"/shell/data/icons/control/*.svg; do
  cp -f "$f" "$ICON_DST/zde-ic-$(basename "$f")"
done

# 3c) Mira AI — مساعد الذكاء الاصطناعي (Google Gemini 2.5 Flash).
#     يُثبَّت باسمه الخاص (mira-ai) بالإضافة لاسم zde-mira-ai لأيقونة النافذة.
if [[ -f "$ROOT/assets/icons/mira-ai.svg" ]]; then
  cp -f "$ROOT/assets/icons/mira-ai.svg" "$ICON_DST/mira-ai.svg"
  cp -f "$ROOT/assets/icons/mira-ai.svg" "$ICON_DST/zde-mira-ai.svg"
fi
cat > "$BIN_DST/mira-ai" <<WRAP
#!/usr/bin/env bash
# Mira AI — مساعد ZDE/MiraOS: عملية واحدة عند الطلب (Mod+A أو زر الشريط).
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

# 4) تحديث قواعد البيانات (اختياري وآمن عند الفشل)
update-desktop-database "$DESKTOP_DST" 2>/dev/null || true
THEME_DIR="$PREFIX/share/icons/hicolor"
if [[ ! -f "$THEME_DIR/index.theme" ]]; then
  # index.theme مطلوب حتى يعامل GTK هذا المجلد كموضوع hicolor كامل؛
  # لكل مجلد في Directories يجب قسم مطابق يحمل Size/Context/Type.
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

echo "✅ ثُبّت 12 تطبيقاً في $BIN_DST (zde-files … zde-software + mira-ai)."
echo "   الأيقونات في $ICON_DST"
echo "   ستظهر في قائمة ابدأ فوراً (أعد فتح القائمة إن كانت مفتوحة)."
