use std::ffi::c_void;

#[inline(never)]
fn adjust(value: i32) -> i32 {
    value.wrapping_add(1)
}

#[inline(never)]
fn score(value: i32) -> i32 {
    adjust(value).wrapping_mul(2)
}

#[no_mangle]
pub extern "system" fn Java_Lab_score(
    _env: *mut c_void, _class: *mut c_void, high: i64, low: i64, value: i32,
) -> i32 {
    // SAFETY: the system class loader keeps this JNI export loaded.
    let span = unsafe { request_capture::begin(Java_Lab_score as *const (), high, low) };
    let result = score(value);
    if let Some(span) = span {
        let _ = span.finish();
    }
    result
}
