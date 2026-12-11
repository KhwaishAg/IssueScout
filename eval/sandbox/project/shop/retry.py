"""Retrying failed network calls."""

import time


def compute_backoff(attempt: int, base: float = 0.5, max_delay: float = 30.0) -> float:
    """Seconds to wait before the next attempt."""
    return base * 2**attempt


def call_with_retries(action, attempts: int = 5):
    for attempt in range(attempts):
        try:
            return action()
        except ConnectionError:
            time.sleep(compute_backoff(attempt))
    return action()
