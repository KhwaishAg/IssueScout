"""Prove to GitHub that we are the app (FR-APP-07).

The app signs a short-lived JSON Web Token with its private key. That token can only do one
useful thing: ask for an installation token, which is what the other calls use.
"""

import time

import jwt

from issuescout.settings import Settings

# GitHub accepts at most 10 minutes. Backdating the start covers a clock that runs fast.
LIFETIME_SECONDS = 9 * 60
BACKDATE_SECONDS = 60


class GitHubConfigError(Exception):
    """The app's credentials are missing or unusable."""


def private_key_pem(raw: str) -> str:
    """A key pasted into ``.env`` may hold real newlines, the two characters ``\\n``, or both.

    Both together leave blank lines, which make the key unreadable, so they are dropped.
    """
    lines = (line.strip() for line in raw.replace("\\n", "\n").splitlines())
    return "".join(f"{line}\n" for line in lines if line)


def app_jwt(settings: Settings, now: float | None = None) -> str:
    if settings.github_app_id is None or settings.github_app_private_key is None:
        raise GitHubConfigError("set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY")
    issued = int(now if now is not None else time.time())
    claims = {
        "iss": str(settings.github_app_id),
        "iat": issued - BACKDATE_SECONDS,
        "exp": issued + LIFETIME_SECONDS,
    }
    key = private_key_pem(settings.github_app_private_key.get_secret_value())
    try:
        return jwt.encode(claims, key, algorithm="RS256")
    except (ValueError, jwt.exceptions.InvalidKeyError):
        # The original error can quote the key, so it is not chained.
        raise GitHubConfigError("GITHUB_APP_PRIVATE_KEY is not a usable RSA key") from None
