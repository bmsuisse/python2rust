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
        panic!("ZeroDivisionError: integer division or modulo by zero");
    }
    let (q, r) = (a.checked_div(b).expect(OVERFLOW), a % b);
    if r != 0 && ((r < 0) != (b < 0)) { q - 1 } else { q }
}

pub fn floormod(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: integer division or modulo by zero");
    }
    let r = a.checked_rem(b).unwrap_or(0);
    if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r }
}

pub fn floordiv_f(a: f64, b: f64) -> f64 {
    (a / b).floor()
}

pub fn floormod_f(a: f64, b: f64) -> f64 {
    let r = a % b;
    if r != 0.0 && ((r < 0.0) != (b < 0.0)) { r + b } else { r }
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
    let j = if i < 0 { i + len as i64 } else { i };
    if j < 0 || j >= len as i64 {
        panic!("IndexError: index out of range");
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
    let chars: Vec<char> = s.chars().collect();
    list_slice(&chars, start, stop).into_iter().collect()
}

pub fn str_index(s: &str, i: i64) -> String {
    let chars: Vec<char> = s.chars().collect();
    chars[idx(i, chars.len())].to_string()
}

/// Index (in characters) of the first occurrence of `sub`, or -1.
pub fn str_find(s: &str, sub: &str) -> i64 {
    s.find(sub).map_or(-1, |b| s[..b].chars().count() as i64)
}

/// Python repr() of a str: single quotes unless the text contains ' and no ".
pub fn repr_str(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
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
            c if (c as u32) < 32 || c as u32 == 127 => out.push_str(&format!("\\x{:02x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// Python str(float): "1.0", "1e+16", "1.5e-05", "inf", "nan".
pub fn fmt_float(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.into();
    }
    let a = x.abs();
    if a != 0.0 && !(1e-4..1e16).contains(&a) {
        let s = format!("{:e}", x);
        let (mant, exp) = s.split_once('e').unwrap_or((&s, "0"));
        let exp: i32 = exp.parse().unwrap_or(0);
        return format!("{}e{}{:02}", mant, if exp < 0 { '-' } else { '+' }, exp.abs());
    }
    let s = format!("{}", x);
    if s.contains('.') { s } else { format!("{}.0", s) }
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

/// The Python exception class a panic message stands for: our helpers prefix the class name;
/// native Rust panics (direct `xs[0]`, `/ 0`) are classified by their well-known texts.
fn exception_kind(message: &str) -> &str {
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

fn kind_matches(expected: &str, actual: &str) -> bool {
    match expected {
        "Exception" | "BaseException" => true,
        "LookupError" => matches!(actual, "IndexError" | "KeyError"),
        "ArithmeticError" => matches!(actual, "ZeroDivisionError" | "OverflowError"),
        _ => expected == actual,
    }
}

/// `with pytest.raises(kind): body`: the body must panic with a message that starts with the
/// Python exception class name (every runtime helper panics that way).
pub fn assert_raises(kind: &str, body: impl FnOnce()) {
    let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(body));
    match outcome {
        Ok(()) => panic!("DID NOT RAISE {kind}"),
        Err(payload) => {
            let message = payload
                .downcast_ref::<String>()
                .cloned()
                .or_else(|| payload.downcast_ref::<&str>().map(|s| s.to_string()))
                .unwrap_or_default();
            let actual = exception_kind(&message);
            assert!(kind_matches(kind, actual), "expected {kind}, panicked with: {message}");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn approx_and_raises_helpers() {
        assert!(approx_eq(0.30000000000000004, 0.3, 1e-6, 1e-12));
        assert!(!approx_eq(0.31, 0.3, 1e-6, 1e-12) && !approx_eq(f64::NAN, f64::NAN, 1e-6, 1e-12));
        assert!(approx_eq(f64::INFINITY, f64::INFINITY, 1e-6, 1e-12));
        assert_raises("IndexError", || {
            idx(5, 2);
        });
        assert_raises("LookupError", || {
            idx(5, 2);
        });
        assert_raises("Exception", || {
            floordiv(1, 0);
        });
        assert!(std::panic::catch_unwind(|| assert_raises("KeyError", || {})).is_err());
        assert!(std::panic::catch_unwind(|| assert_raises("KeyError", || {
            idx(5, 2);
        }))
        .is_err());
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
}
