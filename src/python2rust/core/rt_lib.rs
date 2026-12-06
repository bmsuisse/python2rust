//! Runtime helpers for python2rust output: Python semantics (floor division, negative indices,
//! Unicode slicing, repr quoting, float formatting) that std Rust spells differently.
#![allow(dead_code)]

use std::cmp::Ordering;

const OVERFLOW: &str = "OverflowError: integer result does not fit in i64";

/// Checked integer arithmetic: Python ints are unbounded, so overflow is reported, never wrapped.
/// These are `const fn`, so constants such as `24 * 60 * 60` are checked at compile time.
pub const fn add(a: i64, b: i64) -> i64 {
    match a.checked_add(b) {
        Some(v) => v,
        None => panic!("OverflowError: integer result does not fit in i64"),
    }
}

pub const fn sub(a: i64, b: i64) -> i64 {
    match a.checked_sub(b) {
        Some(v) => v,
        None => panic!("OverflowError: integer result does not fit in i64"),
    }
}

pub const fn mul(a: i64, b: i64) -> i64 {
    match a.checked_mul(b) {
        Some(v) => v,
        None => panic!("OverflowError: integer result does not fit in i64"),
    }
}

pub const fn neg(a: i64) -> i64 {
    match a.checked_neg() {
        Some(v) => v,
        None => panic!("OverflowError: integer result does not fit in i64"),
    }
}

pub const fn abs(a: i64) -> i64 {
    match a.checked_abs() {
        Some(v) => v,
        None => panic!("OverflowError: integer result does not fit in i64"),
    }
}

/// `a ** b` for a non-negative exponent.
pub const fn pow(a: i64, b: i64) -> i64 {
    if b < 0 || b > u32::MAX as i64 {
        panic!("OverflowError: exponent out of range");
    }
    match a.checked_pow(b as u32) {
        Some(v) => v,
        None => panic!("OverflowError: integer result does not fit in i64"),
    }
}

pub fn sum<I: IntoIterator<Item = i64>>(it: I) -> i64 {
    it.into_iter().fold(0, add)
}

pub fn floordiv(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: division by zero");
    }
    let (q, r) = (a.checked_div(b).expect(OVERFLOW), a % b);
    if r != 0 && ((r < 0) != (b < 0)) { q - 1 } else { q }
}

pub fn floormod(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: division by zero");
    }
    let r = a.checked_rem(b).unwrap_or(0);
    if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r }
}

/// CPython's float_divmod (fmod-based, sign follows the divisor, signed zeros preserved).
fn float_divmod(a: f64, b: f64) -> (f64, f64) {
    if b == 0.0 {
        panic!("ZeroDivisionError: division by zero");
    }
    let mut m = a % b;
    let mut div = (a - m) / b;
    if m != 0.0 {
        if (b < 0.0) != (m < 0.0) {
            m += b;
            div -= 1.0;
        }
    } else {
        m = 0.0_f64.copysign(b);
    }
    let floor = if div != 0.0 {
        let f = div.floor();
        if div - f > 0.5 { f + 1.0 } else { f }
    } else {
        0.0_f64.copysign(a / b)
    };
    (floor, m)
}

pub fn floordiv_f(a: f64, b: f64) -> f64 {
    float_divmod(a, b).0
}

pub fn floormod_f(a: f64, b: f64) -> f64 {
    float_divmod(a, b).1
}

/// `a / b` on floats: Python raises for a zero divisor instead of returning inf or nan.
pub fn div(a: f64, b: f64) -> f64 {
    if b == 0.0 {
        panic!("ZeroDivisionError: division by zero");
    }
    a / b
}

/// `int(x)` for a float: truncates toward zero; NaN, infinities and values outside i64 panic
/// (Python returns a bigint or raises), instead of saturating like an `as` cast.
pub fn float_to_int(x: f64) -> i64 {
    if !x.is_finite() || x >= 9_223_372_036_854_775_808.0 || x < -9_223_372_036_854_775_808.0 {
        panic!("OverflowError: cannot convert float to an i64 integer");
    }
    x as i64
}

/// Python round(): banker's rounding to an int.
pub fn round(x: f64) -> i64 {
    float_to_int(x.round_ties_even())
}

/// Python sum() over floats: CPython 3.12+ uses Neumaier compensated summation.
pub fn sum_f64<I: IntoIterator<Item = f64>>(it: I, start: f64) -> f64 {
    let (mut total, mut comp) = (start, 0.0_f64);
    for x in it {
        let t = total + x;
        if total.abs() >= x.abs() {
            comp += (total - t) + x;
        } else {
            comp += (x - t) + total;
        }
        total = t;
    }
    if comp != 0.0 && comp.is_finite() { total + comp } else { total }
}

/// `range(start, stop, step)` for a step only known at run time.
pub fn range(start: i64, stop: i64, step: i64) -> impl Iterator<Item = i64> {
    if step == 0 {
        panic!("ValueError: range() arg 3 must not be zero");
    }
    std::iter::successors(Some(start), move |&x| x.checked_add(step))
        .take_while(move |&x| if step > 0 { x < stop } else { x > stop })
}

/// Resolve a possibly negative Python index; panics like IndexError when out of range.
pub fn idx(i: i64, len: usize) -> usize {
    idx_in(i, len, "list")
}

/// `idx` for another sequence type: CPython says "`<what>` index out of range".
pub fn idx_in(i: i64, len: usize, what: &str) -> usize {
    let j = if i < 0 { i + len as i64 } else { i };
    if j < 0 || j >= len as i64 {
        panic!("IndexError: {what} index out of range");
    }
    j as usize
}

fn bound(i: Option<i64>, len: i64, default: i64) -> i64 {
    match i {
        None => default,
        Some(i) => (if i < 0 { i + len } else { i }).clamp(0, len),
    }
}

pub fn list_slice<T: Clone>(xs: &[T], start: Option<i64>, stop: Option<i64>) -> Vec<T> {
    let n = xs.len() as i64;
    let (a, b) = (bound(start, n, 0), bound(stop, n, n));
    if a >= b { Vec::new() } else { xs[a as usize..b as usize].to_vec() }
}

/// Slice by characters (not bytes), clamping like Python.
pub fn str_slice(s: &str, start: Option<i64>, stop: Option<i64>) -> String {
    if s.is_ascii() {
        let n = s.len() as i64;
        let (a, b) = (bound(start, n, 0) as usize, bound(stop, n, n) as usize);
        return if a >= b { String::new() } else { s[a..b].to_string() };
    }
    let n = s.chars().count() as i64;
    let (a, b) = (bound(start, n, 0) as usize, bound(stop, n, n) as usize);
    if a >= b {
        return String::new();
    }
    let mut indices = s.char_indices();
    let byte_start = indices.nth(a).map_or(s.len(), |(i, _)| i);
    let byte_end = if b as i64 >= n {
        s.len()
    } else {
        indices.nth(b - a - 1).map_or(s.len(), |(i, _)| i)
    };
    s[byte_start..byte_end].to_string()
}

pub fn str_index(s: &str, i: i64) -> String {
    str_item(s, i).unwrap_or_else(|| panic!("IndexError: string index out of range")).to_string()
}

fn str_item(s: &str, i: i64) -> Option<char> {
    let offset = usize::try_from(if i < 0 { i.unsigned_abs() - 1 } else { i as u64 }).ok()?;
    if s.is_ascii() {
        let index = if i < 0 { s.len().checked_sub(offset.checked_add(1)?)? } else { offset };
        s.as_bytes().get(index).map(|&c| c as char)
    } else if i < 0 {
        s.chars().nth_back(offset)
    } else {
        s.chars().nth(offset)
    }
}

/// Index (in characters) of the first occurrence of `sub`, or -1.
pub fn str_find(s: &str, sub: &str) -> i64 {
    s.find(sub).map_or(-1, |b| s[..b].chars().count() as i64)
}

