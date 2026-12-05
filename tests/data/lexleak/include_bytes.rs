// a lifetime then a quote, then a char literal that holds a quote
fn f<'a>(_: &'a str) -> &'static [u8] { let _q = '"'; include_bytes!("@TARGET@") } const _: &str = "'";
