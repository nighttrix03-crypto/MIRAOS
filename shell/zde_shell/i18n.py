"""Lightweight language system for ZDE.

- English is the clean default language.
- A list of 100+ world languages with the native name, English name, and text direction.
- Translations are loaded from JSON files in ``locales/<code>.json`` when available;
  otherwise the English key is returned (safe fallback).
- Arabic, Hebrew, Persian, and Urdu are automatically RTL.

Note: fully translating every string into 100 languages is community work; the
structure here is ready and works immediately, and any language JSON file added
is activated without code changes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# (code, native name, English name)
LANGUAGES: list[tuple[str, str, str]] = [
    ("en", "English", "English"), ("ar", "العربية", "Arabic"),
    ("fr", "Français", "French"), ("es", "Español", "Spanish"),
    ("de", "Deutsch", "German"), ("ru", "Русский", "Russian"),
    ("zh", "简体中文", "Chinese (Simplified)"), ("zh_TW", "繁體中文", "Chinese (Traditional)"),
    ("ja", "日本語", "Japanese"), ("ko", "한국어", "Korean"),
    ("tr", "Türkçe", "Turkish"), ("pt", "Português", "Portuguese"),
    ("pt_BR", "Português (Brasil)", "Portuguese (Brazil)"), ("it", "Italiano", "Italian"),
    ("hi", "हिन्दी", "Hindi"), ("bn", "বাংলা", "Bengali"), ("ur", "اردو", "Urdu"),
    ("fa", "فارسی", "Persian"), ("he", "עברית", "Hebrew"), ("nl", "Nederlands", "Dutch"),
    ("pl", "Polski", "Polish"), ("uk", "Українська", "Ukrainian"), ("cs", "Čeština", "Czech"),
    ("sk", "Slovenčina", "Slovak"), ("hu", "Magyar", "Hungarian"), ("ro", "Română", "Romanian"),
    ("bg", "Български", "Bulgarian"), ("el", "Ελληνικά", "Greek"), ("sv", "Svenska", "Swedish"),
    ("da", "Dansk", "Danish"), ("no", "Norsk", "Norwegian"), ("fi", "Suomi", "Finnish"),
    ("is", "Íslenska", "Icelandic"), ("et", "Eesti", "Estonian"), ("lv", "Latviešu", "Latvian"),
    ("lt", "Lietuvių", "Lithuanian"), ("sl", "Slovenščina", "Slovenian"), ("hr", "Hrvatski", "Croatian"),
    ("sr", "Српски", "Serbian"), ("bs", "Bosanski", "Bosnian"), ("mk", "Македонски", "Macedonian"),
    ("sq", "Shqip", "Albanian"), ("id", "Bahasa Indonesia", "Indonesian"), ("ms", "Bahasa Melayu", "Malay"),
    ("th", "ไทย", "Thai"), ("vi", "Tiếng Việt", "Vietnamese"), ("km", "ខ្មែរ", "Khmer"),
    ("lo", "ລາວ", "Lao"), ("my", "မြန်မာ", "Burmese"), ("ka", "ქართული", "Georgian"),
    ("hy", "Հայերեն", "Armenian"), ("az", "Azərbaycanca", "Azerbaijani"), ("kk", "Қазақша", "Kazakh"),
    ("uz", "Oʻzbekcha", "Uzbek"), ("tk", "Türkmençe", "Turkmen"), ("ky", "Кыргызча", "Kyrgyz"),
    ("tg", "Тоҷикӣ", "Tajik"), ("mn", "Монгол", "Mongolian"), ("ne", "नेपाली", "Nepali"),
    ("si", "සිංහල", "Sinhala"), ("ta", "தமிழ்", "Tamil"), ("te", "తెలుగు", "Telugu"),
    ("ml", "മലയാളം", "Malayalam"), ("kn", "ಕನ್ನಡ", "Kannada"), ("mr", "मराठी", "Marathi"),
    ("gu", "ગુજરાતી", "Gujarati"), ("pa", "ਪੰਜਾਬੀ", "Punjabi"), ("or", "ଓଡ଼ିଆ", "Odia"),
    ("as", "অসমীয়া", "Assamese"), ("sw", "Kiswahili", "Swahili"), ("am", "አማርኛ", "Amharic"),
    ("ha", "Hausa", "Hausa"), ("yo", "Yorùbá", "Yoruba"), ("ig", "Igbo", "Igbo"),
    ("zu", "isiZulu", "Zulu"), ("xh", "isiXhosa", "Xhosa"), ("af", "Afrikaans", "Afrikaans"),
    ("fil", "Filipino", "Filipino"), ("jv", "Basa Jawa", "Javanese"), ("su", "Basa Sunda", "Sundanese"),
    ("eu", "Euskara", "Basque"), ("ca", "Català", "Catalan"), ("gl", "Galego", "Galician"),
    ("cy", "Cymraeg", "Welsh"), ("ga", "Gaeilge", "Irish"), ("gd", "Gàidhlig", "Scottish Gaelic"),
    ("br", "Brezhoneg", "Breton"), ("mt", "Malti", "Maltese"), ("lb", "Lëtzebuergesch", "Luxembourgish"),
    ("fo", "Føroyskt", "Faroese"), ("kl", "Kalaallisut", "Greenlandic"), ("eo", "Esperanto", "Esperanto"),
    ("ia", "Interlingua", "Interlingua"), ("ie", "Interlingue", "Interlingue"), ("la", "Latina", "Latin"),
    ("sa", "संस्कृतम्", "Sanskrit"), ("pi", "पालि", "Pali"), ("ckb", "کوردیی ناوەندی", "Kurdish (Sorani)"),
    ("ku", "Kurdî", "Kurdish (Kurmanji)"), ("ps", "پښتو", "Pashto"), ("sd", "سنڌي", "Sindhi"),
    ("dv", "ދިވެހި", "Divehi"), ("ti", "ትግርኛ", "Tigrinya"), ("so", "Soomaali", "Somali"),
    ("rw", "Kinyarwanda", "Kinyarwanda"), ("rn", "Kirundi", "Kirundi"), ("ny", "Chichewa", "Chichewa"),
    ("sn", "ChiShona", "Shona"), ("nd", "isiNdebele", "Ndebele"), ("st", "Sesotho", "Sotho"),
    ("tn", "Setswana", "Tswana"), ("ss", "SiSwati", "Swati"), ("ve", "Tshivenḓa", "Venda"),
    ("ts", "Xitsonga", "Tsonga"), ("nr", "isiNdebele seNingizimu", "Southern Ndebele"),
]

RTL_LANGUAGES = {"ar", "he", "fa", "ur", "ps", "sd", "ckb", "dv", "yi"}

# Built-in base translations (extended via JSON files). English is the default key.
_STRINGS: dict[str, dict[str, str]] = {
    "ar": {
        "Settings": "الإعدادات", "Appearance": "المظهر", "Desktop & Dock": "سطح المكتب والشريط",
        "Display": "الشاشة", "Network": "الشبكة", "Bluetooth": "بلوتوث", "Sound": "الصوت",
        "Power": "الطاقة", "Drivers": "التعريفات", "Language": "اللغة", "Keyboard": "لوحة المفاتيح",
        "Shortcuts": "الاختصارات", "About": "حول النظام", "Search": "بحث", "Close": "إغلاق",
        "Apply": "تطبيق", "Install": "تثبيت", "Enabled": "مفعّل", "Disabled": "معطّل",
        "Volume": "مستوى الصوت", "Wi-Fi": "واي فاي", "Language & Region": "اللغة والمنطقة",
    },
}

_current = "en"
_overrides: dict[str, str] = {}


def language_codes() -> list[str]:
    return [code for code, _n, _e in LANGUAGES]


def language_name(code: str) -> str:
    for c, native, english in LANGUAGES:
        if c == code:
            return native
    return code


def is_rtl(code: str | None = None) -> bool:
    return (code or _current).split("_")[0] in RTL_LANGUAGES or (code or _current) in RTL_LANGUAGES


def set_language(code: str) -> None:
    global _current, _overrides
    _current = code or "en"
    _overrides = {}
    path = Path(__file__).parent / "locales" / f"{_current}.json"
    if path.is_file():
        try:
            _overrides = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            _overrides = {}


def current() -> str:
    return _current


def tr(key: str) -> str:
    if key in _overrides:
        return _overrides[key]
    table = _STRINGS.get(_current.split("_")[0]) or _STRINGS.get(_current)
    if table and key in table:
        return table[key]
    return key