/// Python repr() of a str: single quotes unless the text contains ' and no ".
pub fn repr_str(s: &str) -> String {
    use std::fmt::Write as _;
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 32 || c as u32 == 127 => {
                let _ = write!(out, "\\x{:02x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// A float in a `{:.N}` field: non-finite values print as Python does (`nan`, `inf`, `-inf`).
pub struct Fixed(pub f64);

impl std::fmt::Display for Fixed {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let x = self.0;
        if x.is_finite() {
            return std::fmt::Display::fmt(&x, f);
        }
        let sign = if x < 0.0 { "-" } else if f.sign_plus() { "+" } else { "" };
        let text = format!("{sign}{}", if x.is_nan() { "nan" } else { "inf" });
        let pad = f.width().unwrap_or(0).saturating_sub(text.len());
        let fill = f.fill().to_string();
        let (left, right) = match f.align() {
            Some(std::fmt::Alignment::Left) => (0, pad),
            Some(std::fmt::Alignment::Center) => (pad / 2, pad - pad / 2),
            _ => (pad, 0),
        };
        write!(f, "{}{text}{}", fill.repeat(left), fill.repeat(right))
    }
}

/// Python str(float): "1.0", "1e+16", "1.5e-05", "inf", "nan".
pub fn fmt_float(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.into();
    }
    // Shortest round-trip digits; on a tie CPython takes the correctly rounded (half-even) ones,
    // which is what exact formatting to the same number of digits gives.
    let shortest = format!("{x:e}");
    let count = shortest.split('e').next().unwrap_or("").chars().filter(char::is_ascii_digit).count();
    let exact = format!("{x:.*e}", count.saturating_sub(1));
    let best = if exact.parse::<f64>() == Ok(x) { exact } else { shortest };
    let (mantissa, exp) = best.split_once('e').unwrap_or((&best, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    let negative = mantissa.starts_with('-');
    let mut digits: String = mantissa.chars().filter(char::is_ascii_digit).collect();
    while digits.len() > 1 && digits.ends_with('0') {
        digits.pop();
    }
    let sign = if negative { "-" } else { "" };
    if x != 0.0 && !(-4..16).contains(&exp) {
        let tail = &digits[1..];
        let dot = if tail.is_empty() { "" } else { "." };
        let esign = if exp < 0 { '-' } else { '+' };
        return format!("{sign}{}{dot}{tail}e{esign}{:02}", &digits[..1], exp.abs());
    }
    let body = if exp < 0 {
        format!("0.{}{digits}", "0".repeat((-exp - 1) as usize))
    } else {
        let int_len = exp as usize + 1;
        if digits.len() <= int_len {
            format!("{digits}{}.0", "0".repeat(int_len - digits.len()))
        } else {
            format!("{}.{}", &digits[..int_len], &digits[int_len..])
        }
    };
    format!("{sign}{body}")
}

pub fn fmt_bool(b: bool) -> String {
    if b { "True" } else { "False" }.to_string()
}

/// Python truthiness of a JSON value.
pub fn truthy(v: &serde_json::Value) -> bool {
    use serde_json::Value;
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn cmp<T: PartialOrd>(a: &T, b: &T) -> Ordering {
    a.partial_cmp(b).unwrap_or(Ordering::Equal)
}

pub fn sort<T: PartialOrd>(xs: &mut [T], reverse: bool) {
    if reverse { xs.sort_by(|a, b| cmp(b, a)) } else { xs.sort_by(cmp) }
}

pub fn sorted<T: PartialOrd, I: IntoIterator<Item = T>>(it: I, reverse: bool) -> Vec<T> {
    let mut v: Vec<T> = it.into_iter().collect();
    sort(&mut v, reverse);
    v
}

pub fn sorted_by_key<T: Clone, K: PartialOrd, I: IntoIterator<Item = T>>(
    it: I,
    mut key: impl FnMut(T) -> K,
    reverse: bool,
) -> Vec<T> {
    let mut v: Vec<(K, T)> = it.into_iter().map(|x| (key(x.clone()), x)).collect();
    if reverse { v.sort_by(|a, b| cmp(&b.0, &a.0)) } else { v.sort_by(|a, b| cmp(&a.0, &b.0)) }
    v.into_iter().map(|(_, x)| x).collect()
}

pub fn sort_by_key<T: Clone, K: PartialOrd>(xs: &mut Vec<T>, key: impl FnMut(T) -> K, reverse: bool) {
    *xs = sorted_by_key(xs.clone(), key, reverse);
}

pub fn min_opt<T: PartialOrd, I: IntoIterator<Item = T>>(it: I) -> Option<T> {
    it.into_iter().reduce(|a, b| if cmp(&b, &a) == Ordering::Less { b } else { a })
}

pub fn max_opt<T: PartialOrd, I: IntoIterator<Item = T>>(it: I) -> Option<T> {
    it.into_iter().reduce(|a, b| if cmp(&b, &a) == Ordering::Greater { b } else { a })
}

pub fn min<T: PartialOrd, I: IntoIterator<Item = T>>(it: I) -> T {
    min_opt(it).expect("ValueError: min() iterable argument is empty")
}

pub fn max<T: PartialOrd, I: IntoIterator<Item = T>>(it: I) -> T {
    max_opt(it).expect("ValueError: max() iterable argument is empty")
}

/// A node of the exception-kind tree: one `static` per Python exception class, linked to its parent.
/// `is_a` walks the chain, so catching a base class catches subclasses exactly like Python.
pub struct ExcKind {
    pub name: &'static str,
    pub parent: Option<&'static ExcKind>,
}

impl ExcKind {
    pub fn is_a(&'static self, ancestor: &'static ExcKind) -> bool {
        let mut cur = Some(self);
        while let Some(kind) = cur {
            if std::ptr::eq(kind, ancestor) {
                return true;
            }
            cur = kind.parent;
        }
        false
    }
}

/// Python's built-in exception classes.
pub mod kinds {
    use super::ExcKind;

    macro_rules! kind {
        ($ident:ident, $name:expr, $parent:expr) => {
            pub static $ident: ExcKind = ExcKind { name: $name, parent: $parent };
        };
    }
    kind!(BASE_EXCEPTION, "BaseException", None);
    kind!(EXCEPTION, "Exception", Some(&BASE_EXCEPTION));
    kind!(ARITHMETIC_ERROR, "ArithmeticError", Some(&EXCEPTION));
    kind!(ZERO_DIVISION_ERROR, "ZeroDivisionError", Some(&ARITHMETIC_ERROR));
    kind!(OVERFLOW_ERROR, "OverflowError", Some(&ARITHMETIC_ERROR));
    kind!(LOOKUP_ERROR, "LookupError", Some(&EXCEPTION));
    kind!(INDEX_ERROR, "IndexError", Some(&LOOKUP_ERROR));
    kind!(KEY_ERROR, "KeyError", Some(&LOOKUP_ERROR));
    kind!(VALUE_ERROR, "ValueError", Some(&EXCEPTION));
    kind!(JSON_DECODE_ERROR, "JSONDecodeError", Some(&VALUE_ERROR));
    kind!(VALIDATION_ERROR, "ValidationError", Some(&VALUE_ERROR));
    kind!(RE_ERROR, "error", Some(&EXCEPTION));
    kind!(TYPE_ERROR, "TypeError", Some(&EXCEPTION));
    kind!(ATTRIBUTE_ERROR, "AttributeError", Some(&EXCEPTION));
    kind!(ASSERTION_ERROR, "AssertionError", Some(&EXCEPTION));
    kind!(RUNTIME_ERROR, "RuntimeError", Some(&EXCEPTION));
    kind!(NOT_IMPLEMENTED_ERROR, "NotImplementedError", Some(&RUNTIME_ERROR));
    kind!(OS_ERROR, "OSError", Some(&EXCEPTION));
    kind!(FILE_NOT_FOUND_ERROR, "FileNotFoundError", Some(&OS_ERROR));
    kind!(TIMEOUT_ERROR, "TimeoutError", Some(&OS_ERROR));
    kind!(STOP_ITERATION, "StopIteration", Some(&EXCEPTION));
    kind!(HTTP_EXCEPTION, "HTTPException", Some(&EXCEPTION));
}

/// The one crate-level error type: a kind in the tree, a message, an optional HTTP status
/// (for FastAPI `HTTPException`), and an optional cause (`raise X from e`).
#[derive(Debug, Clone)]
pub struct PyError {
    pub kind: &'static ExcKind,
    pub message: String,
    pub status: Option<u16>,
    pub cause: Option<Box<PyError>>,
}

impl std::fmt::Debug for ExcKind {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.name)
    }
}

impl PyError {
    /// `message` is the exception's single argument. `message` of the result is `str(e)`: for a
    /// KeyError that is the repr of the argument (`KeyError("k")` prints `'k'`).
    pub fn new(kind: &'static ExcKind, message: impl Into<String>) -> Self {
        let message = message.into();
        let message = if kind.is_a(&kinds::KEY_ERROR) { repr_str(&message) } else { message };
        PyError { kind, message, status: None, cause: None }
    }

    /// A FastAPI `HTTPException(status_code=status, detail=detail)`.
    pub fn http(status: u16, detail: impl Into<String>) -> Self {
        PyError {
            kind: &kinds::HTTP_EXCEPTION,
            message: detail.into(),
            status: Some(status),
            cause: None,
        }
    }

    /// `repr(e)`: the class name and the repr of its argument, like `KeyError('k')`.
    pub fn repr(&self) -> String {
        let arg = if self.kind.is_a(&kinds::KEY_ERROR) {
            self.message.clone() // already the repr of the key
        } else if self.message.is_empty() {
            String::new()
        } else {
            repr_str(&self.message)
        };
        format!("{}({arg})", self.kind.name)
    }

    /// An exception raised without arguments: `str(e)` is empty.
    pub fn bare(kind: &'static ExcKind) -> Self {
        PyError { kind, message: String::new(), status: None, cause: None }
    }

    pub fn with_cause(mut self, cause: PyError) -> Self {
        self.cause = Some(Box::new(cause));
        self
    }

    pub fn is_a(&self, ancestor: &'static ExcKind) -> bool {
        self.kind.is_a(ancestor)
    }
}

impl std::fmt::Display for PyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for PyError {}

/// Zero code points of the Unicode decimal digit ranges (category Nd).
const DIGIT_ZEROS: &[u32] = &[
    0x30, 0x660, 0x6F0, 0x7C0, 0x966, 0x9E6, 0xA66, 0xAE6, 0xB66, 0xBE6, 0xC66, 0xCE6, 0xD66,
    0xDE6, 0xE50, 0xED0, 0xF20, 0x1040, 0x1090, 0x17E0, 0x1810, 0x1946, 0x19D0, 0x1A80, 0x1A90,
    0x1B50, 0x1BB0, 0x1C40, 0x1C50, 0xA620, 0xA8D0, 0xA900, 0xA9D0, 0xA9F0, 0xAA50, 0xABF0,
    0xFF10, 0x104A0, 0x10D30, 0x11066, 0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450, 0x114D0,
    0x11650, 0x116C0, 0x11730, 0x118E0, 0x11950, 0x11C50, 0x11D50, 0x11DA0, 0x16A60, 0x16AC0,
    0x16B50, 0x1D7CE, 0x1D7D8, 0x1D7E2, 0x1D7EC, 0x1D7F6, 0x1E140, 0x1E2F0, 0x1E950, 0x1FBF0,
];

/// A Python numeric literal body as ASCII: stripped, Unicode digits mapped, single underscores
/// between digits removed. None when Python would reject the underscores.
fn ascii_number(s: &str) -> Option<String> {
    let mut out = String::new();
    let mut previous_digit = false;
    let mut chars = s.trim_matches(is_space).chars().peekable();
    while let Some(c) = chars.next() {
        let code = c as u32;
        let digit = DIGIT_ZEROS.iter().find(|z| code >= **z && code < **z + 10).map(|z| code - z);
        if let Some(d) = digit {
            out.push(char::from(b'0' + d as u8));
            previous_digit = true;
            continue;
        }
        if c == '_' {
            let next_digit = chars.peek().is_some_and(|n| n.is_numeric());
            if !(previous_digit && next_digit) {
                return None;
            }
        } else {
            out.push(c);
        }
        previous_digit = false;
    }
    Some(out)
}

/// `int(s)` that reports ValueError as an error value (OverflowError beyond i64).
pub fn try_int(s: &str) -> Result<i64, PyError> {
    let invalid = || {
        PyError::new(
            &kinds::VALUE_ERROR,
            format!("invalid literal for int() with base 10: {}", repr_str(s)),
        )
    };
    let text = ascii_number(s).ok_or_else(invalid)?;
    let body = text.strip_prefix(['+', '-']).unwrap_or(&text);
    if body.is_empty() || !body.bytes().all(|b| b.is_ascii_digit()) {
        return Err(invalid());
    }
    text.parse::<i64>().map_err(|_| {
        PyError::new(&kinds::OVERFLOW_ERROR, "integer does not fit in i64")
    })
}

/// `float(s)` that reports ValueError as an error value.
pub fn try_float(s: &str) -> Result<f64, PyError> {
    let invalid = || {
        PyError::new(&kinds::VALUE_ERROR, format!("could not convert string to float: {}", repr_str(s)))
    };
    ascii_number(s).ok_or_else(invalid)?.parse::<f64>().map_err(|_| invalid())
}

/// `xs[i]` with IndexError as an error value.
pub fn try_idx(i: i64, len: usize) -> Result<usize, PyError> {
    try_idx_in(i, len, "list index out of range")
}

fn try_idx_in(i: i64, len: usize, message: &'static str) -> Result<usize, PyError> {
    let j = if i < 0 { i + len as i64 } else { i };
    if j < 0 || j >= len as i64 {
        return Err(PyError::new(&kinds::INDEX_ERROR, message));
    }
    Ok(j as usize)
}

pub fn try_str_item(s: &str, i: i64) -> Result<String, PyError> {
    str_item(s, i)
        .map(|c| c.to_string())
        .ok_or_else(|| PyError::new(&kinds::INDEX_ERROR, "string index out of range"))
}

pub fn try_add(a: i64, b: i64) -> Result<i64, PyError> {
    a.checked_add(b)
        .ok_or_else(|| PyError::new(&kinds::OVERFLOW_ERROR, "integer result does not fit in i64"))
}

pub fn try_sub(a: i64, b: i64) -> Result<i64, PyError> {
    a.checked_sub(b)
        .ok_or_else(|| PyError::new(&kinds::OVERFLOW_ERROR, "integer result does not fit in i64"))
}

pub fn try_mul(a: i64, b: i64) -> Result<i64, PyError> {
    a.checked_mul(b)
        .ok_or_else(|| PyError::new(&kinds::OVERFLOW_ERROR, "integer result does not fit in i64"))
}

pub fn try_neg(a: i64) -> Result<i64, PyError> {
    a.checked_neg()
        .ok_or_else(|| PyError::new(&kinds::OVERFLOW_ERROR, "integer result does not fit in i64"))
}

pub fn try_pow(a: i64, b: i64) -> Result<i64, PyError> {
    let exp = u32::try_from(b)
        .map_err(|_| PyError::new(&kinds::OVERFLOW_ERROR, "exponent out of range"))?;
    a.checked_pow(exp)
        .ok_or_else(|| PyError::new(&kinds::OVERFLOW_ERROR, "integer result does not fit in i64"))
}

pub fn try_floordiv(a: i64, b: i64) -> Result<i64, PyError> {
    if b == 0 {
        return Err(PyError::new(&kinds::ZERO_DIVISION_ERROR, "division by zero"));
    }
    let Some(q) = a.checked_div(b) else {
        return Err(PyError::new(&kinds::OVERFLOW_ERROR, "integer result does not fit in i64"));
    };
    let r = a % b;
    Ok(if r != 0 && ((r < 0) != (b < 0)) { q - 1 } else { q })
}

pub fn try_floormod(a: i64, b: i64) -> Result<i64, PyError> {
    if b == 0 {
        return Err(PyError::new(&kinds::ZERO_DIVISION_ERROR, "division by zero"));
    }
    Ok(floormod(a, b))
}

pub fn try_floordiv_f(a: f64, b: f64) -> Result<f64, PyError> {
    try_div(a, b)?;
    Ok(floordiv_f(a, b))
}

pub fn try_floormod_f(a: f64, b: f64) -> Result<f64, PyError> {
    try_div(a, b)?;
    Ok(floormod_f(a, b))
}

pub fn try_div(a: f64, b: f64) -> Result<f64, PyError> {
    if b == 0.0 {
        return Err(PyError::new(&kinds::ZERO_DIVISION_ERROR, "division by zero"));
    }
    Ok(a / b)
}

/// `repr()` of the Python values that can be dictionary keys.
pub trait PyRepr {
    fn py_repr(&self) -> String;
}

impl PyRepr for str {
    fn py_repr(&self) -> String {
        repr_str(self)
    }
}

impl PyRepr for String {
    fn py_repr(&self) -> String {
        repr_str(self)
    }
}

impl PyRepr for i64 {
    fn py_repr(&self) -> String {
        self.to_string()
    }
}

impl PyRepr for bool {
    fn py_repr(&self) -> String {
        fmt_bool(*self)
    }
}

impl PyRepr for f64 {
    fn py_repr(&self) -> String {
        fmt_float(*self)
    }
}

impl<T: PyRepr + ?Sized> PyRepr for &T {
    fn py_repr(&self) -> String {
        (**self).py_repr()
    }
}

impl<T: PyRepr> PyRepr for Option<T> {
    fn py_repr(&self) -> String {
        match self {
            Some(v) => v.py_repr(),
            None => "None".to_string(),
        }
    }
}

impl<A: PyRepr, B: PyRepr> PyRepr for (A, B) {
    fn py_repr(&self) -> String {
        format!("({}, {})", self.0.py_repr(), self.1.py_repr())
    }
}

impl<A: PyRepr, B: PyRepr, C: PyRepr> PyRepr for (A, B, C) {
    fn py_repr(&self) -> String {
        format!("({}, {}, {})", self.0.py_repr(), self.1.py_repr(), self.2.py_repr())
    }
}

/// The KeyError for a missing `key` (`d.get(&key).cloned().ok_or_else(|| rt::key_error(&key))?`);
/// `str(e)` is the repr of the key, like CPython.
pub fn key_error<K: PyRepr + ?Sized>(key: &K) -> PyError {
    PyError { kind: &kinds::KEY_ERROR, message: key.py_repr(), status: None, cause: None }
}

/// Unwrap a Result outside any `try`: Python would raise, here it panics with the exception class
/// name as message prefix (so `assert_raises` and callers can still classify it).
pub fn or_panic<T>(r: Result<T, PyError>) -> T {
    match r {
        Ok(v) => v,
        Err(e) => panic!("{}: {}", e.kind.name, e.message),
    }
}

/// `json.loads(s)`; JSONDecodeError is a ValueError. Object key order is preserved
/// (this crate enables serde_json's `preserve_order`).
pub fn json_loads(s: &str) -> Result<serde_json::Value, PyError> {
    serde_json::from_str(s)
        .map_err(|e| PyError::new(&kinds::JSON_DECODE_ERROR, e.to_string()))
}

fn json_string(s: &str, out: &mut String) {
    use std::fmt::Write as _;
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || (c as u32) > 0x7e => {
                let mut units = [0u16; 2];
                for u in c.encode_utf16(&mut units) {
                    let _ = write!(out, "\\u{u:04x}");
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn json_write(v: &serde_json::Value, out: &mut String) {
    use serde_json::Value;
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => match n.as_f64() {
            Some(f) if n.is_f64() => out.push_str(&fmt_float(f)),
            _ => out.push_str(&n.to_string()),
        },
        Value::String(s) => json_string(s, out),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                json_write(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            for (i, (k, item)) in map.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                json_string(k, out);
                out.push_str(": ");
                json_write(item, out);
            }
            out.push('}');
        }
    }
}

/// `json.dumps(v)` with Python's defaults: `", "` and `": "` separators, non-ASCII escaped.
pub fn json_dumps(v: &serde_json::Value) -> String {
    let mut out = String::new();
    json_write(v, &mut out);
    out
}

/// `len(v)` of a JSON value: arrays, objects and strings (in characters).
pub fn value_len(v: &serde_json::Value) -> i64 {
    use serde_json::Value;
    match v {
        Value::Array(a) => a.len() as i64,
        Value::Object(o) => o.len() as i64,
        Value::String(s) => s.chars().count() as i64,
        other => panic!("TypeError: object of type {} has no len()", json_type(other)),
    }
}

fn json_type(v: &serde_json::Value) -> &'static str {
    use serde_json::Value;
    match v {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Number(n) if n.is_f64() => "float",
        Value::Number(_) => "int",
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
    }
}

/// `s.rsplit(sep, maxsplit)`: at most `n` splits, taken from the right, in left-to-right order.
pub fn rsplit_n(s: &str, sep: &str, n: i64) -> Vec<String> {
    let mut parts: Vec<String> = s.rsplitn((n.max(0) + 1) as usize, sep).map(String::from).collect();
    parts.reverse();
    parts
}

/// Constant-time byte comparison (`hmac.compare_digest` / `secrets.compare_digest`).
/// Accepts `String`, `&str`, `Vec<u8>`, or `&[u8]`.
pub fn compare_digest(a: impl AsRef<[u8]>, b: impl AsRef<[u8]>) -> bool {
    let a = a.as_ref();
    let b = b.as_ref();
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0_u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

/// `time.monotonic()` / `time.perf_counter()`: seconds since the first call.
pub fn monotonic() -> f64 {
    static START: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();
    START.get_or_init(std::time::Instant::now).elapsed().as_secs_f64()
}

/// `re.*` over the `regex` crate. Differences from Python's `re` (drift): no look-around or
/// backreferences (the pattern is an `error`), `\d`/`\w` are Unicode in both, and a group that did not
/// take part in a match makes `group(n)` panic instead of returning None.
#[cfg(feature = "regex")]
pub mod re {
    use super::{kinds, PyError};
    use std::cell::RefCell;
    use std::collections::HashMap;

    const MAX_CACHE_ENTRIES: usize = 256;

    thread_local! {
        static CACHE: RefCell<HashMap<String, regex::Regex>> = RefCell::new(HashMap::new());
    }

    fn compiled(pattern: &str) -> Result<regex::Regex, PyError> {
        CACHE.with(|cache| {
            if let Some(re) = cache.borrow().get(pattern) {
                return Ok(re.clone());
            }
            let re = regex::Regex::new(pattern)
                .map_err(|e| PyError::new(&kinds::RE_ERROR, e.to_string()))?;
            let mut map = cache.borrow_mut();
            if map.len() >= MAX_CACHE_ENTRIES {
                map.clear();
            }
            map.insert(pattern.to_string(), re.clone());
            Ok(re)
        })
    }

    /// A match: the text of each group and its span in characters.
    #[derive(Debug, Clone)]
    pub struct Match {
        groups: Vec<Option<(String, usize, usize)>>,
        names: Vec<(String, usize)>,
    }

    impl Match {
        pub fn group(&self, i: i64) -> String {
            self.groups
                .get(i as usize)
                .and_then(|g| g.as_ref())
                .map(|(t, _, _)| t.clone())
                .unwrap_or_else(|| panic!("IndexError: no such group {i}"))
        }

        pub fn named(&self, name: &str) -> String {
            let i = self.names.iter().find(|(n, _)| n == name).map(|(_, i)| *i);
            self.group(i.unwrap_or_else(|| panic!("IndexError: no such group {name}")) as i64)
        }

        pub fn groups(&self) -> Vec<String> {
            self.groups.iter().skip(1).map(|g| g.as_ref().map(|(t, _, _)| t.clone()).unwrap_or_default()).collect()
        }

        pub fn start(&self) -> i64 {
            self.groups[0].as_ref().map_or(-1, |g| g.1 as i64)
        }

        pub fn end(&self) -> i64 {
            self.groups[0].as_ref().map_or(-1, |g| g.2 as i64)
        }
    }

    fn make(re: &regex::Regex, text: &str, caps: &regex::Captures) -> Match {
        let chars = |byte: usize| text[..byte].chars().count();
        let groups = (0..caps.len())
            .map(|i| caps.get(i).map(|m| (m.as_str().to_string(), chars(m.start()), chars(m.end()))))
            .collect();
        let names = re.capture_names().enumerate().filter_map(|(i, n)| n.map(|n| (n.to_string(), i))).collect();
        Match { groups, names }
    }

    fn find(pattern: &str, text: &str) -> Result<Option<Match>, PyError> {
        let re = compiled(pattern)?;
        Ok(re.captures(text).map(|c| make(&re, text, &c)))
    }

    pub fn search(pattern: &str, text: &str) -> Result<Option<Match>, PyError> {
        find(pattern, text)
    }

    /// `re.match`: anchored at the start.
    pub fn match_(pattern: &str, text: &str) -> Result<Option<Match>, PyError> {
        find(&format!("\\A(?:{pattern})"), text)
    }

    pub fn fullmatch(pattern: &str, text: &str) -> Result<Option<Match>, PyError> {
        find(&format!("\\A(?:{pattern})\\z"), text)
    }

    /// Python replacement syntax (`\1`, `\g<name>`) to the regex crate's (`${1}`, `${name}`).
    fn replacement(repl: &str) -> String {
        let mut out = String::new();
        let mut chars = repl.chars().peekable();
        while let Some(c) = chars.next() {
            match c {
                '$' => out.push_str("$$"),
                '\\' => match chars.peek().copied() {
                    Some(d) if d.is_ascii_digit() => {
                        chars.next();
                        out.push_str(&format!("${{{d}}}"));
                    }
                    Some('g') => {
                        chars.next();
                        let name: String = chars.by_ref().skip_while(|c| *c == '<').take_while(|c| *c != '>').collect();
                        out.push_str(&format!("${{{name}}}"));
                    }
                    Some('n') => {
                        chars.next();
                        out.push('\n');
                    }
                    Some(d) => {
                        chars.next();
                        out.push(d);
                    }
                    None => out.push('\\'),
                },
                c => out.push(c),
            }
        }
        out
    }

    pub fn sub(pattern: &str, repl: &str, text: &str) -> Result<String, PyError> {
        Ok(compiled(pattern)?.replace_all(text, replacement(repl).as_str()).into_owned())
    }

    /// `re.findall` for patterns with at most one group (more groups return tuples in Python).
    pub fn findall(pattern: &str, text: &str) -> Result<Vec<String>, PyError> {
        let re = compiled(pattern)?;
        if re.captures_len() > 2 {
            panic!("TypeError: findall with several groups returns tuples (not supported)");
        }
        let group = if re.captures_len() == 2 { 1 } else { 0 };
        Ok(re.captures_iter(text).map(|c| c.get(group).map_or(String::new(), |m| m.as_str().to_string())).collect())
    }

    pub fn split(pattern: &str, text: &str) -> Result<Vec<String>, PyError> {
        Ok(compiled(pattern)?.split(text).map(String::from).collect())
    }

    /// `re.compile(pattern, flags)`: an invalid pattern panics (Python raises at import time).
    /// Flags: re.I = 2, re.M = 8, re.S = 16, re.X = 64.
    #[derive(Debug, Clone)]
    pub struct Pattern {
        source: String,
    }

    impl Pattern {
        pub fn new(pattern: &str, flags: i64) -> Pattern {
            let mut prefix = String::new();
            for (bit, letter) in [(2, 'i'), (8, 'm'), (16, 's'), (64, 'x')] {
                if flags & bit != 0 {
                    prefix.push(letter);
                }
            }
            let source = if prefix.is_empty() { pattern.to_string() } else { format!("(?{prefix}){pattern}") };
            if let Err(e) = compiled(&source) {
                panic!("error: {}", e.message);
            }
            Pattern { source }
        }

        pub fn search(&self, text: &str) -> Option<Match> {
            search(&self.source, text).unwrap()
        }

        pub fn match_(&self, text: &str) -> Option<Match> {
            match_(&self.source, text).unwrap()
        }

        pub fn fullmatch(&self, text: &str) -> Option<Match> {
            fullmatch(&self.source, text).unwrap()
        }

        pub fn sub(&self, repl: &str, text: &str) -> String {
            sub(&self.source, repl, text).unwrap()
        }

        pub fn findall(&self, text: &str) -> Vec<String> {
            findall(&self.source, text).unwrap()
        }

        pub fn split(&self, text: &str) -> Vec<String> {
            split(&self.source, text).unwrap()
        }
    }
}

/// `hashlib.sha256(data)` / `md5(data)`: an immutable digest (`update()` is not supported).
#[cfg(feature = "hash")]
#[derive(Debug, Clone)]
pub struct Digest {
    pub bytes: Vec<u8>,
}

#[cfg(feature = "hash")]
impl Digest {
    pub fn hexdigest(&self) -> String {
        self.bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    pub fn digest(&self) -> Vec<u8> {
        self.bytes.clone()
    }
}

#[cfg(feature = "hash")]
pub fn sha256(data: &[u8]) -> Digest {
    use sha2::Digest as _;
    Digest { bytes: sha2::Sha256::digest(data).to_vec() }
}

#[cfg(feature = "hash")]
pub fn sha384(data: &[u8]) -> Digest {
    use sha2::Digest as _;
    Digest { bytes: sha2::Sha384::digest(data).to_vec() }
}

#[cfg(feature = "hash")]
pub fn sha512(data: &[u8]) -> Digest {
    use sha2::Digest as _;
    Digest { bytes: sha2::Sha512::digest(data).to_vec() }
}

#[cfg(feature = "hash")]
pub fn md5(data: &[u8]) -> Digest {
    use md5::Digest as _;
    Digest { bytes: md5::Md5::digest(data).to_vec() }
}

/// `base64.b64encode` and friends (bytes in, bytes out, like Python).
#[cfg(feature = "base64")]
pub mod b64 {
    use super::{kinds, PyError};
    use base64::Engine as _;

    pub fn encode(data: &[u8]) -> Vec<u8> {
        base64::engine::general_purpose::STANDARD.encode(data).into_bytes()
    }

    pub fn urlsafe_encode(data: &[u8]) -> Vec<u8> {
        base64::engine::general_purpose::URL_SAFE.encode(data).into_bytes()
    }

    // Python's default decoder skips non-alphabet bytes and stops at a padded quantum.
    fn permissive_decode(data: &[u8], urlsafe: bool) -> Result<Vec<u8>, PyError> {
        let mut output = Vec::new();
        let mut bits = 0u32;
        let mut count = 0usize;
        let mut padding = 0usize;
        for &byte in data {
            let value = match byte {
                b'A'..=b'Z' => byte - b'A',
                b'a'..=b'z' => byte - b'a' + 26,
                b'0'..=b'9' => byte - b'0' + 52,
                b'+' => 62,
                b'/' => 63,
                b'-' if urlsafe => 62,
                b'_' if urlsafe => 63,
                b'=' => {
                    padding += 1;
                    if (count == 2 && padding >= 2) || count == 3 {
                        return Ok(output);
                    }
                    continue;
                }
                _ => continue,
            };
            padding = 0;
            bits = (bits << 6) | u32::from(value);
            count += 1;
            if count >= 2 {
                output.push((bits >> (2 * (4 - count))) as u8);
            }
            if count == 4 {
                bits = 0;
                count = 0;
            }
        }
        if count == 0 {
            Ok(output)
        } else {
            Err(PyError::new(&kinds::VALUE_ERROR, "Incorrect padding".to_string()))
        }
    }

    pub fn decode(data: &[u8]) -> Result<Vec<u8>, PyError> {
        permissive_decode(data, false)
    }

    pub fn urlsafe_decode(data: &[u8]) -> Result<Vec<u8>, PyError> {
        permissive_decode(data, true)
    }
}

/// `pydantic.ValidationError` for a value serde refuses (message texts differ from Pydantic's).
pub fn validation_error(e: &serde_json::Error) -> PyError {
    PyError::new(&kinds::VALIDATION_ERROR, e.to_string())
}

/// `model_dump(exclude_none=True)`: drop null members of objects, recursively.
pub fn strip_none(v: serde_json::Value) -> serde_json::Value {
    use serde_json::Value;
    match v {
        Value::Object(map) => Value::Object(
            map.into_iter().filter(|(_, v)| !v.is_null()).map(|(k, v)| (k, strip_none(v))).collect(),
        ),
        Value::Array(items) => Value::Array(items.into_iter().map(strip_none).collect()),
        other => other,
    }
}

/// `value["key"]` on JSON data: KeyError / TypeError as error values.
pub fn value_item(v: &serde_json::Value, key: &str) -> Result<serde_json::Value, PyError> {
    match v {
        serde_json::Value::Object(map) => {
            map.get(key).cloned().ok_or_else(|| key_error(&key))
        }
        other => Err(PyError::new(
            &kinds::TYPE_ERROR,
            format!("'{}' object is not subscriptable by a string", json_type(other)),
        )),
    }
}

/// `value[i]` on a JSON array (negative indices count from the end).
pub fn value_at(v: &serde_json::Value, i: i64) -> Result<serde_json::Value, PyError> {
    match v {
        serde_json::Value::Array(items) => Ok(items[try_idx(i, items.len())?].clone()),
        other => Err(PyError::new(
            &kinds::TYPE_ERROR,
            format!("'{}' object is not subscriptable by an integer", json_type(other)),
        )),
    }
}

/// Python's definition of whitespace: Unicode White_Space plus the U+001C..U+001F separators.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `s.strip()` / `lstrip()` / `rstrip()` without arguments.
pub fn strip(s: &str) -> String {
    s.trim_matches(is_space).to_string()
}

pub fn lstrip(s: &str) -> String {
    s.trim_start_matches(is_space).to_string()
}

pub fn rstrip(s: &str) -> String {
    s.trim_end_matches(is_space).to_string()
}

/// `s.split()`: runs of whitespace separate, no empty parts.
pub fn split_whitespace(s: &str) -> Vec<String> {
    s.split(is_space).filter(|p| !p.is_empty()).map(String::from).collect()
}

// -- Shared<T>: Python's reference semantics ----------------------------------------------------
/// A shared, mutable Python object (list, dict, set, instance). `clone()` copies the HANDLE, never
/// the value (that is what `b = a`, `xs.append(a)`, arguments and attribute stores do in Python);
/// reads go through `borrow()`, changes through `borrow_mut()`. `Rc<RefCell<T>>` by default,
/// `Arc<RwLock<T>>` with the `arc` feature (for async code that must be Send).
#[cfg(not(feature = "arc"))]
pub struct Shared<T>(std::rc::Rc<std::cell::RefCell<T>>);
#[cfg(feature = "arc")]
pub struct Shared<T>(std::sync::Arc<std::sync::RwLock<T>>);

#[cfg(not(feature = "arc"))]
impl<T> Shared<T> {
    pub fn new(value: T) -> Self {
        Shared(std::rc::Rc::new(std::cell::RefCell::new(value)))
    }
    pub fn borrow(&self) -> std::cell::Ref<'_, T> {
        self.0.borrow()
    }
    pub fn borrow_mut(&self) -> std::cell::RefMut<'_, T> {
        self.0.borrow_mut()
    }
    pub fn try_borrow(&self) -> Option<std::cell::Ref<'_, T>> {
        self.0.try_borrow().ok()
    }
    pub fn try_borrow_mut(&self) -> Option<std::cell::RefMut<'_, T>> {
        self.0.try_borrow_mut().ok()
    }
    pub fn ptr_eq(&self, other: &Self) -> bool {
        std::rc::Rc::ptr_eq(&self.0, &other.0)
    }
    pub fn strong_count(&self) -> usize {
        std::rc::Rc::strong_count(&self.0)
    }
    /// Unwrap the inner value without cloning when uniquely owned, else clone it.
    pub fn into_inner(self) -> T
    where
        T: Clone,
    {
        match std::rc::Rc::try_unwrap(self.0) {
            Ok(cell) => cell.into_inner(),
            Err(rc) => rc.borrow().clone(),
        }
    }
}

