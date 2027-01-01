use std::ffi::c_void;

#[inline(never)]
fn adjust(value: i32, parent: Option<&mut request_capture::FunctionSpan<'_>>) -> i32 {
    let _span = parent.and_then(|parent| parent.function("adjust"));
    value.wrapping_add(1)
}

#[inline(never)]
fn fallback(value: i32, parent: Option<&mut request_capture::FunctionSpan<'_>>) -> i32 {
    let _span = parent.and_then(|parent| parent.function("fallback"));
    value.saturating_abs()
}

#[inline(never)]
fn score(value: i32, parent: Option<&mut request_capture::Span>) -> i32 {
    let mut span = parent.and_then(|parent| parent.function("score"));
    if value < 0 {
        return fallback(value, span.as_mut());
    }
    let adjusted = adjust(value.wrapping_mul(2), span.as_mut());
    adjust(adjusted, span.as_mut())
}

#[no_mangle]
pub extern "system" fn Java_Lab_score(
    _env: *mut c_void, _class: *mut c_void, high: i64, low: i64, value: i32,
) -> i32 {
    // SAFETY: the system class loader keeps this JNI export loaded.
    let mut span = unsafe { request_capture::begin(Java_Lab_score as *const (), high, low) };
    let result = score(value, span.as_mut());
    if let Some(span) = span {
        let _ = span.finish();
    }
    result
}
