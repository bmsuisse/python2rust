from .errors import PricingError
from .models import MAX_ITEMS, Item, make_item


def total(items: list[Item]) -> int:
    if len(items) > MAX_ITEMS:
        raise PricingError("too many items")
    acc = 0
    for it in items:
        acc += it.price
    return acc


def sample() -> int:
    return total([make_item("a", 3), make_item("b", 4)])
