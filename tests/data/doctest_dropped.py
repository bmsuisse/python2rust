def greet(name: str) -> str:
    """Greet.

    >>> greet("a")
    'hello a'
    >>> print(greet("b"))
    hello b
    """
    return "hello " + name


def fails() -> int:
    """
    >>> fails()
    Traceback (most recent call last):
    ValueError: no
    """
    return 1
