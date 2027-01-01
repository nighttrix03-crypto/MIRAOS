# عقد blood-state عبر UDS (zde-ipc-v1)

الإطار: `[u32 LE length][u8 version=1][u8 kind][u16 reserved][JSON]` — نفس إطار المركّب.

## الموقع

- المقبس الحالي للمركّب: `$XDG_RUNTIME_DIR/zde/ipc.sock`.
- عند فصل الخدمة لاحقًا: `$XDG_RUNTIME_DIR/zde/state.sock`، ويُعدّل `shell/zde_shell/preferences.py`
  ليتصل بها عند وجودها، وإلا يعود للملف المحلي تلقائيًا.

## الرسائل

| الاتجاه | JSON | الوصف |
|---|---|---|
| عميل→خدمة | `{"cmd":"state_get"}` | طلب كل الإعدادات |
| خدمة→عملاء | `{"event":"state_snapshot","data":{...}}` | لقطة كاملة |
| عميل→خدمة | `{"cmd":"state_set","key":"theme","value":"nord"}` | تعديل مفتاح |
| خدمة→عملاء | `{"event":"state_changed","key":"theme","value":"nord"}` | بث التغيير |
| عميل→خدمة | `{"cmd":"theme_list"}` | طلب الثيمات |
| خدمة→عميل | `{"event":"themes","items":[...]}` | قائمة الثيمات |

## مفاتيح الحالة

`theme`, `gap` (0..64), `wallpaper` (مسار), `terminal`, `autostart`.

## قواعد

- كتابة ذرية: ملف `settings.json.tmp` ثم `rename`.
- لا polling؛ كل التحديثات أحداث على المقبس.
- حدود القيم تُفرض في الخدمة والواجهة معًا (defense in depth).
- عند غياب مترجم Blood أو فشل الاتصال، تستخدم الواجهة
  `shell/zde_shell/preferences.py` مباشرةً (نفس المفاتيح والملف).

## حالة الترحيل

1. **اليوم (عامل):** `preferences.py` ↔ `~/.config/zde/settings.json`.
2. **غدًا:** خدمة Blood صغيرة تمتلك نفس الملف وتتحدث نفس الرسائل، وتبقى الواجهة دون تغيير.
