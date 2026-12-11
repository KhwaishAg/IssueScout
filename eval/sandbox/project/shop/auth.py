"""Logging in and sessions."""

import hashlib
import time

SESSION_LIFETIME = 3600


def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def check_password(password: str, stored_hash: str) -> bool:
    return hash_password(password) == stored_hash


def session_is_valid(created_at: float) -> bool:
    return time.time() - created_at < SESSION_LIFETIME * 1000
