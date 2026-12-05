import pytest

from shop.models import Item, make_item
from shop.pricing import sample, total


def test_total():
    assert total([make_item("a", 1), make_item("b", 2)]) == 3
    assert sample() == 7


def test_item():
    assert make_item("x", 5).price == 5
    assert Item(name="y", price=1).kind == "goods"
