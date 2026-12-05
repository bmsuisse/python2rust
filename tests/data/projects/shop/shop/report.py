import shop.models as models
import shop.util.text
from shop import total
from shop.errors import PricingError
from shop.util import slug


def title(name: str) -> str:
    return slug(name) + "-" + shop.util.text.slug("X Y")


def label(n: int) -> str:
    item = models.make_item("w", n)
    return f"{item.name}:{models.CURRENCY}:{item.price}"


def safe_total(items: list[models.Item]) -> int:
    try:
        return total(items)
    except PricingError:
        return -1
