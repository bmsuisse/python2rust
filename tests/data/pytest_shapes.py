import pytest


def add(a: int, b: int) -> int:
    return a + b


def half(x: float) -> float:
    return x / 2


def first(xs: list[int]) -> int:
    return xs[0]


def maybe(d: dict[str, int], k: str) -> int | None:
    return d.get(k)


def label(n: int) -> str:
    return f"item-{n}"


def double(x: int) -> int:
    """Double it.

    >>> double(2)
    4
    >>> double(-1)
    -2
    >>> y = double(3)
    >>> y
    6
    """
    return x * 2


@pytest.fixture
def numbers():
    return [1, 2, 3]


def test_add():
    assert add(1, 2) == 3
    assert add(-1, 1) != 5
    assert add(2, 2)


def test_half():
    assert half(5.0) == pytest.approx(2.5)
    assert half(1.0) == pytest.approx(0.5, abs=1e-9)
    assert half(3.0) != pytest.approx(2.0)


def test_none_and_in():
    assert maybe({"a": 1}, "z") is None
    assert maybe({"a": 1}, "a") == 1
    assert "item" in label(1)
    assert label(2) == "item-2"
    assert not maybe({}, "k")


def test_raises():
    with pytest.raises(IndexError):
        first([])
    with pytest.raises(ZeroDivisionError):
        add(1, 1) // 0


@pytest.mark.parametrize("a,b,expected", [(1, 2, 3), (0, 0, 0), (-1, 1, 0)])
def test_add_table(a, b, expected):
    assert add(a, b) == expected


@pytest.mark.parametrize("n", [1, 2])
@pytest.mark.parametrize("m", [10, 20])
def test_product(n, m):
    assert add(n, m) > 0


def test_fixture(numbers):
    assert first(numbers) == 1
    assert len(numbers) == 3


class TestMath:
    def test_add(self):
        assert add(1, 1) == 2
