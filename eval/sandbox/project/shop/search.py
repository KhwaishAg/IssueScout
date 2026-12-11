"""Finding products."""


def search_products(products: list[dict], query: str) -> list[dict]:
    return [p for p in products if query in p["name"]]


def paginate(results: list, page: int, size: int = 20) -> list:
    """Page numbers start at 1."""
    start = page * size
    return results[start : start + size]
