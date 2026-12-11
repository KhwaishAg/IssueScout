"""Webhook payloads shaped like GitHub's, and a helper to sign them."""

import hashlib
import hmac
import json
from typing import Any

SECRET = "test-webhook-secret"
REPOSITORY = {"id": 101, "full_name": "owner/name", "default_branch": "main"}
INSTALLATION = {"id": 7, "account": {"login": "owner", "type": "User"}}
PERSON = {"login": "someone", "type": "User"}
BOT = {"login": "issuescout[bot]", "type": "Bot"}


def issue_event(action: str = "opened", sender: dict[str, str] = PERSON) -> dict[str, Any]:
    return {
        "action": action,
        "installation": {"id": 7},
        "repository": REPOSITORY,
        "sender": sender,
        "issue": {
            "number": 3,
            "title": "Retry ignores max_delay",
            "body": "The backoff grows past the configured max_delay value.",
            "labels": [{"name": "bug"}],
            "user": sender,
        },
    }


def comment_event(text: str, sender: dict[str, str] = PERSON) -> dict[str, Any]:
    return {
        **issue_event(sender=sender),
        "action": "created",
        "comment": {"body": text, "user": sender},
    }


def push_event(ref: str = "refs/heads/main") -> dict[str, Any]:
    return {
        "ref": ref,
        "after": "abc123",
        "installation": {"id": 7},
        "repository": REPOSITORY,
        "sender": PERSON,
    }


def installation_event(action: str = "created") -> dict[str, Any]:
    return {
        "action": action,
        "installation": INSTALLATION,
        "repositories": [{"id": 101, "full_name": "owner/name"}],
        "sender": PERSON,
    }


def signed(
    event: str, payload: dict[str, Any], delivery: str = "delivery-1", secret: str = SECRET
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, {
        "x-github-event": event,
        "x-github-delivery": delivery,
        "x-hub-signature-256": f"sha256={digest}",
        "content-type": "application/json",
    }
