"""How many of each product are left."""


class Stock:
    def __init__(self):
        self.levels = {}

    def reserve(self, sku: str, quantity: int) -> None:
        self.levels[sku] = self.levels.get(sku, 0) - quantity

    def restock(self, sku: str, quantity: int) -> None:
        self.levels[sku] = self.levels.get(sku, 0) + quantity
