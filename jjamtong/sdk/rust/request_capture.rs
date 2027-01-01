//! One synchronous JNI export per request in a trusted local probe.
use std::ffi::{c_char, c_void, CStr, OsStr};
use std::io::{self, Write};
use std::os::unix::ffi::OsStrExt;
use std::time::Instant;

#[repr(C)]
struct Image {
    file: *const c_char,
    base: *const c_void,
    name: *const c_char,
    address: *const c_void,
}

#[cfg_attr(target_os = "linux", link(name = "dl"))]
extern "C" {
    fn dladdr(address: *const c_void, image: *mut Image) -> i32;
}

pub struct Span {
    high: i64,
    low: i64,
    symbol: String,
    start: Instant,
}

/// # Safety
/// Pass the address of the current exported JNI function. The JVM keeps
/// the library loaded for the lifetime of this probe.
pub unsafe fn begin(export: *const (), high: i64, low: i64) -> Option<Span> {
    let mut image = std::mem::MaybeUninit::uninit();
    // SAFETY: dladdr looks up an address without dereferencing it. Only
    // inspect its output on success and copy loader strings immediately.
    let (file, symbol) = unsafe {
        if dladdr(export.cast(), image.as_mut_ptr()) == 0 {
            return None;
        }
        let info = image.assume_init();
        if info.file.is_null() || info.name.is_null() || info.address != export.cast() {
            return None;
        }
        (
            CStr::from_ptr(info.file).to_bytes().to_owned(),
            CStr::from_ptr(info.name).to_str().ok()?.to_owned(),
        )
    };
    let loaded = std::fs::canonicalize(OsStr::from_bytes(&file)).ok()?;
    if loaded != std::env::current_dir().ok()?.join("probe.native")
        || !symbol.starts_with("Java_")
        || symbol.len() > 256
        || !symbol.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
    {
        return None;
    }
    Some(Span {
        high,
        low,
        symbol,
        start: Instant::now(),
    })
}

impl Span {
    pub fn finish(self) -> io::Result<()> {
        let elapsed = self.start.elapsed().as_nanos();
        let session = std::env::var("JJAM_SESSION")
            .map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        let mut channel = io::stdout().lock();
        writeln!(channel, "RUST\t{}\t{:016x}{:016x}\t{}\t{}",
                 session, self.high, self.low, self.symbol, elapsed)?;
        channel.flush()
    }
}
