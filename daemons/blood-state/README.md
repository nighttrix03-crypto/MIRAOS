# blood-state — خدمة حالة ZDE (مخطط لها بلغة Blood)

خدمة خفيفة جداً تحفظ الثيمات والإعدادات وتديرها، وتبث التغييرات لكل عملاء الواجهة
عبر نفس مقبس UDS: `$XDG_RUNTIME_DIR/zde/ipc.sock` (بروتوكول `zde-ipc-v1`).

## الوضع الحالي (مسار التراجع العامل)

لا يوجد مترجم/حزمة `blood` على الجهاز المستهدف بعد، لذا فإن مسار التراجع التلقائي
هو **مخزن JSON داخل عملية الشل**:

- `shell/zde_shell/preferences.py`
- الملف: `$XDG_CONFIG_HOME/zde/settings.json`

المفاتيح:

```json
{
  "theme": "catppuccin-mocha | tokyo-night | rose-pine | nord",
  "gap": 6,
  "wallpaper": "/path/to/image-or-empty",
  "terminal": "foot",
  "autostart": true
}
```

هذا المسار يعمل اليوم بدون أي خدمة خلفية إضافية (تماشياً مع Zero-Freeze).

## عقد الخدمة المقترح لـ Blood

عند توفّر أداة Blood، تُنفَّذ نفس العقد دون تغيير الواجهة:

- تستمع الخدمة على مقبس UDS منفصل أو على نفس المقبس عبر نوع إطار جديد.
- رسائل مقترحة (JSON داخل إطارات `zde-ipc-v1`):
  - `{"cmd":"state_get"}` → حدث `state_snapshot` بكامل الإعدادات.
  - `{"cmd":"state_set","key":"theme","value":"nord"}` → حفظ + بث
    `state_changed` لكل العملاء.
  - `{"cmd":"theme_list"}` → `themes` بقائمة الثيمات المتاحة.
- الحفظ الذري: ملف مؤقت ثم `rename` (كما في `preferences.save`).
- لا حلقات استقصاء (polling)؛ كل شيء قائم على الأحداث وUDS.

## ملفات

- `protocol.md` — تفاصيل الرسائل وحالة الترحيل من مخزن Python.
- `state.blood` — هيكل عظمي تعريفي (ليس كود Blood مُجمَّعاً؛ يُستكمل عند تثبيت الأداة).
