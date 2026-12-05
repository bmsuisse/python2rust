from pydantic import BaseModel


class Order(BaseModel):
    a: str


class OrderWire(BaseModel):
    b: str


def show(o: Order, w: OrderWire) -> str:
    return o.a + w.b


def main() -> None:
    print(show(Order(a="x"), OrderWire(b="y")))


main()
