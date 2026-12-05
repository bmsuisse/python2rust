"""Locals of an async def, string escapes, big literals, Rust keywords as names.

py2many 0.9 gets all four wrong. Locals of `async def` are emitted as `pub const`
(its scope walk ignores AsyncFunctionDef). A backslash in a string literal is
emitted unescaped, so the source text a, backslash, b becomes an invalid Rust
escape. 3000000000 is typed i32. A parameter named `let` is emitted unchanged.
Original input written for python2rust.
"""

import asyncio


async def add_one(a: int) -> int:
    x = a + 1
    return x


def backslash() -> str:
    return "a\\b\tq"


BIG = 3000000000


def let_param(let: int, mod: int) -> int:
    return let + mod


def main() -> None:
    assert asyncio.run(add_one(1)) == 2
    assert len(backslash()) == 5
    assert BIG + 1 == 3000000001
    assert let_param(1, 2) == 3
    print("ok")


if __name__ == "__main__":
    main()