#[cfg(feature = "arc")]
impl<T> Shared<T> {
    pub fn new(value: T) -> Self {
        Shared(std::sync::Arc::new(std::sync::RwLock::new(value)))
    }
    pub fn borrow(&self) -> std::sync::RwLockReadGuard<'_, T> {
        self.0.read().unwrap_or_else(std::sync::PoisonError::into_inner)
    }
    pub fn borrow_mut(&self) -> std::sync::RwLockWriteGuard<'_, T> {
        self.0.write().unwrap_or_else(std::sync::PoisonError::into_inner)
    }
    pub fn try_borrow(&self) -> Option<std::sync::RwLockReadGuard<'_, T>> {
        match self.0.try_read() {
            Ok(g) => Some(g),
            Err(std::sync::TryLockError::Poisoned(e)) => Some(e.into_inner()),
            Err(std::sync::TryLockError::WouldBlock) => None,
        }
    }
    pub fn try_borrow_mut(&self) -> Option<std::sync::RwLockWriteGuard<'_, T>> {
        match self.0.try_write() {
            Ok(g) => Some(g),
            Err(std::sync::TryLockError::Poisoned(e)) => Some(e.into_inner()),
            Err(std::sync::TryLockError::WouldBlock) => None,
        }
    }
    pub fn ptr_eq(&self, other: &Self) -> bool {
        std::sync::Arc::ptr_eq(&self.0, &other.0)
    }
    pub fn strong_count(&self) -> usize {
        std::sync::Arc::strong_count(&self.0)
    }
    /// Unwrap the inner value without cloning when uniquely owned, else clone it.
    pub fn into_inner(self) -> T
    where
        T: Clone,
    {
        match std::sync::Arc::try_unwrap(self.0) {
            Ok(lock) => lock.into_inner().unwrap_or_else(std::sync::PoisonError::into_inner),
            Err(arc) => arc.read().unwrap_or_else(std::sync::PoisonError::into_inner).clone(),
        }
    }
}

impl<T> Shared<T> {
    /// Clone the inner value out (useful at public API boundaries when removing `Shared<T>`).
    pub fn clone_inner(&self) -> T
    where
        T: Clone,
    {
        self.borrow().clone()
    }

    /// Borrow immutably for the duration of `f` (ensures the guard is dropped before any `.await`).
    pub fn with<R>(&self, f: impl FnOnce(&T) -> R) -> R {
        let guard = self.borrow();
        f(&guard)
    }

    /// Borrow mutably for the duration of `f` (ensures the guard is dropped before any `.await`).
    pub fn with_mut<R>(&self, f: impl FnOnce(&mut T) -> R) -> R {
        let mut guard = self.borrow_mut();
        f(&mut guard)
    }
}

impl<T: Eq> Eq for Shared<T> {}

impl<T: std::fmt::Display> std::fmt::Display for Shared<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        std::fmt::Display::fmt(&*self.borrow(), f)
    }
}

impl<T> Clone for Shared<T> {
    fn clone(&self) -> Self {
        Shared(self.0.clone())
    }
}

impl<T: std::fmt::Debug> std::fmt::Debug for Shared<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        std::fmt::Debug::fmt(&*self.borrow(), f)
    }
}

impl<T: PartialEq> PartialEq for Shared<T> {
    fn eq(&self, other: &Self) -> bool {
        self.ptr_eq(other) || *self.borrow() == *other.borrow()
    }
}

impl<T: Default> Default for Shared<T> {
    fn default() -> Self {
        Shared::new(T::default())
    }
}

impl<T> From<T> for Shared<T> {
    fn from(value: T) -> Self {
        Shared::new(value)
    }
}

impl<T: serde::Serialize> serde::Serialize for Shared<T> {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        self.borrow().serialize(s)
    }
}

impl<'de, T: serde::Deserialize<'de>> serde::Deserialize<'de> for Shared<T> {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        T::deserialize(d).map(Shared::new)
    }
}

// -- module init: import-time code runs once, in source order ----------------------------------
/// The state of one module's import-time code: not started, running, done.
pub struct ModuleInit(std::sync::atomic::AtomicU8);

impl ModuleInit {
    pub const fn new() -> Self {
        ModuleInit(std::sync::atomic::AtomicU8::new(0))
    }
}

impl Default for ModuleInit {
    fn default() -> Self {
        Self::new()
    }
}

/// Run `f` (the module's import-time statements) once. Called again while it runs (a module that
/// imports itself through a cycle) it returns at once: Python also hands out the partly
/// initialised module. Another thread arriving while it runs does not wait.
pub fn module_init(m: &'static ModuleInit, f: impl FnOnce()) {
    use std::sync::atomic::Ordering::SeqCst;
    if m.0.compare_exchange(0, 1, SeqCst, SeqCst).is_ok() {
        f();
        m.0.store(2, SeqCst);
    }
}

/// `module_init` for `python module.py` (`if __name__ == "__main__"` blocks run): panics when the
/// import-time code already ran without them, instead of silently skipping the main block.
pub fn module_main(m: &'static ModuleInit, f: impl FnOnce()) {
    let mut ran = false;
    module_init(m, || {
        ran = true;
        f();
    });
    assert!(ran, "py2rs_main() called after py2rs_module_init(): the main block did not run");
}

/// Read a module value; if the module init has not run yet it runs now (so a crate that only
/// calls one function still sees the values). A value that is still unassigned after that (we are
/// inside the init, before its statement) is Python's NameError.
pub fn module_value<T>(cell: &'static std::sync::OnceLock<T>, name: &str, init: fn()) -> &'static T {
    if let Some(v) = cell.get() {
        return v;
    }
    init();
    cell.get().unwrap_or_else(|| panic!("NameError: name '{name}' is not defined"))
}

/// `module_value` for a value that is not `Sync` (a `Shared` handle): a thread-local cell; the
/// result is a clone of the handle.
pub fn module_value_tl<T: Clone + 'static>(
    cell: &'static std::thread::LocalKey<std::cell::OnceCell<T>>,
    name: &str,
    init: fn(),
) -> T {
    if let Some(v) = cell.with(|c| c.get().cloned()) {
        return v;
    }
    init();
    cell.with(|c| c.get().cloned()).unwrap_or_else(|| panic!("NameError: name '{name}' is not defined"))
}

pub fn module_set_tl<T: 'static>(
    cell: &'static std::thread::LocalKey<std::cell::OnceCell<T>>,
    value: T,
) {
    cell.with(|c| {
        let _ = c.set(value);
    });
}

/// Assign a module value (once: the init runs once).
pub fn module_set<T>(cell: &std::sync::OnceLock<T>, value: T) {
    let _ = cell.set(value);
}

/// `xs.insert(i, x)`: the position Python uses (negative counts from the end, out of range clamps).
pub fn insert_at(i: i64, len: usize) -> usize {
    let len = len as i64;
    (if i < 0 { (i + len).max(0) } else { i.min(len) }) as usize
}

/// `s.title()`: a cased character after an uncased one is upper-cased, the rest lower-cased.
pub fn title(s: &str) -> String {
    let mut out = String::new();
    let mut inside = false;
    for c in s.chars() {
        let cased = c.is_lowercase() || c.is_uppercase();
        if inside {
            out.extend(c.to_lowercase());
        } else {
            out.extend(c.to_uppercase());
        }
        inside = cased;
    }
    out
}

/// `s.capitalize()`: first character upper-cased, the rest lower-cased.
pub fn capitalize(s: &str) -> String {
    let mut chars = s.chars();
    match chars.next() {
        Some(first) => first.to_uppercase().collect::<String>() + &chars.as_str().to_lowercase(),
        None => String::new(),
    }
}

