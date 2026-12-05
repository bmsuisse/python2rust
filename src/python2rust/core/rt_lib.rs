//! Runtime helpers for python2rust output: Python semantics (floor division, negative indices,
//! Unicode slicing, repr quoting, float formatting) that std Rust spells differently.
#![allow(dead_code)]

use std::cmp::Ordering;

pub fn floordiv(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: integer division or modulo by zero");
    }
    let (q, r) = (a / b, a % b);
    if r != 0 && ((r < 0) != (b < 0)) { q - 1 } else { q }
}

pub fn floormod(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: integer division or modulo by zero");
    }
    let r = a % b;
    if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r }
}

pub fn floordiv_f(a: f64, b: f64) -> f64 {
    (a / b).floor()
}

pub fn floormod_f(a: f64, b: f64) -> f64 {
    let r = a % b;
    if r != 0.0 && ((r < 0.0) != (b < 0.0)) { r + b } else { r }
}

/// Python round(): banker's rounding to an int.
pub fn round(x: f64) -> i64 {
    x.round_ties_even() as i64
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
    fn round_is_bankers() {
        assert_eq!((round(0.5), round(1.5), round(2.5), round(-0.5)), (0, 2, 2, 0));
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
