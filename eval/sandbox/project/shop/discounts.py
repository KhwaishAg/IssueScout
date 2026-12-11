"""Coupon codes."""

COUPONS = {"WELCOME10": 0.10, "SUMMER25": 0.25}


def apply_coupon(total: float, code: str) -> float:
    """The total after a coupon. Unknown codes change nothing."""
    rate = COUPONS.get(code, 0.0)
    return total - total * rate