/// `round(x, n)` for floats: correctly rounded (ties to even) for both positive and negative `n`.
pub fn round_digits(x: f64, n: i64) -> f64 {
    if !x.is_finite() || n > 323 {
        return x;
    }
    if n < 0 {
        let exp = (-n).min(309) as i32;
        let factor = 10_f64.powi(exp);
        if !factor.is_finite() {
            return 0.0_f64.copysign(x);
        }
        return (x / factor).round_ties_even() * factor;
    }
    format!("{x:.*}", n as usize).parse().unwrap_or(x)
}

fn group(number: &str) -> String {
    let (sign, body) = number.strip_prefix('-').map_or(("", number), |b| ("-", b));
    let (int_part, frac) = body.find('.').map_or((body, ""), |i| body.split_at(i));
    let mut grouped = String::new();
    for (i, c) in int_part.chars().enumerate() {
        if i > 0 && (int_part.len() - i) % 3 == 0 {
            grouped.push(',');
        }
        grouped.push(c);
    }
    format!("{sign}{grouped}{frac}")
}

/// `f"{n:,}"`.
pub fn group_int(n: i64) -> String {
    group(&n.to_string())
}

/// `f"{x:,.2f}"`.
pub fn group_float(x: f64, digits: i64) -> String {
    if !x.is_finite() {
        return if x.is_nan() { "nan".into() } else if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    group(&format!("{x:.*}", digits.max(0) as usize))
}

/// `str.casefold()`: upper- then lower-casing folds ß -> ss and ligatures like Python does.
pub fn casefold(s: &str) -> String {
    s.to_uppercase().to_lowercase()
}

pub fn partition(s: &str, sep: &str) -> (String, String, String) {
    if sep.is_empty() {
        panic!("ValueError: empty separator");
    }
    match s.split_once(sep) {
        Some((a, b)) => (a.to_string(), sep.to_string(), b.to_string()),
        None => (s.to_string(), String::new(), String::new()),
    }
}

pub fn rpartition(s: &str, sep: &str) -> (String, String, String) {
    if sep.is_empty() {
        panic!("ValueError: empty separator");
    }
    match s.rsplit_once(sep) {
        Some((a, b)) => (a.to_string(), sep.to_string(), b.to_string()),
        None => (String::new(), String::new(), s.to_string()),
    }
}

/// `s.index(sub)`: like `find` but a missing substring is a ValueError.
pub fn try_str_index(s: &str, sub: &str) -> Result<i64, PyError> {
    match str_find(s, sub) {
        -1 => Err(PyError::new(&kinds::VALUE_ERROR, "substring not found")),
        i => Ok(i),
    }
}

/// `s.zfill(width)`: pad with zeros after a leading sign.
pub fn zfill(s: &str, width: i64) -> String {
    let len = s.chars().count() as i64;
    if len >= width {
        return s.to_string();
    }
    let (sign, rest) = match s.chars().next() {
        Some(c @ ('+' | '-')) => (c.to_string(), &s[1..]),
        _ => (String::new(), s),
    };
    format!("{sign}{}{rest}", "0".repeat((width - len) as usize))
}

pub fn ljust(s: &str, width: i64, fill: &str) -> String {
    let pad = (width - s.chars().count() as i64).max(0) as usize;
    format!("{s}{}", fill.repeat(pad))
}

pub fn rjust(s: &str, width: i64, fill: &str) -> String {
    let pad = (width - s.chars().count() as i64).max(0) as usize;
    format!("{}{s}", fill.repeat(pad))
}

/// `html.escape(s)` (quote=True, the default).
pub fn html_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

/// `html.unescape(s)`: common named HTML entities plus decimal/hex numeric character references.
pub fn html_unescape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'&'
            && let Some(rel_end) = s[i + 1..].find(';')
            && rel_end <= 12
        {
            let entity = &s[i + 1..i + 1 + rel_end];
            let decoded = match entity {
                "amp" => Some('&'),
                "lt" => Some('<'),
                "gt" => Some('>'),
                "quot" => Some('"'),
                "apos" => Some('\''),
                "nbsp" => Some('\u{00A0}'),
                _ if entity.starts_with("#x") || entity.starts_with("#X") => {
                    u32::from_str_radix(&entity[2..], 16).ok().and_then(char::from_u32)
                }
                _ if entity.starts_with('#') => {
                    entity[1..].parse::<u32>().ok().and_then(char::from_u32)
                }
                _ => None,
            };
            if let Some(ch) = decoded {
                out.push(ch);
                i += rel_end + 2;
                continue;
            }
        }
        let ch = s[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

/// `orjson.loads(data)` accepting `str` or `bytes`.
pub fn orjson_loads(data: impl AsRef<[u8]>) -> Result<serde_json::Value, PyError> {
    let text = std::str::from_utf8(data.as_ref())
        .map_err(|e| PyError::new(&kinds::JSON_DECODE_ERROR, e.to_string()))?;
    json_loads(text)
}

/// `math.gcd(a, b)` (always non-negative, matching Python).
pub fn gcd(a: i64, b: i64) -> i64 {
    let mut x = a.unsigned_abs();
    let mut y = b.unsigned_abs();
    while y != 0 {
        let r = x % y;
        x = y;
        y = r;
    }
    i64::try_from(x).expect("OverflowError: gcd result outside i64")
}

/// `math.lcm(a, b)` (0 if either is 0, always non-negative, matching Python).
pub fn lcm(a: i64, b: i64) -> i64 {
    if a == 0 || b == 0 {
        return 0;
    }
    let g = gcd(a, b).unsigned_abs();
    let res = (a.unsigned_abs() / g)
        .checked_mul(b.unsigned_abs())
        .and_then(|v| i64::try_from(v).ok());
    res.expect("OverflowError: lcm result outside i64")
}

/// `math.isclose(a, b, rel_tol=1e-9, abs_tol=0.0)`.
pub fn isclose(a: f64, b: f64, rel_tol: f64, abs_tol: f64) -> bool {
    if a == b {
        return true;
    }
    if a.is_infinite() || b.is_infinite() || a.is_nan() || b.is_nan() {
        return false;
    }
    let diff = (a - b).abs();
    diff <= (rel_tol * a.abs().max(b.abs())).max(abs_tol)
}

/// `os.path.basename(p)`.
pub fn os_path_basename(p: &str) -> String {
    if p.ends_with('/') {
        return String::new();
    }
    p.rsplit_once('/').map_or(p, |(_, tail)| tail).to_string()
}

/// `os.path.dirname(p)`.
pub fn os_path_dirname(p: &str) -> String {
    match p.rsplit_once('/') {
        None => String::new(),
        Some(("", _)) => "/".to_string(),
        Some((head, _)) => {
            let trimmed = head.trim_end_matches('/');
            if trimmed.is_empty() { "/".to_string() } else { trimmed.to_string() }
        }
    }
}

/// `os.path.splitext(p)`.
pub fn os_path_splitext(p: &str) -> (String, String) {
    let sep = p.rfind('/');
    let dot = p.rfind('.');
    if let Some(d) = dot {
        let base_start = sep.map_or(0, |s| s + 1);
        if d > base_start && !p[base_start..d].chars().all(|c| c == '.') {
            return (p[..d].to_string(), p[d..].to_string());
        }
    }
    (p.to_string(), String::new())
}

/// `Path.read_text()` / `std::fs::read_to_string` mapped to `PyError(OSError)`.
pub fn fs_read_text(path: impl AsRef<std::path::Path>) -> Result<String, PyError> {
    std::fs::read_to_string(path).map_err(|e| PyError::new(&kinds::OS_ERROR, e.to_string()))
}

/// `Path.read_bytes()` / `std::fs::read` mapped to `PyError(OSError)`.
pub fn fs_read_bytes(path: impl AsRef<std::path::Path>) -> Result<Vec<u8>, PyError> {
    std::fs::read(path).map_err(|e| PyError::new(&kinds::OS_ERROR, e.to_string()))
}

/// `Path.write_text(s)` mapped to `PyError(OSError)`, returning character count like Python.
pub fn fs_write_text(path: impl AsRef<std::path::Path>, data: &str) -> Result<i64, PyError> {
    std::fs::write(path, data).map_err(|e| PyError::new(&kinds::OS_ERROR, e.to_string()))?;
    Ok(data.chars().count() as i64)
}

/// `Path.write_bytes(b)` mapped to `PyError(OSError)`, returning byte count like Python.
pub fn fs_write_bytes(path: impl AsRef<std::path::Path>, data: &[u8]) -> Result<i64, PyError> {
    std::fs::write(path, data).map_err(|e| PyError::new(&kinds::OS_ERROR, e.to_string()))?;
    Ok(data.len() as i64)
}

/// `os.makedirs(path, exist_ok)` / `Path.mkdir(parents, exist_ok)`.
pub fn fs_makedirs(path: impl AsRef<std::path::Path>, parents: bool, exist_ok: bool) -> Result<(), PyError> {
    let p = path.as_ref();
    let res = if parents { std::fs::create_dir_all(p) } else { std::fs::create_dir(p) };
    match res {
        Ok(()) => Ok(()),
        Err(e) if exist_ok && e.kind() == std::io::ErrorKind::AlreadyExists && p.is_dir() => Ok(()),
        Err(e) => Err(PyError::new(&kinds::OS_ERROR, e.to_string())),
    }
}

/// `os.remove(path)` mapped to `PyError(OSError)`.
pub fn fs_remove(path: impl AsRef<std::path::Path>) -> Result<(), PyError> {
    std::fs::remove_file(path).map_err(|e| PyError::new(&kinds::OS_ERROR, e.to_string()))
}

fn percent_encode(s: &str, safe: &str, out: &mut String) {
    use std::fmt::Write as _;
    for b in s.bytes() {
        let c = b as char;
        if b.is_ascii() && (c.is_ascii_alphanumeric() || "_.-~".contains(c) || safe.contains(c)) {
            out.push(c);
        } else {
            let _ = write!(out, "%{b:02X}");
        }
    }
}

/// `urllib.parse.quote(s, safe="/")`.
pub fn url_quote(s: &str, safe: &str) -> String {
    let mut out = String::new();
    percent_encode(s, safe, &mut out);
    out
}

/// `urllib.parse.quote_plus(s, safe="")`: spaces become `+`.
pub fn url_quote_plus(s: &str, safe: &str) -> String {
    url_quote(s, &format!("{safe} ")).replace(' ', "+")
}

/// `urllib.parse.unquote(s)`: invalid escapes stay as written; invalid UTF-8 becomes U+FFFD.
pub fn url_unquote(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        let hex = bytes.get(i + 1..i + 3).and_then(|h| std::str::from_utf8(h).ok());
        match hex.and_then(|h| u8::from_str_radix(h, 16).ok().filter(|_| !h.starts_with('+'))) {
            Some(b) if bytes[i] == b'%' => {
                out.push(b);
                i += 3;
            }
            _ => {
                out.push(bytes[i]);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `urllib.parse.unquote_plus(s)`: `+` becomes space before percent-decoding.
pub fn url_unquote_plus(s: &str) -> String {
    url_unquote(&s.replace('+', " "))
}

/// Result of `urllib.parse.urlparse()` / `urllib.parse.urlsplit()`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedUrl {
    pub scheme: String,
    pub netloc: String,
    pub path: String,
    pub params: String,
    pub query: String,
    pub fragment: String,
}

impl ParsedUrl {
    /// Lowercased hostname without userinfo or port, matching Python `ParseResult.hostname`.
    pub fn hostname(&self) -> Option<String> {
        if self.netloc.is_empty() {
            return None;
        }
        let hostport = self.netloc.rsplit_once('@').map_or(self.netloc.as_str(), |(_, h)| h);
        if hostport.starts_with('[') {
            let end = hostport.find(']')?;
            let host = &hostport[1..end];
            return if host.is_empty() { None } else { Some(host.to_ascii_lowercase()) };
        }
        let host = hostport.split(':').next().unwrap_or("");
        if host.is_empty() { None } else { Some(host.to_ascii_lowercase()) }
    }

    /// Numeric port if present in `netloc`, matching Python `ParseResult.port`.
    pub fn port(&self) -> Option<i64> {
        let hostport = self.netloc.rsplit_once('@').map_or(self.netloc.as_str(), |(_, h)| h);
        let tail = if let Some(rest) = hostport.strip_prefix('[') {
            rest.split_once(']')?.1.strip_prefix(':')?
        } else {
            hostport.rsplit_once(':')?.1
        };
        if tail.is_empty() {
            return None;
        }
        tail.parse::<i64>().ok().filter(|p| (0..=65535).contains(p))
    }

    /// Reconstruct the URL string (`ParseResult.geturl()`).
    pub fn geturl(&self) -> String {
        let mut out = String::new();
        if !self.scheme.is_empty() {
            out.push_str(&self.scheme);
            out.push(':');
        }
        if !self.netloc.is_empty() {
            out.push_str("//");
            out.push_str(&self.netloc);
            if !self.path.is_empty() && !self.path.starts_with('/') {
                out.push('/');
            }
        }
        out.push_str(&self.path);
        if !self.params.is_empty() {
            out.push(';');
            out.push_str(&self.params);
        }
        if !self.query.is_empty() {
            out.push('?');
            out.push_str(&self.query);
        }
        if !self.fragment.is_empty() {
            out.push('#');
            out.push_str(&self.fragment);
        }
        out
    }
}

fn split_url_core(url: &str, with_params: bool) -> ParsedUrl {
    // CPython 3.12+ strips leading ASCII C0 controls & space (<= 0x20) and removes \t/\r/\n.
    let trimmed = url.trim_start_matches(|c: char| (c as u32) <= 0x20);
    let cleaned: std::borrow::Cow<'_, str> =
        if trimmed.contains(['\t', '\r', '\n']) {
            std::borrow::Cow::Owned(trimmed.replace(['\t', '\r', '\n'], ""))
        } else {
            std::borrow::Cow::Borrowed(trimmed)
        };
    let rest = cleaned.as_ref();
    let (rest, fragment) = match rest.split_once('#') {
        Some((a, b)) => (a, b.to_string()),
        None => (rest, String::new()),
    };
    let (rest, query) = match rest.split_once('?') {
        Some((a, b)) => (a, b.to_string()),
        None => (rest, String::new()),
    };
    let (scheme, rest) = if let Some(colon) = rest.find(':') {
        let candidate = &rest[..colon];
        let valid = !candidate.is_empty()
            && candidate.as_bytes()[0].is_ascii_alphabetic()
            && candidate
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'-' | b'.'));
        if valid {
            (candidate.to_ascii_lowercase(), &rest[colon + 1..])
        } else {
            (String::new(), rest)
        }
    } else {
        (String::new(), rest)
    };
    let (netloc, rest) = if let Some(after_slashes) = rest.strip_prefix("//") {
        let end = after_slashes.find('/').unwrap_or(after_slashes.len());
        (after_slashes[..end].to_string(), &after_slashes[end..])
    } else {
        (String::new(), rest)
    };
    let (path, params) = if with_params {
        let last_slash = rest.rfind('/').map_or(0, |i| i + 1);
        if let Some(semi) = rest[last_slash..].find(';') {
            let cut = last_slash + semi;
            (rest[..cut].to_string(), rest[cut + 1..].to_string())
        } else {
            (rest.to_string(), String::new())
        }
    } else {
        (rest.to_string(), String::new())
    };
    ParsedUrl { scheme, netloc, path, params, query, fragment }
}

/// `urllib.parse.urlparse(url)`.
pub fn urlparse(url: &str) -> ParsedUrl {
    split_url_core(url, true)
}

/// `urllib.parse.urlsplit(url)`.
pub fn urlsplit(url: &str) -> ParsedUrl {
    split_url_core(url, false)
}

/// `urllib.parse.urlunparse(components)` from a 6-element slice `[scheme, netloc, path, params, query, fragment]`.
pub fn urlunparse(parts: &[String]) -> String {
    assert_eq!(parts.len(), 6, "ValueError: urlunparse expects a 6-item sequence");
    ParsedUrl {
        scheme: parts[0].clone(),
        netloc: parts[1].clone(),
        path: parts[2].clone(),
        params: parts[3].clone(),
        query: parts[4].clone(),
        fragment: parts[5].clone(),
    }
    .geturl()
}

/// `urllib.parse.urljoin(base, url)` (RFC 3986 resolution for common relative and absolute URLs).
pub fn urljoin(base: &str, url: &str) -> String {
    if base.is_empty() {
        return url.to_string();
    }
    if url.is_empty() {
        return base.to_string();
    }
    if let Some(frag) = url.strip_prefix('#') {
        let base_no_frag = base.split_once('#').map_or(base, |(a, _)| a);
        return format!("{base_no_frag}#{frag}");
    }
    let rel = urlparse(url);
    let b = urlparse(base);
    if !rel.scheme.is_empty() && rel.scheme != b.scheme {
        return url.to_string();
    }
    if !rel.scheme.is_empty() {
        return rel.geturl();
    }
    if !rel.netloc.is_empty() {
        return ParsedUrl { scheme: b.scheme, ..rel }.geturl();
    }
    if rel.path.is_empty() {
        let query = if !rel.query.is_empty() { rel.query } else { b.query };
        return ParsedUrl {
            scheme: b.scheme,
            netloc: b.netloc,
            path: b.path,
            params: b.params,
            query,
            fragment: rel.fragment,
        }
        .geturl();
    }
    let merged = if rel.path.starts_with('/') {
        rel.path
    } else {
        let dir = match b.path.rfind('/') {
            Some(i) => &b.path[..=i],
            None => "/",
        };
        format!("{dir}{}", rel.path)
    };
    let mut segs: Vec<&str> = Vec::new();
    let trailing_slash = merged.ends_with('/') || merged.ends_with("/.") || merged.ends_with("/..");
    for seg in merged.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                segs.pop();
            }
            other => segs.push(other),
        }
    }
    let mut norm = format!("/{}", segs.join("/"));
    if trailing_slash && !norm.ends_with('/') {
        norm.push('/');
    }
    ParsedUrl {
        scheme: b.scheme,
        netloc: b.netloc,
        path: norm,
        params: rel.params,
        query: rel.query,
        fragment: rel.fragment,
    }
    .geturl()
}

