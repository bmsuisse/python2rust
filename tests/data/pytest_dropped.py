import pytest


def add(a: int, b: int) -> int:
    return a + b


class Boom(Exception):
    pass


def test_tmp(tmp_path):
    assert add(1, 1) == 2


def test_monkey(monkeypatch):
    assert add(1, 1) == 2


async def test_async():
    assert add(1, 1) == 2


@pytest.mark.skip(reason="later")
def test_skipped():
    assert add(1, 1) == 2


def test_user_exception():
    with pytest.raises(Boom):
        add(1, 1)


def test_match_is_weaker():
    with pytest.raises(ZeroDivisionError, match="division"):
        add(1, 1) // 0


def test_approx_list():
    assert [add(1, 1)] == pytest.approx([2])


@pytest.fixture
def conn():
    return open("x")


def test_needs_conn(conn):
    assert add(1, 1) == 2


def test_unknown_param(whatever):
    assert add(1, 1) == 2


def test_partial():
    assert add(1, 1) == 2
    print(unknown_thing)
    assert add(2, 2) == 4
