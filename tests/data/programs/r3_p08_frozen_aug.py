from dataclasses import dataclass


@dataclass(frozen=True)
class Pt:
    a: int


def bump(p: Pt) -> int:
    try:
        p.a += 1
    except Exception:
        return -1
    return p.a


def bump2(ps: list[Pt]) -> int:
    try:
        ps[0].a = 9
    except Exception:
        return -1
    return ps[0].a


def main() -> None:
    print(bump(Pt(1)))
    print(bump2([Pt(1)]))


main()
