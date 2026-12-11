"""The shopping cart."""


class Cart:
    def __init__(self):
        self.items = {}

    def add_item(self, sku: str, price: float, quantity: int = 1):
        self.items[sku] = (price, quantity)

    def remove_item(self, sku: str):
        del self.items[sku]

    def total(self) -> float:
        return sum(price * quantity for price, quantity in self.items.values())