/// `urllib.parse.parse_qsl(qs)`: ordered `(key, value)` pairs, skipping blank values by default.
pub fn parse_qsl(qs: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for pair in qs.split('&') {
        if pair.is_empty() {
            continue;
        }
        if let Some((k, v)) = pair.split_once('=') {
            if !v.is_empty() {
                out.push((url_unquote_plus(k), url_unquote_plus(v)));
            }
        }
    }
    out
}

/// `collections.Counter(iterable)`: `(item, count)` pairs in first-seen order.
pub fn counter<T: Eq, I: IntoIterator<Item = T>>(items: I) -> Vec<(T, i64)> {
    let mut out: Vec<(T, i64)> = Vec::new();
    for item in items {
        if let Some((_, count)) = out.iter_mut().find(|(k, _)| k == &item) {
            *count += 1;
        } else {
            out.push((item, 1));
        }
    }
    out
}

/// `urllib.parse.parse_qs(qs)`: `(key, values)` groups in insertion order (collect into `IndexMap`).
pub fn parse_qs(qs: &str) -> Vec<(String, Vec<String>)> {
    let mut out: Vec<(String, Vec<String>)> = Vec::new();
    for (k, v) in parse_qsl(qs) {
        if let Some((_, vals)) = out.iter_mut().find(|(ek, _)| ek == &k) {
            vals.push(v);
        } else {
            out.push((k, vec![v]));
        }
    }
    out
}

/// `urllib.parse.urlencode(pairs)`.
pub fn urlencode<K: AsRef<str>, V: std::fmt::Display, I: IntoIterator<Item = (K, V)>>(pairs: I) -> String {
    let encoded: Vec<String> = pairs
        .into_iter()
        .map(|(k, v)| format!("{}={}", url_quote_plus(k.as_ref(), ""), url_quote_plus(&v.to_string(), "")))
        .collect();
    encoded.join("&")
}

/// Pydantic (lax mode) validation of one model field: coercion, string transforms, constraints.
/// Error texts follow Pydantic's wording but not its structure.
#[cfg(feature = "pydantic")]
pub mod pydantic {
    use serde::de::{Deserialize, Deserializer, Error};
    use serde_json::Value;

    pub enum Rule {
        Ge(f64),
        Gt(f64),
        Le(f64),
        Lt(f64),
        MultipleOf(f64),
        MinLength(usize),
        MaxLength(usize),
        Pattern(&'static str),
        Strip,
        Lower,
        Upper,
    }

    pub trait Field: Sized {
        /// Pydantic's lax parsing from JSON.
        fn parse(v: Value) -> Result<Self, String>;
        fn apply(&mut self, rule: &Rule) -> Result<(), String>;
    }

    /// The body of a generated `deserialize_with` function.
    pub fn field<'de, D: Deserializer<'de>, T: Field>(d: D, rules: &[Rule]) -> Result<T, D::Error> {
        let mut out = T::parse(Value::deserialize(d)?).map_err(D::Error::custom)?;
        for rule in rules {
            out.apply(rule).map_err(D::Error::custom)?;
        }
        Ok(out)
    }

    /// pydantic-core's float check: the remainder may be off by one part in 1e9 of the value.
    fn is_multiple(x: f64, b: f64) -> bool {
        let rem = x % b;
        let threshold = x.abs() / 1e9;
        !(rem.abs() > threshold && (rem - b).abs() > threshold)
    }

    fn number(x: f64, rule: &Rule) -> Result<(), String> {
        use std::cmp::Ordering;
        let bad = |text: &str, bound: f64| Err(format!("Input should be {text} {bound}"));
        match *rule {
            Rule::Ge(b) if !matches!(x.partial_cmp(&b), Some(Ordering::Greater | Ordering::Equal)) => {
                bad("greater than or equal to", b)
            }
            Rule::Gt(b) if !matches!(x.partial_cmp(&b), Some(Ordering::Greater)) => {
                bad("greater than", b)
            }
            Rule::Le(b) if !matches!(x.partial_cmp(&b), Some(Ordering::Less | Ordering::Equal)) => {
                bad("less than or equal to", b)
            }
            Rule::Lt(b) if !matches!(x.partial_cmp(&b), Some(Ordering::Less)) => {
                bad("less than", b)
            }
            Rule::MultipleOf(b) if !is_multiple(x, b) => bad("a multiple of", b),
            _ => Ok(()),
        }
    }

    fn length(len: usize, what: &str, rule: &Rule) -> Result<(), String> {
        match *rule {
            Rule::MinLength(n) if len < n => Err(format!("{what} should have at least {n} items or characters")),
            Rule::MaxLength(n) if len > n => Err(format!("{what} should have at most {n} items or characters")),
            _ => Ok(()),
        }
    }

    impl Field for i64 {
        fn parse(v: Value) -> Result<Self, String> {
            let invalid = || "Input should be a valid integer".to_string();
            match v {
                Value::Bool(b) => Ok(b as i64),
                Value::Number(n) => match n.as_i64() {
                    Some(i) => Ok(i),
                    None => {
                        let f = n.as_f64().ok_or_else(invalid)?;
                        let fits = f.fract() == 0.0 && (-9.223_372_036_854_775e18..=9.223_372_036_854_775e18).contains(&f);
                        if fits && n.is_f64() { Ok(f as i64) } else { Err(invalid()) }
                    }
                },
                Value::String(s) => {
                    let t = s.trim();
                    let t = t.strip_suffix(".0").unwrap_or(t);
                    let ok = !t.starts_with('_') && !t.ends_with('_') && !t.contains("__");
                    t.replace('_', "").parse::<i64>().ok().filter(|_| ok).ok_or_else(invalid)
                }
                _ => Err(invalid()),
            }
        }

        fn apply(&mut self, rule: &Rule) -> Result<(), String> {
            number(*self as f64, rule)
        }
    }

    impl Field for f64 {
        fn parse(v: Value) -> Result<Self, String> {
            let invalid = || "Input should be a valid number".to_string();
            match v {
                Value::Bool(b) => Ok(if b { 1.0 } else { 0.0 }),
                Value::Number(n) => n.as_f64().ok_or_else(invalid),
                Value::String(s) => super::try_float(&s).map_err(|_| invalid()),
                _ => Err(invalid()),
            }
        }

        fn apply(&mut self, rule: &Rule) -> Result<(), String> {
            number(*self, rule)
        }
    }

    impl Field for bool {
        fn parse(v: Value) -> Result<Self, String> {
            let invalid = || "Input should be a valid boolean".to_string();
            match v {
                Value::Bool(b) => Ok(b),
                Value::Number(n) => match n.as_f64() {
                    Some(0.0) => Ok(false),
                    Some(1.0) => Ok(true),
                    _ => Err(invalid()),
                },
                Value::String(s) => match s.to_ascii_lowercase().as_str() {
                    "true" | "t" | "yes" | "y" | "on" | "1" => Ok(true),
                    "false" | "f" | "no" | "n" | "off" | "0" => Ok(false),
                    _ => Err(invalid()),
                },
                _ => Err(invalid()),
            }
        }

        fn apply(&mut self, _rule: &Rule) -> Result<(), String> {
            Ok(())
        }
    }

    impl Field for String {
        fn parse(v: Value) -> Result<Self, String> {
            match v {
                Value::String(s) => Ok(s),
                _ => Err("Input should be a valid string".to_string()),
            }
        }

        fn apply(&mut self, rule: &Rule) -> Result<(), String> {
            match rule {
                Rule::Strip => *self = super::strip(self),
                Rule::Lower => *self = self.to_lowercase(),
                Rule::Upper => *self = self.to_uppercase(),
                Rule::Pattern(p) => {
                    #[cfg(feature = "regex")]
                    if super::re::search(p, self).map_err(|e| e.message)?.is_none() {
                        return Err(format!("String should match pattern '{p}'"));
                    }
                    #[cfg(not(feature = "regex"))]
                    return Err(format!("pattern '{p}' needs the regex feature"));
                }
                other => length(self.chars().count(), "String", other)?,
            }
            Ok(())
        }
    }

    impl<T: Field> Field for Option<T> {
        fn parse(v: Value) -> Result<Self, String> {
            if v.is_null() { Ok(None) } else { T::parse(v).map(Some) }
        }

        fn apply(&mut self, rule: &Rule) -> Result<(), String> {
            self.as_mut().map_or(Ok(()), |v| v.apply(rule))
        }
    }

    impl<T: Field> Field for Vec<T> {
        fn parse(v: Value) -> Result<Self, String> {
            match v {
                Value::Array(items) => items.into_iter().map(T::parse).collect(),
                _ => Err("Input should be a valid list".to_string()),
            }
        }

        fn apply(&mut self, rule: &Rule) -> Result<(), String> {
            length(self.len(), "List", rule)
        }
    }

    /// What Pydantic accepts as a model: a JSON object (never an array), where the last of several
    /// equal keys wins. `W` is a private struct that derives Deserialize.
    pub struct Object<W>(pub W);

    impl<'de, W: serde::de::DeserializeOwned> Deserialize<'de> for Object<W> {
        fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
            let value = Value::deserialize(d)?;
            if !value.is_object() {
                return Err(D::Error::custom("Input should be a valid dictionary or object to extract fields from"));
            }
            W::deserialize(value).map(Object).map_err(D::Error::custom)
        }
    }

    impl<T: Field> Field for super::Shared<T> {
        fn parse(v: Value) -> Result<Self, String> {
            T::parse(v).map(super::Shared::new)
        }

        fn apply(&mut self, rule: &Rule) -> Result<(), String> {
            self.borrow_mut().apply(rule)
        }
    }

    /// A required field of any type: a missing key is an error even for `Option`.
    pub fn required<'de, D: Deserializer<'de>, T: Deserialize<'de>>(d: D) -> Result<T, D::Error> {
        T::deserialize(d)
    }
}

/// `pytest.approx(expected, rel, abs)`: |actual - expected| <= max(rel * |expected|, abs).
pub fn approx_eq(actual: f64, expected: f64, rel: f64, abs: f64) -> bool {
    if actual == expected {
        return true;
    }
    if actual.is_nan() || expected.is_nan() || actual.is_infinite() || expected.is_infinite() {
        return false;
    }
    (actual - expected).abs() <= (rel * expected.abs()).max(abs)
}

/// The exception class name a panic message stands for: our helpers prefix the class name; native
/// Rust panics (direct `xs[0]`, `/ 0`) are classified by their well-known texts.
fn panic_kind(message: &str) -> &str {
    if message.contains("index out of bounds") {
        "IndexError"
    } else if message.contains("divide by zero") || message.contains("divisor of zero") {
        "ZeroDivisionError"
    } else if message.contains("overflow") {
        "OverflowError"
    } else {
        message.split(':').next().unwrap_or("")
    }
}

fn kind_named(name: &str) -> Option<&'static ExcKind> {
    use kinds::*;
    [
        &BASE_EXCEPTION, &EXCEPTION, &ARITHMETIC_ERROR, &ZERO_DIVISION_ERROR, &OVERFLOW_ERROR,
        &LOOKUP_ERROR, &INDEX_ERROR, &KEY_ERROR, &VALUE_ERROR, &JSON_DECODE_ERROR, &VALIDATION_ERROR, &RE_ERROR, &TYPE_ERROR, &ATTRIBUTE_ERROR,
        &ASSERTION_ERROR, &RUNTIME_ERROR, &NOT_IMPLEMENTED_ERROR, &OS_ERROR, &FILE_NOT_FOUND_ERROR,
        &TIMEOUT_ERROR, &STOP_ITERATION, &HTTP_EXCEPTION,
    ]
    .into_iter()
    .find(|k| k.name == name)
}

/// `with pytest.raises(kind): body`. The body returns `Err(e)` when an exception is raised inside
/// it (a lowered `raise`, or a fallible operation); a panic from a callee that panics instead of
/// returning a Result (index, division, ...) counts as the exception its message names.
pub fn assert_raises(kind: &'static ExcKind, body: impl FnOnce() -> Result<(), PyError>) {
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(body)) {
        Ok(Ok(())) => panic!("DID NOT RAISE {}", kind.name),
        Ok(Err(e)) => assert!(e.is_a(kind), "expected {}, raised {}: {}", kind.name, e.kind.name, e.message),
        Err(payload) => {
            let message = payload
                .downcast_ref::<String>()
                .cloned()
                .or_else(|| payload.downcast_ref::<&str>().map(|s| s.to_string()))
                .unwrap_or_default();
            let raised = kind_named(panic_kind(&message));
            assert!(raised.is_some_and(|k| k.is_a(kind)), "expected {}, panicked with: {message}", kind.name);
        }
    }
}

#[cfg(all(test, feature = "regex"))]
mod re_tests {
    use super::*;

    #[test]
    fn re_matches_like_python() {
        let m = re::search(r"(?P<y>\d{4})-(\d{2})", "on 2024-05-17").unwrap().unwrap();
        assert_eq!((m.group(0), m.group(1), m.group(2), m.named("y")), ("2024-05".into(), "2024".into(), "05".into(), "2024".into()));
        assert_eq!((m.start(), m.end()), (3, 10));
        assert!(re::match_(r"\d+", "x1").unwrap().is_none() && re::match_(r"\d+", "12x").unwrap().is_some());
        assert!(re::fullmatch(r"\d+", "12x").unwrap().is_none());
        assert_eq!(re::sub(r"(\w+)@(\w+)", r"\2 at \1$", "joe@example").unwrap(), "example at joe$");
        assert_eq!(re::findall(r"\d+", "a1b22c333").unwrap(), vec!["1", "22", "333"]);
        assert_eq!(re::findall(r"(\d)\w", "a1b22c3d").unwrap(), vec!["1", "2", "3"]);
        assert_eq!(re::split(r"\s*,\s*", "a , b,c").unwrap(), vec!["a", "b", "c"]);
        assert!(re::search("(", "x").unwrap_err().is_a(&kinds::RE_ERROR));
        assert_eq!(re::search("é+", "caféé").unwrap().unwrap().start(), 3);
        let p = re::Pattern::new(r"^hello\s+(\w+)$", 2 | 8);
        assert_eq!(p.search("x\nHELLO  World").unwrap().group(1), "World");
        assert_eq!(p.sub("<\\1>", "Hello a"), "<a>");
        assert!(p.match_("nope").is_none() && p.fullmatch("hello b").is_some());
        assert!(std::panic::catch_unwind(|| re::Pattern::new("(", 0)).is_err());
    }
}

#[cfg(all(test, feature = "hash"))]
mod hash_tests {
    use super::*;

    #[test]
    fn digests_match_known_vectors() {
        assert_eq!(sha256(b"abc").hexdigest(), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!(md5(b"abc").hexdigest(), "900150983cd24fb0d6963f7d28e17f72");
    }
}

#[cfg(all(test, feature = "base64"))]
mod b64_tests {
    use super::*;

    #[test]
    fn base64_round_trip() {
        assert_eq!(b64::encode(b"hello?>"), b"aGVsbG8/Pg==");
        assert_eq!(b64::urlsafe_encode(b"hello?>"), b"aGVsbG8_Pg==");
        assert_eq!(b64::decode(b"aGVsbG8/Pg==").unwrap(), b"hello?>");
        assert_eq!(b64::decode(b"!!").unwrap(), b"");
        for (input, expected) in [
            (b"=Y!Q===ignored".as_slice(), b"a".as_slice()),
            (b"YR==".as_slice(), b"a".as_slice()),
            (b"Y=Q==".as_slice(), b"a".as_slice()),
            (b"YW=Jj".as_slice(), b"abc".as_slice()),
            (b"//8=".as_slice(), &[255, 255][..]),
        ] {
            assert_eq!(b64::decode(input).unwrap(), expected);
        }
        for input in [b"Y".as_slice(), b"YQ", b"YQ=", b"YWJ"] {
            assert!(b64::decode(input).is_err());
        }
        assert_eq!(b64::urlsafe_decode(b"__8=").unwrap(), [255, 255]);
        assert_eq!(b64::urlsafe_decode(b"//8=").unwrap(), [255, 255]);
        assert!(b64::decode(b"__8=").is_err());
    }
}

#[cfg(all(test, feature = "pydantic"))]
mod pydantic_tests {
    use super::pydantic::{field, Object, Rule};
    use serde_json::json;

    fn run<T: super::pydantic::Field>(v: serde_json::Value, rules: &[Rule]) -> Result<T, String> {
        field::<serde_json::Value, T>(v, rules).map_err(|e| e.to_string())
    }

