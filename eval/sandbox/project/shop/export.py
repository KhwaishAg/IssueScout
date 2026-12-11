"""Exporting orders to a spreadsheet file."""


def orders_to_csv(orders: list[dict]) -> str:
    lines = ["id,customer,total"]
    for order in orders:
        lines.append(f"{order['id']},{order['customer']},{order['total']}")
    return "\n".join(lines)


def write_csv(path: str, orders: list[dict]) -> None:
    with open(path, "w") as handle:
        handle.write(orders_to_csv(orders))
