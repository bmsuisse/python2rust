def basic(name: str, n: int) -> str:
    return f"{name} has {n} items"


def formats(x: float, n: int) -> str:
    return f"{x:.2f}|{n:>6}|{n:<4}|{n:^7}|{n:05d}|{n:x}|{x:8.3f}|{n:+d}"


def reprs(name: str) -> str:
    return f"{name!r} and {name!s} {{braces}}"


def flags(ok: bool, x: float) -> str:
    return f"{ok} {x} {1.5}"


def literal() -> str:
    return f"plain"


def nested(a: int, b: int) -> str:
    return f"{a} + {b} = {a + b}" f" ({str(a)})"


def conv(n: int, x: float, flag: bool) -> list[str]:
    return [str(n), str(x), str(flag), repr("it's")]