    #[test]
    fn lax_coercion_follows_pydantic() {
        for good in [json!(5), json!("5"), json!(" 5 "), json!(5.0), json!("5.0")] {
            assert_eq!(run::<i64>(good.clone(), &[]), Ok(5), "{good}");
        }
        assert_eq!((run::<i64>(json!("1_000"), &[]), run::<i64>(json!(true), &[])), (Ok(1000), Ok(1)));
        for bad in [json!("x"), json!(5.5), json!(null), json!([]), json!(1e30), json!("_1")] {
            assert!(run::<i64>(bad.clone(), &[]).is_err(), "{bad}");
        }
        assert_eq!((run::<f64>(json!("2.5"), &[]), run::<f64>(json!(2), &[])), (Ok(2.5), Ok(2.0)));
        assert_eq!((run::<bool>(json!("YES"), &[]), run::<bool>(json!(0), &[])), (Ok(true), Ok(false)));
        assert!(run::<bool>(json!("maybe"), &[]).is_err() && run::<bool>(json!(2), &[]).is_err());
        assert!(run::<String>(json!(1), &[]).is_err());
        assert_eq!(run::<Option<i64>>(json!(null), &[Rule::Ge(1.0)]), Ok(None));
        assert_eq!(run::<Vec<i64>>(json!(["1", 2]), &[]), Ok(vec![1, 2]));
    }

