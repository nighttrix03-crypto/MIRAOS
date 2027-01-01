//! لقطات شاشة من إطار العرض عبر ExportMem.
//!
//! لا نضيف اعتمادية صور خارجية: نشفّر PNG بأنفسنا باستخدام كتل DEFLATE
//! "مخزّنة" (غير مضغوطة) داخل غلاف zlib. لقطات الشاشة تُتخذ يدوياً فقط،
//! لذا الحجم الإضافي مقبول مقابل صفر اعتماديات وبناء خفيف.

use std::{
    fs,
    io,
    path::PathBuf,
    time::{SystemTime, UNIX_EPOCH},
};

/// مسار الحفظ الافتراضي: `~/Pictures/Screenshots/zde-<unix>.png`.
pub fn default_path() -> PathBuf {
    let base = std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| std::env::temp_dir());
    let dir = base.join("Pictures").join("Screenshots");
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    dir.join(format!("zde-{secs}.png"))
}

/// يكتب البايتات الذرية (ملف مؤقت ثم إعادة تسمية) ويعيد المسار النهائي.
pub fn save_png(png: &[u8]) -> io::Result<PathBuf> {
    let path = default_path();
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension("png.part");
    fs::write(&tmp, png)?;
    fs::rename(&tmp, &path)?;
    Ok(path)
}

/// يحول بايتات الإطار من BGRA (ذاكرة little-endian لـ ARGB8888) وأصلها أسفل-يسار
/// (ترتيب أسطر OpenGL) إلى RGBA مرتّب من أعلى إلى أسطر لـ PNG.
pub fn bgra_bottom_up_to_rgba_top_down(bgra: &[u8], width: u32, height: u32) -> Vec<u8> {
    let w = width as usize;
    let h = height as usize;
    let row_bytes = w * 4;
    let mut out = vec![0u8; row_bytes * h];

    for y in 0..h {
        // اقلب المحور الرأسي: مصدر السطر y هو السطر المقابل من الأسفل.
        let src_start = (h - 1 - y) * row_bytes;
        let dst_start = y * row_bytes;
        for x in 0..w {
            let s = src_start + x * 4;
            let d = dst_start + x * 4;
            // BGRA -> RGBA
            out[d] = bgra[s + 2];
            out[d + 1] = bgra[s + 1];
            out[d + 2] = bgra[s];
            // تجاهل ألفا الإطار واكتب ألفا معتمة (الخلفية معتمة أصلاً).
            out[d + 3] = 255;
        }
    }
    out
}

/// يشفر مصفوفة RGBA متواصلة (width*height*4) كملف PNG صالح.
pub fn encode_rgba_png(width: u32, height: u32, rgba: &[u8]) -> Vec<u8> {
    let w = width as usize;
    let h = height as usize;
    let stride = w * 4;

    // بيانات PNG الخام: بايت فلتر (0 = لا فلترة) قبل كل سطر.
    let mut raw = Vec::with_capacity((stride + 1) * h);
    for y in 0..h {
        raw.push(0u8);
        raw.extend_from_slice(&rgba[y * stride..y * stride + stride]);
    }

    let mut out = Vec::with_capacity(raw.len() + raw.len() / 64 + 64);
    out.extend_from_slice(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);

    // IHDR
    let mut ihdr = Vec::with_capacity(13);
    ihdr.extend_from_slice(&width.to_be_bytes());
    ihdr.extend_from_slice(&height.to_be_bytes());
    ihdr.push(8); // bit depth
    ihdr.push(6); // color type = RGBA
    ihdr.push(0); // compression
    ihdr.push(0); // filter
    ihdr.push(0); // interlace
    write_chunk(&mut out, b"IHDR", &ihdr);

    // IDAT: zlib يلفّ دفق DEFLATE.
    let zlib = zlib_stored_stream(&raw);
    write_chunk(&mut out, b"IDAT", &zlib);

    write_chunk(&mut out, b"IEND", &[]);
    out
}

fn write_chunk(out: &mut Vec<u8>, kind: &[u8; 4], data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    out.extend_from_slice(kind);
    out.extend_from_slice(data);
    let mut crc_input = Vec::with_capacity(kind.len() + data.len());
    crc_input.extend_from_slice(kind);
    crc_input.extend_from_slice(data);
    out.extend_from_slice(&crc32(&crc_input).to_be_bytes());
}

/// دفق zlib صالح يستخدم كتل DEFLATE مخزّنة (BTYPE=00) بدون ضغط.
fn zlib_stored_stream(data: &[u8]) -> Vec<u8> {
    const MAX_BLOCK: usize = 65535;
    let mut out = Vec::with_capacity(data.len() + data.len() / MAX_BLOCK * 5 + 6);
    // ترويسة zlib: CM=8 deflate, CINFO=7 (32K نافذة)؛ FCHECK لجعل المعامل يقبل القسمة على 31.
    out.push(0x78);
    out.push(0x01);

    let mut offset = 0;
    while offset < data.len() {
        let len = (data.len() - offset).min(MAX_BLOCK);
        let last = offset + len == data.len();
        out.push(if last { 1 } else { 0 }); // BFINAL + BTYPE=00
        let len16 = len as u16;
        out.extend_from_slice(&len16.to_le_bytes());
        out.extend_from_slice(&(!len16).to_le_bytes());
        out.extend_from_slice(&data[offset..offset + len]);
        offset += len;
    }
    if data.is_empty() {
        // كتلة نهائية فارغة على الأقل.
        out.push(1);
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&(!0u16).to_le_bytes());
    }

    out.extend_from_slice(&adler32(data).to_be_bytes());
    out
}

fn adler32(data: &[u8]) -> u32 {
    const MOD: u32 = 65521;
    let mut a: u32 = 1;
    let mut b: u32 = 0;
    for &byte in data {
        a = (a + byte as u32) % MOD;
        b = (b + a) % MOD;
    }
    (b << 16) | a
}

fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &byte in data {
        crc ^= byte as u32;
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xEDB8_8320 & mask);
        }
    }
    !crc
}
