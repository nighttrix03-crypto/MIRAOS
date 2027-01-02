//! mira-pe-scanner — a dependency-free PE scanner for Mira Wine Studio.
//!
//! Parses the DOS header, COFF machine field, optional-header magic and the
//! import table of a Windows PE file, then prints a compact JSON report on
//! stdout. Exits non-zero with an error JSON when the file is not a PE.
//!
//! Usage: mira-pe-scanner <file.exe|.dll|.msi>
//! Output: {"machine": "...", "bits": 32|64|0, "is_msi": bool, "dlls": [...]}

use std::env;
use std::fs;
use std::process::exit;

/// COFF machine codes we recognize.
fn machine_name(code: u16) -> (&'static str, u32) {
    match code {
        0x014C => ("i686 (32-bit)", 32),
        0x8664 => ("x86_64 (64-bit)", 64),
        0xAA64 => ("ARM64", 64),
        0x01C0 => ("ARM (32-bit)", 32),
        0x01F0 => ("StrongARM", 32),
        0x0200 => ("IA-64", 64),
        _ => ("unknown", 0),
    }
}

fn fail(message: &str) -> ! {
    println!("{{\"error\": \"{}\"}}", message.replace('"', "'"));
    exit(1);
}

fn read_u16(data: &[u8], off: usize) -> Option<u16> {
    data.get(off..off + 2).map(|b| u16::from_le_bytes([b[0], b[1]]))
}

