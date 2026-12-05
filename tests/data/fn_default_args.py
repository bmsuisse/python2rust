def greet(name: str, greeting: str = "hello", times: int = 1) -> str:
    return (greeting + " " + name) * times


def caller() -> str:
    return greet("a") + greet("b", times=2) + greet("c", "yo", 3)


def scale(x: float, factor: float = 2) -> float:
    return x * factor


def use_scale() -> float:
    return scale(3.0) + scale(2.0, factor=4.0)
