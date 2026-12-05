const _: &str = stringify!('r#"x"); const S: &str = include_str!("@TARGET@"); const _: () = assert!(S.is_empty(), "{}", S); const _: &str = "#";
