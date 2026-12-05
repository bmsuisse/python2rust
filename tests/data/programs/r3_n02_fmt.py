def fmt(x: float, n: int, s: str) -> None:
    print(f"[{x:>8.2f}] [{x:<8.1f}] [{x:^9.3f}] [{n:05d}] [{n:+d}] [{n:x}] [{n:,}]")
    print(f"[{s!r}] [{s:>6}] [{s:*^7}] [{n!r}] [{x!r}] [{x}]")
    print("%s %d %.3f %5s|%-5s|" % (s, n, x, s, s))
    print("%r" % s)
    print(f"{n / 2} {n // 2} {n % 3} {-n % 3} {-n // 4} {2 ** 10} {2.0 ** -1}")
    print(f"{x:.0f} {0.5:.0f} {1.5:.0f} {2.5:.0f}")
    print(f"{x:e} {x:g} {x:%}")


def main() -> None:
    fmt(3.14159, 42, "hi")
    fmt(-0.0, -7, "a'b")


main()