    #[test]
    fn models_read_objects_only_and_the_last_duplicate_wins() {
        #[derive(serde::Deserialize, Debug, PartialEq)]
        struct W {
            a: String,
            b: i64,
        }
        let parse = |s: &str| serde_json::from_str::<Object<W>>(s).map(|o| o.0).map_err(|e| e.to_string());
        assert_eq!(parse(r#"{"a": "x", "b": 1}"#), Ok(W { a: "x".into(), b: 1 }));
        assert_eq!(parse(r#"{"a": "x", "b": 1, "b": 2}"#), Ok(W { a: "x".into(), b: 2 }));
        assert!(parse(r#"["x", 1]"#).is_err() && parse("3").is_err() && parse("null").is_err());
    }

    #[test]
    fn constraints_and_transforms_apply_in_order() {
        assert!(run::<i64>(json!(0), &[Rule::Ge(1.0)]).is_err() && run::<i64>(json!(60), &[Rule::Le(60.0)]).is_ok());
        assert!(run::<i64>(json!(60), &[Rule::Lt(60.0)]).is_err() && run::<i64>(json!(1), &[Rule::Gt(1.0)]).is_err());
        assert!(run::<i64>(json!(7), &[Rule::MultipleOf(5.0)]).is_err());
        for ok in [0.3, 0.7, 1.1, 0.0, 12.3] {
            assert!(run::<f64>(json!(ok), &[Rule::MultipleOf(0.1)]).is_ok(), "{ok}");
        }
        assert!(run::<f64>(json!(0.25), &[Rule::MultipleOf(0.1)]).is_err());
        let rules = [Rule::Strip, Rule::MinLength(1)];
        assert!(run::<String>(json!("   "), &rules).is_err());
        assert_eq!(run::<String>(json!(" Ab "), &[Rule::Strip, Rule::Lower]), Ok("ab".to_string()));
        assert_eq!(run::<String>(json!("ab"), &[Rule::Upper, Rule::MaxLength(2)]), Ok("AB".to_string()));
        assert!(run::<Vec<String>>(json!(["a", "b", "c"]), &[Rule::MaxLength(2)]).is_err());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn monotonic_never_goes_back() {
        let a = monotonic();
        assert!(monotonic() >= a);
    }

    #[test]
    fn floor_division_and_modulo_follow_python() {
        assert_eq!((floordiv(-7, 2), floormod(-7, 2)), (-4, 1));
        assert_eq!((floordiv(7, -2), floormod(7, -2)), (-4, -1));
        assert_eq!((floordiv(7, 2), floormod(7, 2)), (3, 1));
        assert_eq!(floordiv_f(-7.0, 2.0), -4.0);
        assert_eq!(floormod_f(-7.5, 2.0), 0.5);
    }

    #[test]
    fn checked_arithmetic_detects_overflow() {
        assert_eq!((add(2, 3), sub(2, 3), mul(4, 5), neg(7), abs(-7), pow(2, 10), sum([1, 2, 3])), (5, -1, 20, -7, 7, 1024, 6));
        assert!(std::panic::catch_unwind(|| add(i64::MAX, 1)).is_err());
        assert!(std::panic::catch_unwind(|| mul(i64::MAX, 2)).is_err());
        assert!(std::panic::catch_unwind(|| pow(2, 64)).is_err());
        assert!(std::panic::catch_unwind(|| pow(2, -1)).is_err());
        assert!(std::panic::catch_unwind(|| floordiv(i64::MIN, -1)).is_err());
        assert_eq!(floormod(i64::MIN, -1), 0);
    }

    #[test]
    fn float_sum_is_compensated_like_python() {
        assert_eq!(sum_f64([0.1, 0.2, 0.3], 0.0), 0.6);
        assert_eq!([0.1, 0.2, 0.3].iter().sum::<f64>(), 0.6000000000000001);
        assert_eq!(sum_f64([1e100, 1.0, -1e100], 0.0), 1.0);
        assert_eq!(sum_f64(Vec::<f64>::new(), 0.5), 0.5);
    }

    #[test]
    fn float_to_int_refuses_what_python_would_bigint() {
        assert_eq!((float_to_int(-3.7), float_to_int(3.99), round(2.5)), (-3, 3, 2));
        for bad in [1e30, f64::NAN, f64::INFINITY, -1e30] {
            assert!(std::panic::catch_unwind(|| float_to_int(bad)).is_err());
        }
    }

    #[test]
    fn exception_tree_and_error_values() {
        use kinds::*;
        assert!(INDEX_ERROR.is_a(&LOOKUP_ERROR) && INDEX_ERROR.is_a(&EXCEPTION));
        assert!(ZERO_DIVISION_ERROR.is_a(&ARITHMETIC_ERROR) && !KEY_ERROR.is_a(&INDEX_ERROR));
        static MY_ERROR: ExcKind = ExcKind { name: "MyError", parent: Some(&VALUE_ERROR) };
        let err = PyError::new(&MY_ERROR, "boom").with_cause(PyError::new(&KEY_ERROR, "k"));
        assert!(err.is_a(&VALUE_ERROR) && err.is_a(&EXCEPTION) && !err.is_a(&TYPE_ERROR));
        assert_eq!(err.to_string(), "boom");
        assert_eq!(err.cause.as_ref().map(|c| c.kind.name), Some("KeyError"));
        assert_eq!(try_int(" 42 ").unwrap(), 42);
        assert!(try_int("x").unwrap_err().is_a(&VALUE_ERROR));
        assert!(try_float("1.5").is_ok() && try_float("z").is_err());
        assert!(try_idx(-1, 3).is_ok() && try_idx(3, 3).unwrap_err().is_a(&LOOKUP_ERROR));
        assert_eq!(try_idx(3, 3).unwrap_err().message, "list index out of range");
        assert_eq!(try_floordiv(1, 0).unwrap_err().message, "division by zero");
        assert_eq!(key_error("b").message, "'b'");
        assert_eq!(key_error(&2_i64).message, "2");
        assert_eq!(key_error(&("a".to_string(), 1_i64)).message, "('a', 1)");
        assert_eq!(PyError::new(&KEY_ERROR, "k").message, "'k'");
        assert_eq!(PyError::new(&VALUE_ERROR, "k").message, "k");
        assert_eq!(PyError::new(&VALUE_ERROR, "bad value").repr(), "ValueError('bad value')");
        assert_eq!((PyError::new(&KEY_ERROR, "k").repr(), PyError::bare(&KEY_ERROR).repr()), ("KeyError('k')".to_string(), "KeyError()".to_string()));
        assert_eq!((PyError::new(&KEY_ERROR, "").message, PyError::bare(&KEY_ERROR).message), ("''".into(), String::new()));
        assert!(try_floordiv(1, 0).unwrap_err().is_a(&ARITHMETIC_ERROR));
        assert_eq!((try_floordiv(-7, 2).unwrap(), try_floormod(-7, 2).unwrap()), (-4, 1));
        assert!(try_div(1.0, 0.0).is_err() && try_div(3.0, 2.0).unwrap() == 1.5);
        assert!(key_error(&"a").is_a(&KEY_ERROR));
    }

    #[test]
    fn json_round_trip_follows_python_formatting() {
        let v = json_loads(r#"{"b": 1, "a": [1.5, "x", null, true], "é": "ü😀\n"}"#).unwrap();
        assert_eq!(
            json_dumps(&v),
            r#"{"b": 1, "a": [1.5, "x", null, true], "\u00e9": "\u00fc\ud83d\ude00\n"}"#
        );
        assert_eq!(json_dumps(&serde_json::json!({"k": 2.0})), r#"{"k": 2.0}"#);
        assert!(json_loads("{").unwrap_err().is_a(&kinds::VALUE_ERROR));
        assert!(json_loads("{").unwrap_err().is_a(&kinds::JSON_DECODE_ERROR));
        assert_eq!(value_len(&serde_json::json!({"a": 1, "b": [1, 2]})), 2);
        assert_eq!(value_len(&serde_json::json!("héé")), 3);
        assert!(std::panic::catch_unwind(|| value_len(&serde_json::json!(1))).is_err());
        assert_eq!(rsplit_n("a.b.c", ".", 1), vec!["a.b", "c"]);
        assert_eq!(rsplit_n("abc", ".", 3), vec!["abc"]);
        assert_eq!(or_panic(Ok::<i64, PyError>(3)), 3);
        assert!(std::panic::catch_unwind(|| or_panic::<i64>(Err(PyError::new(&kinds::KEY_ERROR, "k")))).is_err());
    }

    #[test]
    fn pydantic_and_json_item_helpers() {
        use serde_json::json;
        assert_eq!(strip_none(json!({"a": null, "b": {"c": null, "d": [1, null]}})), json!({"b": {"d": [1, null]}}));
        assert_eq!(value_item(&json!({"a": 1}), "a").unwrap(), json!(1));
        assert!(value_item(&json!({}), "a").unwrap_err().is_a(&kinds::KEY_ERROR));
        assert!(value_item(&json!(1), "a").unwrap_err().is_a(&kinds::TYPE_ERROR));
        assert_eq!(value_at(&json!([1, 2]), -1).unwrap(), json!(2));
        assert!(value_at(&json!([]), 0).unwrap_err().is_a(&kinds::INDEX_ERROR));
        let bad = serde_json::from_str::<serde_json::Value>("{").unwrap_err();
        assert!(validation_error(&bad).is_a(&kinds::VALUE_ERROR));
    }

    #[test]
    fn string_helpers_match_python() {
        assert_eq!(casefold("Straße ﬁ"), "strasse fi");
        assert_eq!(partition("a=b=c", "="), ("a".into(), "=".into(), "b=c".into()));
        assert_eq!(rpartition("a=b=c", "="), ("a=b".into(), "=".into(), "c".into()));
        assert_eq!(rpartition("abc", "="), ("".into(), "".into(), "abc".into()));
        assert!(try_str_index("abc", "z").is_err() && try_str_index("héllo", "l").unwrap() == 2);
        assert_eq!((zfill("42", 5), zfill("-42", 5), zfill("abc", 2)), ("00042".into(), "-0042".into(), "abc".into()));
        assert_eq!((ljust("ab", 4, "."), rjust("ab", 4, " ")), ("ab..".into(), "  ab".into()));
        assert_eq!(html_escape("<a href=\"x\">'&'</a>"), "&lt;a href=&quot;x&quot;&gt;&#x27;&amp;&#x27;&lt;/a&gt;");
        assert_eq!(url_quote("a b/c?é", "/"), "a%20b/c%3F%C3%A9");
        assert_eq!(url_quote("a/b", ""), "a%2Fb");
        assert_eq!(url_quote_plus("a b+c", ""), "a+b%2Bc");
        assert_eq!(url_unquote("a%20b%C3%A9%zz%+1"), "a bé%zz%+1");
        assert_eq!(urlencode([("q", "a b"), ("n", "1&2")]), "q=a+b&n=1%262");
    }

    #[test]
    fn float_divmod_follows_cpython() {
        assert_eq!((floordiv_f(123456.789, 0.0001), floormod_f(7.5, -2.0)), (1234567889.0, -0.5));
        assert!(floormod_f(-0.0, 0.3) == 0.0 && floormod_f(-0.0, 0.3).is_sign_positive());
        assert!(std::panic::catch_unwind(|| floordiv_f(1.0, 0.0)).is_err());
        assert!(std::panic::catch_unwind(|| floormod_f(1.0, 0.0)).is_err());
        assert!(std::panic::catch_unwind(|| div(1.0, 0.0)).is_err());
        assert!(try_floordiv_f(1.0, 0.0).is_err() && try_floormod_f(5.0, 2.0).unwrap() == 1.0);
    }

    #[test]
    fn parsing_and_printing_follow_python() {
        assert_eq!(try_int(" 1_000 ").unwrap(), 1000);
        assert_eq!(try_int("-\u{664}\u{662}").unwrap(), -42);
        for bad in ["_1", "1_", "1__0", "", "+", "1.0", "0x10"] {
            assert!(try_int(bad).is_err(), "{bad}");
        }
        assert!(try_int("99999999999999999999").unwrap_err().is_a(&kinds::OVERFLOW_ERROR));
        assert_eq!(try_float("1_0.5").unwrap(), 10.5);
        assert_eq!(fmt_float(0.30000000000000004 + 1e15), "1000000000000000.2");
        assert_eq!((fmt_float(-0.0), fmt_float(1e-5), fmt_float(123.456)), ("-0.0".into(), "1e-05".into(), "123.456".into()));
        assert_eq!(format!("{:.2}|{:>6.1}|{:<5.0}|", Fixed(f64::NAN), Fixed(f64::INFINITY), Fixed(-f64::INFINITY)), "nan|   inf|-inf |");
        assert_eq!(format!("{:08.2}|{:+.1}", Fixed(-3.5), Fixed(2.0)), "-0003.50|+2.0");
        assert_eq!(strip("\u{1c}x\u{1f}"), "x");
        assert_eq!(split_whitespace("a\u{1c}b  c"), vec!["a", "b", "c"]);
    }

    #[test]
    fn shared_handles_alias_and_values_compare_by_content() {
        let a = Shared::new(vec![1]);
        let b = a.clone();
        b.borrow_mut().push(2);
        assert_eq!(a.borrow().len(), 2);
        assert!(a.ptr_eq(&b) && a == Shared::new(vec![1, 2]));
        assert_eq!(serde_json::to_string(&a).unwrap(), "[1,2]");
        let c: Shared<Vec<i64>> = serde_json::from_str("[3]").unwrap();
        assert_eq!(*c.borrow(), vec![3]);
    }

    static INIT_TEST: ModuleInit = ModuleInit::new();
    static CELL_TEST: std::sync::OnceLock<i64> = std::sync::OnceLock::new();
    static LOG_TEST: std::sync::Mutex<Vec<&'static str>> = std::sync::Mutex::new(Vec::new());

    fn init_test() {
        module_init(&INIT_TEST, || {
            LOG_TEST.lock().unwrap().push("run");
            module_set(&CELL_TEST, 7);
        });
    }

    #[test]
    fn module_init_runs_once_and_values_trigger_it() {
        assert_eq!(*module_value(&CELL_TEST, "CELL", init_test), 7);
        init_test();
        init_test();
        assert_eq!(LOG_TEST.lock().unwrap().len(), 1);
        assert_eq!(*module_value(&CELL_TEST, "CELL", init_test), 7);
        assert!(std::panic::catch_unwind(|| module_main(&INIT_TEST, || {})).is_err());
    }

    #[test]
    fn insert_position_clamps_like_python() {
        assert_eq!((insert_at(0, 3), insert_at(-1, 3), insert_at(-9, 3), insert_at(9, 3)), (0, 2, 0, 3));
    }

    #[test]
    fn title_capitalize_round_and_grouping() {
        assert_eq!((title("hello world-wide o'neil 2nd"), capitalize("hELLO")), ("Hello World-Wide O'Neil 2Nd".into(), "Hello".into()));
        assert_eq!((round_digits(2.675, 2), round_digits(0.125, 2), round_digits(2.5, 0)), (2.67, 0.12, 2.0));
        assert_eq!((group_int(1234567), group_int(-1000), group_int(999)), ("1,234,567".into(), "-1,000".into(), "999".into()));
        assert_eq!(group_float(-1234567.891, 2), "-1,234,567.89");
    }

    #[test]
    fn approx_and_raises_helpers() {
        assert!(approx_eq(0.30000000000000004, 0.3, 1e-6, 1e-12));
        assert!(!approx_eq(0.31, 0.3, 1e-6, 1e-12) && !approx_eq(f64::NAN, f64::NAN, 1e-6, 1e-12));
        assert!(approx_eq(f64::INFINITY, f64::INFINITY, 1e-6, 1e-12));
        assert_raises(&kinds::INDEX_ERROR, || {
            idx(5, 2);
            Ok(())
        });
        assert_raises(&kinds::LOOKUP_ERROR, || Err(PyError::new(&kinds::KEY_ERROR, "k")));
        assert_raises(&kinds::EXCEPTION, || {
            floordiv(1, 0);
            Ok(())
        });
        assert!(std::panic::catch_unwind(|| assert_raises(&kinds::KEY_ERROR, || Ok(()))).is_err());
        assert!(
            std::panic::catch_unwind(|| {
                assert_raises(&kinds::KEY_ERROR, || Err(PyError::new(&kinds::INDEX_ERROR, "")))
            })
            .is_err()
        );
    }

    #[test]
    fn round_is_bankers() {
        assert_eq!((round(0.5), round(1.5), round(2.5), round(-0.5)), (0, 2, 2, 0));
    }

    #[test]
    fn range_with_a_runtime_step() {
        assert_eq!(range(0, 10, 3).collect::<Vec<_>>(), vec![0, 3, 6, 9]);
        assert_eq!(range(10, 0, -4).collect::<Vec<_>>(), vec![10, 6, 2]);
        assert_eq!(range(3, 3, 1).count(), 0);
        assert!(std::panic::catch_unwind(|| range(0, 1, 0).count()).is_err());
    }

    #[test]
    fn negative_indices_resolve_from_the_end() {
        assert_eq!(idx(-1, 3), 2);
        assert_eq!(idx(0, 3), 0);
    }

    #[test]
    fn string_indices_handle_unicode_and_bounds() {
        for text in ["", "abc", "aé🦀e\u{301}"] {
            let chars: Vec<char> = text.chars().collect();
            for i in -(chars.len() as i64)..chars.len() as i64 {
                let expected = chars[idx_in(i, chars.len(), "string")].to_string();
                assert_eq!(str_index(text, i), expected);
                assert_eq!(try_str_item(text, i).unwrap(), expected);
            }
            for i in [i64::MIN, -(chars.len() as i64) - 1, chars.len() as i64, i64::MAX] {
                let error = try_str_item(text, i).unwrap_err();
                assert_eq!(error.kind.name, "IndexError");
                assert_eq!(error.message, "string index out of range");
                let panic = std::panic::catch_unwind(|| str_index(text, i)).unwrap_err();
                let message = panic.downcast_ref::<String>().map(String::as_str)
                    .or_else(|| panic.downcast_ref::<&str>().copied());
                assert_eq!(message, Some("IndexError: string index out of range"));
            }
        }
    }

    #[test]
    #[should_panic(expected = "IndexError")]
    fn out_of_range_index_panics() {
        idx(3, 3);
    }

    #[test]
    fn slices_clamp_and_count_characters() {
        assert_eq!(str_slice("héllo", Some(1), Some(3)), "él");
        assert_eq!(str_slice("héllo", Some(-3), None), "llo");
        assert_eq!(str_slice("abc", Some(5), None), "");
        assert_eq!(str_slice("abc", None, Some(-10)), "");
        assert_eq!(list_slice(&[1, 2, 3, 4], Some(1), Some(-1)), vec![2, 3]);
        assert_eq!(str_index("héllo", -4), "é");
        assert_eq!(str_find("héllo", "l"), 2);
        assert_eq!(str_find("abc", "z"), -1);
    }

    #[test]
    fn repr_picks_python_quotes() {
        assert_eq!(repr_str("a"), "'a'");
        assert_eq!(repr_str("it's"), "\"it's\"");
        assert_eq!(repr_str("a'b\"c"), "'a\\'b\"c'");
        assert_eq!(repr_str("l1\nl2\t\\"), "'l1\\nl2\\t\\\\'");
    }

    #[test]
    fn floats_print_like_python() {
        assert_eq!(fmt_float(1.0), "1.0");
        assert_eq!(fmt_float(0.1), "0.1");
        assert_eq!(fmt_float(-2.5), "-2.5");
        assert_eq!(fmt_float(1e16), "1e+16");
        assert_eq!(fmt_float(1.5e-5), "1.5e-05");
        assert_eq!(fmt_float(f64::INFINITY), "inf");
        assert_eq!(fmt_float(f64::NAN), "nan");
        assert_eq!(fmt_float(0.0), "0.0");
        assert_eq!(fmt_bool(true), "True");
    }

    #[test]
    fn truthiness_of_json_values() {
        use serde_json::json;
        assert!(!truthy(&json!(null)) && !truthy(&json!([])) && !truthy(&json!("")) && !truthy(&json!(0)));
        assert!(truthy(&json!({"a": 1})) && truthy(&json!("x")) && truthy(&json!(2.5)));
    }

    #[test]
    fn sorting_is_stable_and_supports_keys_and_reverse() {
        assert_eq!(sorted(vec![3, 1, 2], false), vec![1, 2, 3]);
        assert_eq!(sorted(vec![3, 1, 2], true), vec![3, 2, 1]);
        let words = vec!["bb", "a", "cc", "d"];
        assert_eq!(sorted_by_key(words.clone(), |w| w.len(), false), vec!["a", "d", "bb", "cc"]);
        assert_eq!(sorted_by_key(words, |w| w.len(), true), vec!["bb", "cc", "a", "d"]);
        let mut xs = vec![2.5, -1.0, 9.0];
        sort(&mut xs, false);
        assert_eq!(xs, vec![-1.0, 2.5, 9.0]);
    }

    #[test]
    fn min_and_max_over_iterables() {
        assert_eq!(min([3, 1, 2]), 1);
        assert_eq!(max(vec![1.5, 9.5, 2.0]), 9.5);
        assert_eq!(min_opt(Vec::<i64>::new()), None);
        assert_eq!(max_opt([1, 2]), Some(2));
    }

    #[test]
    fn shared_ergonomics_and_negative_round_digits_and_try_arith() {
        let s = Shared::new(vec![1, 2, 3]);
        assert_eq!(s.strong_count(), 1);
        assert_eq!(s.with(|v| v.len()), 3);
        s.with_mut(|v| v.push(4));
        assert_eq!(s.clone_inner(), vec![1, 2, 3, 4]);
        let alias = s.clone();
        assert_eq!(s.strong_count(), 2);
        assert_eq!(alias.into_inner(), vec![1, 2, 3, 4]);
        assert_eq!(s.strong_count(), 1);
        assert_eq!(s.into_inner(), vec![1, 2, 3, 4]);

        assert_eq!(round_digits(1234.0, -2), 1200.0);
        assert_eq!(round_digits(25.0, -1), 20.0);
        assert_eq!(round_digits(35.0, -1), 40.0);
        assert_eq!(round_digits(1.0, -400), 0.0);

        assert!(try_add(i64::MAX, 1).unwrap_err().is_a(&kinds::OVERFLOW_ERROR));
        assert!(try_sub(i64::MIN, 1).unwrap_err().is_a(&kinds::OVERFLOW_ERROR));
        assert!(try_mul(i64::MAX, 2).unwrap_err().is_a(&kinds::OVERFLOW_ERROR));
        assert!(try_neg(i64::MIN).unwrap_err().is_a(&kinds::OVERFLOW_ERROR));
        assert!(try_pow(2, 64).unwrap_err().is_a(&kinds::OVERFLOW_ERROR));
        assert!(try_floordiv(i64::MIN, -1).unwrap_err().is_a(&kinds::OVERFLOW_ERROR));

        assert_eq!(str_slice("abcdef", Some(1), Some(-1)), "bcde");
        assert_eq!(str_slice("🦀aéb", Some(1), Some(3)), "aé");
        assert!(compare_digest("secret", "secret"));
        assert!(!compare_digest("secret", "secreT"));
        assert!(!compare_digest(b"abc", b"abcd"));
    }
}

/// FastAPI / Pydantic wire-compatibility helpers: typed `ApiError`, post-parse `Check` trait,
/// Pydantic-shaped 422 validation errors, last-value-wins query parsing, and lax int/bool coercion.
/// Zero extra crate dependencies (uses `serde` + `serde_json` already in `python2rust-rt`).
#[cfg(feature = "fastapi")]
pub mod fastapi {
    use std::borrow::Cow;
    use std::fmt;

    use serde::Serialize;
    use serde_json::{Value, json};

    use super::{PyError, kinds};

    /// Post-parse domain checks for a typed request (bounds, patterns, cross-field rules).
    pub trait Check {
        fn check(&self) -> Result<(), ApiError> {
            Ok(())
        }
    }

    impl<T: Check> Check for Option<T> {
        fn check(&self) -> Result<(), ApiError> {
            self.as_ref().map_or(Ok(()), Check::check)
        }
    }

    /// `Err(ApiError::invalid(loc, msg))` unless `ok`.
    pub fn ensure(ok: bool, loc: impl Serialize, msg: impl Into<String>) -> Result<(), ApiError> {
        if ok { Ok(()) } else { Err(ApiError::invalid(loc, msg)) }
    }

    /// Character-counted bounds (Unicode scalar values, matching Python `len(s)`).
    pub fn ensure_chars(
        text: &str,
        loc: impl Serialize,
        min: usize,
        max: usize,
    ) -> Result<(), ApiError> {
        let count = text.chars().count();
        if count < min {
            return Err(ApiError::invalid(
                loc,
                format!("must have at least {min} characters"),
            ));
        }
        if count > max {
            return Err(ApiError::invalid(
                loc,
                format!("must have at most {max} characters"),
            ));
        }
        Ok(())
    }

    /// Unified FastAPI-compatible API error type.
    ///
    /// Wire shapes:
    /// - `Detail`: `{"detail": "<message>"}` (standard FastAPI `HTTPException`)
    /// - `Validation`: `{"detail": [{"type", "loc", "msg", ...}]}`, status 422
    /// - `Status`: bare HTTP status with empty body
    /// - `Code`: `{"error": "<code>"}`
    #[derive(Debug, Clone, PartialEq)]
    pub enum ApiError {
        Detail { status: u16, message: Cow<'static, str>, retry_after: Option<u64> },
        Validation(Vec<Value>),
        Status(u16),
        Code { status: u16, code: &'static str },
    }

    impl ApiError {
        pub fn new(status: u16, message: impl Into<Cow<'static, str>>) -> Self {
            Self::Detail { status, message: message.into(), retry_after: None }
        }

        pub fn bad_request(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(400, message)
        }

        pub fn unauthorized(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(401, message)
        }

        pub fn forbidden(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(403, message)
        }

        pub fn not_found(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(404, message)
        }

        pub fn conflict(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(409, message)
        }

        pub fn method_not_allowed(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(405, message)
        }

        pub fn unprocessable(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(422, message)
        }

        pub fn too_many_requests(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(429, message)
        }

        pub fn unavailable(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(503, message)
        }

        pub fn bad_gateway(message: impl Into<Cow<'static, str>>) -> Self {
            Self::new(502, message)
        }

        /// Bare HTTP status response without a JSON body.
        pub const fn status(status: u16) -> Self {
            Self::Status(status)
        }

        /// Structured `{"error": "<code>"}` error response.
        pub const fn code(status: u16, code: &'static str) -> Self {
            Self::Code { status, code }
        }

        /// Generic 500 response: never leaks internal causes to the client.
        pub fn internal() -> Self {
            Self::new(500, "internal error")
        }

        #[must_use]
        pub fn retry_after(mut self, secs: u64) -> Self {
            if let Self::Detail { retry_after, .. } = &mut self {
                *retry_after = Some(secs);
            }
            self
        }

        pub fn invalid(loc: impl Serialize, msg: impl Into<String>) -> Self {
            Self::Validation(vec![json!({
                "type": "value_error",
                "loc": loc,
                "msg": msg.into(),
            })])
        }

        pub fn status_code(&self) -> u16 {
            match self {
                Self::Detail { status, .. } | Self::Status(status) | Self::Code { status, .. } => {
                    *status
                }
                Self::Validation(_) => 422,
            }
        }

        pub fn retry_after_secs(&self) -> Option<u64> {
            match self {
                Self::Detail { retry_after, .. } => *retry_after,
                _ => None,
            }
        }

        /// FastAPI wire JSON body (`None` for bare `Status` responses).
        pub fn body_json(&self) -> Option<Value> {
            match self {
                Self::Detail { message, .. } => Some(json!({ "detail": message })),
                Self::Validation(errors) => Some(json!({ "detail": errors })),
                Self::Status(_) => None,
                Self::Code { code, .. } => Some(json!({ "error": code })),
            }
        }
    }

    impl fmt::Display for ApiError {
        fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            match self {
                Self::Detail { status, message, .. } => write!(f, "{status}: {message}"),
                Self::Validation(_) => f.write_str("request validation failed"),
                Self::Status(status) => write!(f, "{status}"),
                Self::Code { status, code } => write!(f, "{status}: {code}"),
            }
        }
    }

    impl std::error::Error for ApiError {}

    impl From<PyError> for ApiError {
        fn from(err: PyError) -> Self {
            if let Some(status) = err.status {
                return Self::new(status, err.message);
            }
            if err.is_a(&kinds::VALIDATION_ERROR) {
                return Self::unprocessable(err.message);
            }
            if err.is_a(&kinds::VALUE_ERROR) {
                return Self::bad_request(err.message);
            }
            Self::internal()
        }
    }

    /// Build one Pydantic-shaped validation error without `ctx`.
    pub fn field_error(
        kind: impl AsRef<str>,
        loc: impl Serialize,
        msg: impl AsRef<str>,
        input: impl Serialize,
    ) -> Value {
        json!({
            "type": kind.as_ref(),
            "loc": loc,
            "msg": msg.as_ref(),
            "input": input,
        })
    }

    /// Build one Pydantic-shaped validation error with a `ctx` object.
    pub fn field_error_ctx(
        kind: impl AsRef<str>,
        loc: impl Serialize,
        msg: impl AsRef<str>,
        input: impl Serialize,
        ctx: impl Serialize,
    ) -> Value {
        json!({
            "type": kind.as_ref(),
            "loc": loc,
            "msg": msg.as_ref(),
            "input": input,
            "ctx": ctx,
        })
    }

    /// Pydantic `missing` error (`Field required`, `input: null`).
    pub fn missing(loc: impl Serialize) -> Value {
        field_error("missing", loc, "Field required", Value::Null)
    }

    /// Pydantic `model_attributes_type` error when a JSON body is not an object.
    pub fn model_attributes_type(input: impl Serialize) -> Value {
        field_error(
            "model_attributes_type",
            ["body"],
            "Input should be a valid dictionary or object to extract fields from",
            input,
        )
    }

    /// Pydantic string validation (`string_type`, `string_too_short`, `string_too_long`); counts Unicode chars.
    pub fn str_issue(
        input: &Value,
        loc: impl Serialize,
        min_chars: usize,
        max_chars: usize,
    ) -> Option<Value> {
        let Some(text) = input.as_str() else {
            return Some(field_error("string_type", loc, "Input should be a valid string", input));
        };
        let length = text.chars().count();
        let (kind, bound, key, limit) = if length < min_chars {
            ("string_too_short", "least", "min_length", min_chars)
        } else if length > max_chars {
            ("string_too_long", "most", "max_length", max_chars)
        } else {
            return None;
        };
        let plural = if limit == 1 { "" } else { "s" };
        let msg = format!("String should have at {bound} {limit} character{plural}");
        Some(field_error_ctx(kind, loc, msg, input, json!({ key: limit })))
    }

    /// Pydantic v2 lax boolean coercion (`0`/`1`, `"true"`/`"yes"`/`"on"`/`"t"`, etc.).
    pub fn pydantic_bool(value: &Value) -> Option<bool> {
        if let Some(b) = value.as_bool() {
            return Some(b);
        }
        if let Some(n) = value.as_i64() {
            return match n {
                0 => Some(false),
                1 => Some(true),
                _ => None,
            };
        }
        if let Some(f) = value.as_f64() {
            return match f {
                0.0 => Some(false),
                1.0 => Some(true),
                _ => None,
            };
        }
        match value.as_str()?.to_ascii_lowercase().as_str() {
            "1" | "true" | "t" | "yes" | "y" | "on" => Some(true),
            "0" | "false" | "f" | "no" | "n" | "off" => Some(false),
            _ => None,
        }
    }

    /// Pydantic v2 lax integer coercion (accepts whole floats and digit strings with underscores, rejects fractions).
    pub fn pydantic_int(value: &Value) -> Result<i128, (&'static str, &'static str)> {
        const TYPE: (&str, &str) = ("int_type", "Input should be a valid integer");
        const PARSE: (&str, &str) = (
            "int_parsing",
            "Input should be a valid integer, unable to parse string as an integer",
        );
        const SIZE: (&str, &str) = (
            "int_parsing_size",
            "Unable to parse input string as an integer, exceeded maximum size",
        );
        match value {
            Value::Bool(b) => Ok(i128::from(*b)),
            Value::Number(num) => {
                if let Some(i) = num.as_i64().map(i128::from).or_else(|| num.as_u64().map(i128::from))
                {
                    return Ok(i);
                }
                let f = num.as_f64().ok_or(TYPE)?;
                if !(i64::MIN as f64..i64::MAX as f64).contains(&f) {
                    Err(SIZE)
                } else if f.fract() != 0.0 {
                    Err((
                        "int_from_float",
                        "Input should be a valid integer, got a number with a fractional part",
                    ))
                } else {
                    Ok(f as i128)
                }
            }
            Value::String(s) => {
                let text = s.trim();
                let integer = if let Some((head, frac)) = text.split_once('.') {
                    if frac.is_empty() || !frac.bytes().all(|b| b == b'0') {
                        return Err(PARSE);
                    }
                    head
                } else {
                    text
                };
                let digits = integer.strip_prefix(['+', '-']).unwrap_or(integer);
                let bytes = digits.as_bytes();
                if digits.is_empty()
                    || !bytes.iter().enumerate().all(|(n, &b)| {
                        b.is_ascii_digit()
                            || (b == b'_'
                                && n > 0
                                && bytes[n - 1].is_ascii_digit()
                                && bytes.get(n + 1).is_some_and(u8::is_ascii_digit))
                    })
                {
                    return Err(PARSE);
                }
                let normalized = integer.replace('_', "");
                if normalized.trim_start_matches(['+', '-']).len() > 4300 {
                    return Err(SIZE);
                }
                Ok(normalized.parse().unwrap_or_else(|_| {
                    if integer.starts_with('-') { i128::MIN } else { i128::MAX }
                }))
            }
            _ => Err(TYPE),
        }
    }

    /// Bounded [`pydantic_int`] returning a Pydantic-shaped `greater_than_equal` / `less_than_equal` issue.
    pub fn int_issue(input: &Value, loc: impl Serialize, ge: i128, le: i128) -> Result<i128, Value> {
        match pydantic_int(input) {
            Ok(v) if v < ge => Err(field_error_ctx(
                "greater_than_equal",
                loc,
                format!("Input should be greater than or equal to {ge}"),
                input,
                json!({ "ge": ge }),
            )),
            Ok(v) if v > le => Err(field_error_ctx(
                "less_than_equal",
                loc,
                format!("Input should be less than or equal to {le}"),
                input,
                json!({ "le": le }),
            )),
            Ok(v) => Ok(v),
            Err((kind, msg)) => Err(field_error(kind, loc, msg, input)),
        }
    }

    fn pct_decode(s: &str) -> String {
        let bytes = s.as_bytes();
        let mut out = Vec::with_capacity(bytes.len());
        let mut i = 0;
        while i < bytes.len() {
            if bytes[i] == b'+' {
                out.push(b' ');
                i += 1;
            } else if bytes[i] == b'%' && i + 2 < bytes.len() {
                if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                    out.push((hi << 4) | lo);
                    i += 3;
                    continue;
                }
                out.push(bytes[i]);
                i += 1;
            } else {
                out.push(bytes[i]);
                i += 1;
            }
        }
        String::from_utf8_lossy(&out).into_owned()
    }

    fn hex_val(b: u8) -> Option<u8> {
        match b {
            b'0'..=b'9' => Some(b - b'0'),
            b'a'..=b'f' => Some(b - b'a' + 10),
            b'A'..=b'F' => Some(b - b'A' + 10),
            _ => None,
        }
    }

    /// Decode a URL query string with FastAPI's last-value-wins rule, preserving first key position.
    pub fn query_pairs(query: Option<&str>) -> Vec<(String, String)> {
        let mut out: Vec<(String, String)> = Vec::new();
        let Some(raw) = query else {
            return out;
        };
        for part in raw.split('&') {
            if part.is_empty() {
                continue;
            }
            let (k, v) = part.split_once('=').unwrap_or((part, ""));
            let key = pct_decode(k);
            let val = pct_decode(v);
            if let Some(existing) = out.iter_mut().find(|(ek, _)| *ek == key) {
                existing.1 = val;
            } else {
                out.push((key, val));
            }
        }
        out
    }

    /// Accumulates multiple Pydantic-shaped validation issues so one 422 response reports every
    /// invalid field together (matching Pydantic v2).
    #[derive(Debug, Default, Clone)]
    pub struct ValidationCollector {
        errors: Vec<Value>,
    }

    impl ValidationCollector {
        pub fn new() -> Self {
            Self { errors: Vec::new() }
        }

        pub fn push(&mut self, issue: Value) {
            self.errors.push(issue);
        }

        pub fn push_opt(&mut self, issue: Option<Value>) {
            if let Some(err) = issue {
                self.errors.push(err);
            }
        }

        pub fn check_str(&mut self, input: &Value, loc: impl Serialize, min_chars: usize, max_chars: usize) {
            self.push_opt(str_issue(input, loc, min_chars, max_chars));
        }

        pub fn check_int(&mut self, input: &Value, loc: impl Serialize, ge: i128, le: i128) -> Option<i128> {
            match int_issue(input, loc, ge, le) {
                Ok(v) => Some(v),
                Err(err) => {
                    self.errors.push(err);
                    None
                }
            }
        }

        pub fn is_empty(&self) -> bool {
            self.errors.is_empty()
        }

        pub fn len(&self) -> usize {
            self.errors.len()
        }

        /// Return `Ok(())` when no issues were collected, else `Err(ApiError::Validation(..))`.
        pub fn finish(self) -> Result<(), ApiError> {
            if self.errors.is_empty() {
                Ok(())
            } else {
                Err(ApiError::Validation(self.errors))
            }
        }
    }

    /// Typed FastAPI-compatible query-string wrapper (last-value-wins, Pydantic-shaped 422s).
    #[derive(Debug, Default, Clone, PartialEq, Eq)]
    pub struct QueryMap {
        pairs: Vec<(String, String)>,
    }

    impl QueryMap {
        pub fn parse(raw: Option<&str>) -> Self {
            Self { pairs: query_pairs(raw) }
        }

        pub fn pairs(&self) -> &[(String, String)] {
            &self.pairs
        }

        pub fn get(&self, key: &str) -> Option<&str> {
            self.pairs.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
        }

        pub fn required_str(&self, key: &str, min_chars: usize, max_chars: usize) -> Result<String, ApiError> {
            let Some(val) = self.get(key) else {
                return Err(ApiError::Validation(vec![missing(["query", key])]));
            };
            if let Some(issue) = str_issue(&Value::String(val.to_owned()), ["query", key], min_chars, max_chars) {
                return Err(ApiError::Validation(vec![issue]));
            }
            Ok(val.to_owned())
        }

        pub fn optional_str(
            &self,
            key: &str,
            min_chars: usize,
            max_chars: usize,
        ) -> Result<Option<String>, ApiError> {
            let Some(val) = self.get(key) else {
                return Ok(None);
            };
            if let Some(issue) = str_issue(&Value::String(val.to_owned()), ["query", key], min_chars, max_chars) {
                return Err(ApiError::Validation(vec![issue]));
            }
            Ok(Some(val.to_owned()))
        }

        pub fn int(&self, key: &str, default: Option<i128>, ge: i128, le: i128) -> Result<i128, ApiError> {
            let Some(raw) = self.get(key) else {
                return default.ok_or_else(|| ApiError::Validation(vec![missing(["query", key])]));
            };
            int_issue(&Value::String(raw.to_owned()), ["query", key], ge, le)
                .map_err(|issue| ApiError::Validation(vec![issue]))
        }

        pub fn bool(&self, key: &str, default: Option<bool>) -> Result<bool, ApiError> {
            let Some(raw) = self.get(key) else {
                return default.ok_or_else(|| ApiError::Validation(vec![missing(["query", key])]));
            };
            pydantic_bool(&Value::String(raw.to_owned())).ok_or_else(|| {
                ApiError::Validation(vec![field_error(
                    "bool_parsing",
                    ["query", key],
                    "Input should be a valid boolean, unable to interpret input",
                    raw,
                )])
            })
        }
    }

    #[cfg(feature = "axum")]
    impl axum::response::IntoResponse for ApiError {
        fn into_response(self) -> axum::response::Response {
            let status = axum::http::StatusCode::from_u16(self.status_code())
                .unwrap_or(axum::http::StatusCode::INTERNAL_SERVER_ERROR);
            let retry_after = self.retry_after_secs();
            let mut resp = match self.body_json() {
                Some(body) => (status, axum::Json(body)).into_response(),
                None => status.into_response(),
            };
            if let Some(secs) = retry_after {
                resp.headers_mut()
                    .insert(axum::http::header::RETRY_AFTER, axum::http::HeaderValue::from(secs));
            }
            resp
        }
    }

    /// Axum JSON extractor that deserializes `T` AND runs [`Check::check`], returning FastAPI-shaped
    /// 422 responses on malformed JSON, type mismatches, or domain validation errors.
    ///
    /// Place auth/caller extractors BEFORE `ValidatedJson<T>` in handler signatures so 401/403
    /// always runs before 422.
    #[cfg(feature = "axum")]
    #[derive(Debug, Clone)]
    pub struct ValidatedJson<T>(pub T);

    #[cfg(feature = "axum")]
    impl<S, T> axum::extract::FromRequest<S> for ValidatedJson<T>
    where
        S: Send + Sync,
        T: serde::de::DeserializeOwned + Check,
    {
        type Rejection = ApiError;

        async fn from_request(
            req: axum::extract::Request,
            state: &S,
        ) -> Result<Self, Self::Rejection> {
            let axum::Json(value) = axum::Json::<T>::from_request(req, state).await.map_err(|rej| {
                ApiError::Validation(vec![field_error(
                    "json_invalid",
                    ["body"],
                    rej.body_text(),
                    Value::Null,
                )])
            })?;
            value.check()?;
            Ok(Self(value))
        }
    }

    /// Axum query extractor backed by [`QueryMap`] (last-value-wins, never rejects repeated keys).
    #[cfg(feature = "axum")]
    #[derive(Debug, Clone)]
    pub struct LastWinsQuery(pub QueryMap);

    #[cfg(feature = "axum")]
    impl<S: Send + Sync> axum::extract::FromRequestParts<S> for LastWinsQuery {
        type Rejection = std::convert::Infallible;

        async fn from_request_parts(
            parts: &mut axum::http::request::Parts,
            _state: &S,
        ) -> Result<Self, Self::Rejection> {
            Ok(Self(QueryMap::parse(parts.uri.query())))
        }
    }
}

#[cfg(all(test, feature = "fastapi"))]
mod fastapi_tests {
    use super::fastapi::*;
    use super::*;
    use serde_json::json;

    #[test]
    fn api_error_shapes_and_py_error_conversion() {
        let err = ApiError::not_found("missing item");
        assert_eq!(err.status_code(), 404);
        assert_eq!(err.body_json(), Some(json!({ "detail": "missing item" })));

        let retry = ApiError::unavailable("busy").retry_after(30);
        assert_eq!(retry.status_code(), 503);
        assert_eq!(retry.retry_after_secs(), Some(30));

        let http = ApiError::from(PyError::http(403, "forbidden"));
        assert_eq!(http.status_code(), 403);
        assert_eq!(http.body_json(), Some(json!({ "detail": "forbidden" })));

        let internal = ApiError::from(PyError::new(&kinds::RUNTIME_ERROR, "secret db url"));
        assert_eq!(internal.status_code(), 500);
        assert_eq!(internal.body_json(), Some(json!({ "detail": "internal error" })));
    }

    #[test]
    fn ensure_chars_counts_unicode_scalars() {
        assert!(ensure_chars("üüü", ["body", "name"], 3, 3).is_ok());
        let err = ensure_chars("üü", ["body", "name"], 3, 9).unwrap_err();
        assert_eq!(err.status_code(), 422);
    }

    #[test]
    fn pydantic_coercion_and_issues_match_fastapi() {
        assert_eq!(pydantic_bool(&json!("yes")), Some(true));
        assert_eq!(pydantic_bool(&json!("off")), Some(false));
        assert_eq!(pydantic_bool(&json!(1)), Some(true));
        assert_eq!(pydantic_bool(&json!("maybe")), None);

        assert_eq!(int_issue(&json!("7"), ["query", "limit"], 1, 10), Ok(7));
        assert_eq!(int_issue(&json!("1_0"), ["query", "limit"], 1, 10), Ok(10));
        let frac = int_issue(&json!(1.5), ["body", "n"], 1, 10).unwrap_err();
        assert_eq!(frac["type"], "int_from_float");
        let low = int_issue(&json!(0), ["query", "limit"], 1, 10).unwrap_err();
        assert_eq!(low["type"], "greater_than_equal");
        assert_eq!(low["ctx"]["ge"], 1);

        let short = str_issue(&json!(""), ["body", "q"], 1, 10).unwrap();
        assert_eq!(short["type"], "string_too_short");
        assert_eq!(short["msg"], "String should have at least 1 character");
    }

    #[test]
    fn url_html_math_and_os_path_helpers_match_python() {
        assert_eq!(url_unquote_plus("a+b%20c%2Fd"), "a b c/d");
        let parsed = urlparse("https://User:Pass@Example.COM:8443/api/v1;p=1?k=a+b&k=2#top");
        assert_eq!(parsed.scheme, "https");
        assert_eq!(parsed.hostname().as_deref(), Some("example.com"));
        assert_eq!(parsed.port(), Some(8443));
        assert_eq!(parsed.path, "/api/v1");
        assert_eq!(parsed.params, "p=1");
        assert_eq!(parsed.query, "k=a+b&k=2");
        assert_eq!(parsed.fragment, "top");
        assert_eq!(
            parsed.geturl(),
            "https://User:Pass@Example.COM:8443/api/v1;p=1?k=a+b&k=2#top"
        );
        assert_eq!(urljoin("https://example.com/a/b/c.html", "../d?x=1"), "https://example.com/a/d?x=1");
        assert_eq!(
            parse_qsl("a=1&b=hello+world&a=2&empty="),
            vec![
                ("a".into(), "1".into()),
                ("b".into(), "hello world".into()),
                ("a".into(), "2".into()),
            ]
        );
        let qs = parse_qs("a=1&a=2&b=x");
        assert_eq!(
            qs,
            vec![
                ("a".into(), vec!["1".into(), "2".into()]),
                ("b".into(), vec!["x".into()]),
            ]
        );
        assert_eq!(html_unescape("a &amp; b &lt; &#65; &#x42;"), "a & b < A B");
        assert_eq!(gcd(-12, 18), 6);
        assert_eq!(lcm(12, 18), 36);
        assert_eq!(lcm(0, 5), 0);
        assert!(isclose(1.0, 1.0 + 1e-10, 1e-9, 0.0));
        assert!(!isclose(1.0, 1.1, 1e-9, 0.0));
        assert_eq!(os_path_basename("/a/b/c.txt"), "c.txt");
        assert_eq!(os_path_dirname("/a/b/c.txt"), "/a/b");
        assert_eq!(os_path_splitext("/a/b/file.tar.gz"), ("/a/b/file.tar".into(), ".gz".into()));
        assert_eq!(os_path_splitext("/a/.bashrc"), ("/a/.bashrc".into(), String::new()));
        assert_eq!(orjson_loads(b"{\"k\": 1}").unwrap()["k"], 1);
    }

    #[test]
    fn option_py_repr_matches_python() {
        let some_str: Option<String> = Some("hi".to_string());
        let none_str: Option<String> = None;
        let some_int: Option<i64> = Some(42);
        assert_eq!(some_str.py_repr(), "'hi'");
        assert_eq!(none_str.py_repr(), "None");
        assert_eq!(some_int.py_repr(), "42");
    }

    #[test]
    fn query_pairs_keeps_first_position_and_last_value() {
        let pairs = query_pairs(Some("a=1&b=2&a=3&c=%C3%BC+x"));
        assert_eq!(
            pairs,
            vec![
                ("a".into(), "3".into()),
                ("b".into(), "2".into()),
                ("c".into(), "ü x".into()),
            ]
        );
        assert!(query_pairs(None).is_empty());
    }

    #[test]
    fn query_map_and_validation_collector_emit_pydantic_422() {
        let qm = QueryMap::parse(Some("q=hello&limit=5&limit=25&active=yes"));
        assert_eq!(qm.get("limit"), Some("25"));
        assert_eq!(qm.required_str("q", 1, 20).unwrap(), "hello");
        assert_eq!(qm.int("limit", Some(10), 1, 50).unwrap(), 25);
        assert_eq!(qm.int("missing_opt", Some(10), 1, 50).unwrap(), 10);
        assert!(qm.int("missing_req", None, 1, 50).is_err());
        assert!(qm.bool("active", Some(false)).unwrap());
        assert_eq!(qm.optional_str("absent", 1, 10).unwrap(), None);

        let mut vc = ValidationCollector::new();
        vc.check_str(&json!(""), ["body", "title"], 1, 50);
        vc.check_int(&json!(0), ["body", "qty"], 1, 100);
        assert_eq!(vc.len(), 2);
        let err = vc.finish().unwrap_err();
        assert_eq!(err.status_code(), 422);
        let body = err.body_json().unwrap();
        assert_eq!(body["detail"].as_array().unwrap().len(), 2);
    }
}

#[cfg(all(test, feature = "axum"))]
mod axum_tests {
    use super::fastapi::*;
    use axum::response::IntoResponse;

    #[test]
    fn api_error_into_response_sets_status_and_retry_after() {
        let resp = ApiError::too_many_requests("slow down").retry_after(42).into_response();
        assert_eq!(resp.status(), axum::http::StatusCode::TOO_MANY_REQUESTS);
        assert_eq!(resp.headers().get(axum::http::header::RETRY_AFTER).unwrap(), "42");
    }
}