fn read_u32(data: &[u8], off: usize) -> Option<u32> {
    data.get(off..off + 4)
        .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

struct Section {
    virtual_address: u32,
    virtual_size: u32,
    raw_pointer: u32,
}

/// Convert a virtual address to a file offset using the section table.
fn rva_to_offset(rva: u32, sections: &[Section]) -> Option<usize> {
    for s in sections {
        let end = s.virtual_address.saturating_add(s.virtual_size.max(1));
        if rva >= s.virtual_address && rva < end {
            return Some((rva - s.virtual_address + s.raw_pointer) as usize);
        }
    }
    None
}

fn parse_pe(data: &[u8]) -> Result<(String, u32, Vec<String>), String> {
    if data.len() < 64 {
        return Err("file too small for a DOS header".into());
    }
    if &data[0..2] != b"MZ" {
        return Err("missing MZ signature".into());
    }
    let pe_off = read_u32(data, 0x3C).ok_or("broken e_lfanew")? as usize;
    if pe_off + 24 > data.len() || &data[pe_off..pe_off + 4] != b"PE\0\0" {
        return Err("missing PE signature".into());
    }

    // COFF header: machine at +0, section count at +2, optional header size +16.
    let machine = read_u16(data, pe_off + 4).ok_or("broken COFF machine")?;
    let sections_n = read_u16(data, pe_off + 6).unwrap_or(0) as usize;
    let optional_size = read_u16(data, pe_off + 20).unwrap_or(0) as usize;
    let optional_off = pe_off + 24;
    if optional_off + optional_size > data.len() {
        return Err("optional header outside file".into());
    }

    // Optional header magic: 0x10B = PE32, 0x20B = PE32+.
    let magic = read_u16(data, optional_off).ok_or("broken optional magic")?;
    let is_pe32_plus = magic == 0x020B;

    // Import table is data directory index 1.
    // PE32:  directories start at optional_off + 96; PE32+: at +112.
    let dirs_off = optional_off + if is_pe32_plus { 112 } else { 96 };
    let import_rva = read_u32(data, dirs_off + 8).unwrap_or(0);
    let import_size = read_u32(data, dirs_off + 12).unwrap_or(0);

    // Section table follows the optional header; 40 bytes each.
    let mut sections: Vec<Section> = Vec::new();
    let sec_off = optional_off + optional_size;
    for i in 0..sections_n {
        let base = sec_off + i * 40;
        if base + 40 > data.len() {
            break;
        }
        sections.push(Section {
            virtual_size: read_u32(data, base + 8).unwrap_or(0),
            virtual_address: read_u32(data, base + 12).unwrap_or(0),
            raw_pointer: read_u32(data, base + 20).unwrap_or(0),
        });
    }

    let (name, bits) = machine_name(machine);
    let mut dlls: Vec<String> = Vec::new();

    if import_rva != 0 && import_size != 0 {
        if let Some(mut off) = rva_to_offset(import_rva, &sections) {
            let entry = if is_pe32_plus { 32 } else { 40 };
            let mut guard = 0;
            while off + entry <= data.len() && guard < 512 {
                guard += 1;
                // IMAGE_IMPORT_DESCRIPTOR: Name is the 4th u32 field.
                let name_rva = match read_u32(data, off + 12) {
                    Some(v) => v,
                    None => break,
                };
                if name_rva == 0 {
                    break; // null terminator descriptor
                }
                match rva_to_offset(name_rva, &sections) {
                    Some(noff) => {
                        let mut end = noff;
                        while end < data.len() && data[end] != 0 {
                            end += 1;
                        }
                        if let Ok(name_bytes) = std::str::from_utf8(&data[noff..end]) {
                            let clean = name_bytes.to_lowercase();
                            if !dlls.contains(&clean) {
                                dlls.push(clean);
                            }
                        }
                    }
                    None => {}
                }
                off += entry;
            }
        }
    }

    dlls.sort();
    Ok((name.to_string(), bits, dlls))
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() != 2 {
        fail("usage: mira-pe-scanner <file>");
    }
    let path = &args[1];
    let lower = path.to_lowercase();
    let is_msi = lower.ends_with(".msi");

    // MSI packages are OLE compound containers, not raw PE files.
    if is_msi {
        println!("{{\"machine\": \"unknown\", \"bits\": 0, \"is_msi\": true, \"dlls\": []}}");
        return;
    }

    let data = match fs::read(path) {
        Ok(d) => d,
        Err(e) => fail(&format!("cannot read file: {e}")),
    };

    match parse_pe(&data) {
        Ok((machine, bits, dlls)) => {
            let mut out = String::new();
            out.push_str("{\"machine\": \"");
            out.push_str(&machine);
            out.push_str("\", \"bits\": ");
            out.push_str(&bits.to_string());
            out.push_str(", \"is_msi\": false, \"dlls\": [");
            for (i, dll) in dlls.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                out.push('"');
                out.push_str(&dll.replace('\\', "/").replace('"', ""));
                out.push('"');
            }
            out.push_str("]}");
            println!("{out}");
        }
        Err(e) => fail(&e),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Build a minimal in-memory PE32+ with one imported DLL and parse it.
    #[test]
    fn parses_synthetic_pe32_plus() {
        // Layout: DOS header (0x40) + PE sig/COFF (24) + optional (112+16*8 dirs)
        // + one section header (40) + section data at 0x1000.
        let mut data = vec![0u8; 0x1100];
        data[0] = b'M';
        data[1] = b'Z';
        let pe_off = 0x40usize;
        data[0x3C..0x40].copy_from_slice(&(pe_off as u32).to_le_bytes());
        data[pe_off..pe_off + 4].copy_from_slice(b"PE\0\0");
        // COFF: machine = x86_64, 1 section, optional size = 112 + 8*16 directories.
        data[pe_off + 4..pe_off + 6].copy_from_slice(&0x8664u16.to_le_bytes());
        data[pe_off + 6..pe_off + 8].copy_from_slice(&1u16.to_le_bytes());
        let opt_size: u16 = 112 + 16 * 16;
        data[pe_off + 20..pe_off + 22].copy_from_slice(&opt_size.to_le_bytes());
        let opt = pe_off + 24;
        data[opt..opt + 2].copy_from_slice(&0x020Bu16.to_le_bytes()); // PE32+ magic
        // Import table directory (index 1) at opt + 112 + 8: RVA 0x1000, size 64.
        let dir = opt + 112 + 8;
        data[dir..dir + 4].copy_from_slice(&0x1000u32.to_le_bytes());
        data[dir + 4..dir + 8].copy_from_slice(&64u32.to_le_bytes());
        // Section header at opt + opt_size: VA 0x1000, VSize 0x100, raw ptr 0x1000.
        let sec = opt + opt_size as usize;
        data[sec + 8..sec + 12].copy_from_slice(&0x100u32.to_le_bytes());
        data[sec + 12..sec + 16].copy_from_slice(&0x1000u32.to_le_bytes());
        data[sec + 20..sec + 24].copy_from_slice(&0x1000u32.to_le_bytes());
        // Section payload: one import descriptor (32 bytes, name RVA 0x1020),
        // then a null descriptor, then the DLL name at 0x1020.
        let payload = 0x1000;
        data[payload + 12..payload + 16].copy_from_slice(&0x1020u32.to_le_bytes());
        data[payload + 0x20] = b'k';
        data[payload + 0x21] = b'e';
        data[payload + 0x22] = b'r';
        data[payload + 0x23] = b'n';
        data[payload + 0x24] = b'e';
        data[payload + 0x25] = b'l';
        data[payload + 0x26] = b'3';
        data[payload + 0x27] = b'2';
        data[payload + 0x28] = b'.';
        data[payload + 0x29] = b'd';
        data[payload + 0x2a] = b'l';
        data[payload + 0x2b] = b'l';

        let (machine, bits, dlls) = parse_pe(&data).expect("parse");
        assert_eq!(machine, "x86_64 (64-bit)");
        assert_eq!(bits, 64);
        assert_eq!(dlls, vec!["kernel32.dll".to_string()]);
    }

    #[test]
    fn rejects_non_pe() {
        let junk = b"this is definitely not a PE file at all".to_vec();
        assert!(parse_pe(&junk).is_err());
    }
}