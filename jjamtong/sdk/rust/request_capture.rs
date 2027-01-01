//! One synchronous JNI export per request in a trusted local probe.
use std::ffi::{c_char, c_void, CStr, OsStr};
use std::io::{self, Write};
use std::marker::PhantomData;
use std::os::unix::ffi::OsStrExt;
use std::rc::Rc;
use std::time::Instant;

const MAX_SPANS: usize = 8;
const MAX_NAME: usize = 64;
const MAX_NANOS: u128 = 999_999_999_999;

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
    functions: Option<Functions>,
}

struct Function {
    name: &'static str,
    parent: usize,
    offset: u128,
    duration: u128,
}

struct Functions {
    allowed: String,
    start: Instant,
    records: Vec<Function>,
    active: usize,
    invalid: bool,
    _thread: PhantomData<Rc<()>>,
}

/// A synchronous call. Keep the guard until the function returns.
#[must_use = "hold the guard for the duration of the function"]
pub struct FunctionSpan<'a> {
    functions: &'a mut Functions,
    id: usize,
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
    let allowed = std::env::var("JJAM_NATIVE_FUNCTIONS").ok();
    let start = Instant::now();
    let functions = allowed.map(|allowed| Functions {
        allowed,
        start,
        records: Vec::new(),
        active: 0,
        invalid: false,
        _thread: PhantomData,
    });
    Some(Span {
        high,
        low,
        symbol,
        start,
        functions,
    })
}

impl Span {
    /// Start a direct child of the JNI entry. Legacy capture returns `None`.
    pub fn function(&mut self, name: &'static str) -> Option<FunctionSpan<'_>> {
        self.functions.as_mut()?.enter(0, name)
    }

    pub fn finish(self) -> io::Result<()> {
        let elapsed = self.start.elapsed().as_nanos();
        let session = std::env::var("JJAM_SESSION")
            .map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        let mut channel = io::stdout().lock();
        if let Some(functions) = &self.functions {
            if functions.invalid || functions.active != 0 || functions.records.is_empty()
                || elapsed > MAX_NANOS
            {
                writeln!(channel, "FUNCTIONS_PARTIAL")?;
                return channel.flush();
            }
        }
        writeln!(channel, "RUST\t{}\t{:016x}{:016x}\t{}\t{}",
                 session, self.high, self.low, self.symbol, elapsed)?;
        if let Some(functions) = &self.functions {
            write!(channel, "FUNCTIONS\t{}\t{:016x}{:016x}\t{}\t",
                   session, self.high, self.low, functions.records.len())?;
            for (index, record) in functions.records.iter().enumerate() {
                if index > 0 {
                    write!(channel, ";")?;
                }
                write!(channel, "{},{},{},{},{}", index + 1, record.parent,
                       record.offset, record.duration, record.name)?;
            }
            writeln!(channel)?;
        }
        channel.flush()
    }
}

impl Functions {
    fn enter(&mut self, parent: usize, name: &'static str) -> Option<FunctionSpan<'_>> {
        if self.invalid || self.active != parent || self.records.len() == MAX_SPANS
            || name.len() > MAX_NAME || !self.allowed.split(',').any(|item| item == name)
            || !name.split("::").all(|part| {
                let mut bytes = part.bytes();
                bytes.next().is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
                    && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
            })
        {
            self.invalid = true;
            return None;
        }
        let start = Instant::now();
        self.records.push(Function {
            name,
            parent,
            offset: start.duration_since(self.start).as_nanos(),
            duration: 0,
        });
        self.active = self.records.len();
        let id = self.active;
        Some(FunctionSpan { functions: self, id, start })
    }
}

impl FunctionSpan<'_> {
    /// Start a direct child of the current guarded function.
    pub fn function(&mut self, name: &'static str) -> Option<FunctionSpan<'_>> {
        self.functions.enter(self.id, name)
    }
}

impl Drop for FunctionSpan<'_> {
    fn drop(&mut self) {
        if self.functions.active != self.id {
            self.functions.invalid = true;
            return;
        }
        let record = &mut self.functions.records[self.id - 1];
        record.duration = self.start.elapsed().as_nanos();
        self.functions.active = record.parent;
    }
}
