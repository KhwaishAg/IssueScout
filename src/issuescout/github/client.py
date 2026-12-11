"""The calls we make to GitHub (SRS 8.2).

Installation tokens live in a dictionary in this process and nowhere else (FR-APP-08): they
are never written to disk, to the database or to a log line. Every request goes through one
method, so rate limits and dry-run mode are handled in one place.
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
import structlog

from issuescout.github.auth import app_jwt
from issuescout.settings import Settings

log = structlog.get_logger()

API_VERSION = "2022-11-28"
TOKEN_MARGIN_SECONDS = 5 * 60  # replace a token this long before it expires
MAX_ATTEMPTS = 3


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub answered {status}: {message}")
        self.status = status


@dataclass(frozen=True, repr=False)  # no repr: it would print the token
class _Token:
    value: str
    expires_at: float


class GitHubClient:
    def __init__(
        self,
        settings: Settings,
        *,
        sign: Callable[[], str] | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._sign = sign or (lambda: app_jwt(settings))
        self._clock = clock
        self._sleep = sleep
        self._tokens: dict[int, _Token] = {}
        self._resume_at: dict[int, float] = {}  # per installation: quota is counted per one
        self._http = httpx.Client(
            base_url=settings.github_api_url,
            transport=transport,
            timeout=settings.github_timeout_seconds,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "IssueScout",
            },
        )

    def close(self) -> None:
        self._http.close()

    # --- Authentication ---

    def installation_token(self, installation_id: int) -> str:
        cached = self._tokens.get(installation_id)
        if cached and cached.expires_at - TOKEN_MARGIN_SECONDS > self._clock():
            return cached.value
        response = self._http.post(
            f"/app/installations/{installation_id}/access_tokens",
            headers={"Authorization": f"Bearer {self._sign()}"},
        )
        _raise_for_status(response)
        data = response.json()
        expires = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
        self._tokens[installation_id] = _Token(data["token"], expires)
        return str(data["token"])

    def forget_installation(self, installation_id: int) -> None:
        self._tokens.pop(installation_id, None)
        self._resume_at.pop(installation_id, None)

    def app_request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """A call made as the app itself, such as listing its installations."""
        response = self._http.request(
            method, path, headers={"Authorization": f"Bearer {self._sign()}"}, **kwargs
        )
        _raise_for_status(response)
        return response

    # --- Requests ---

    def request(
        self, installation_id: int, method: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        """A call made for one installation, waiting out rate limits."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._wait_for_quota(installation_id)
            token = self.installation_token(installation_id)
            response = self._http.request(
                method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
            )
            self._note_quota(installation_id, response)
            delay = self._retry_delay(response)
            if delay is None or attempt == MAX_ATTEMPTS:
                break
            log.warning("github_rate_limited", wait_seconds=round(delay), path=path)
            self._sleep(delay)
        _raise_for_status(response)
        return response

    def _wait_for_quota(self, installation_id: int) -> None:
        wait = self._resume_at.pop(installation_id, 0.0) - self._clock()
        if wait > 0:
            log.warning("github_quota_low", wait_seconds=round(wait))
            self._sleep(wait)

    def _note_quota(self, installation_id: int, response: httpx.Response) -> None:
        remaining = response.headers.get("x-ratelimit-remaining")
        reset = response.headers.get("x-ratelimit-reset")
        if remaining is None or reset is None:
            return
        if int(remaining) < self.settings.github_rate_limit_floor:
            self._resume_at[installation_id] = float(reset)

    def _retry_delay(self, response: httpx.Response) -> float | None:
        """Seconds to wait if GitHub refused because of a rate limit, otherwise None."""
        if response.status_code not in (403, 429):
            return None
        if retry_after := response.headers.get("retry-after"):
            return float(retry_after)
        if response.headers.get("x-ratelimit-remaining") == "0":
            reset = float(response.headers.get("x-ratelimit-reset", self._clock() + 60))
            return max(reset - self._clock(), 1.0)
        return 60.0 if response.status_code == 429 else None  # a plain 403 is a refusal

    def paginate(self, installation_id: int, path: str, **params: Any) -> Iterator[Any]:
        """Every item of a list endpoint, following the ``next`` links."""
        url: str | None = path
        query: dict[str, Any] | None = {"per_page": 100, **params}
        while url:
            response = self.request(installation_id, "GET", url, params=query)
            yield from response.json()
            url = response.links.get("next", {}).get("url")
            query = None  # the next link already carries the parameters

    def graphql(
        self, installation_id: int, query: str, variables: dict[str, Any]
    ) -> dict[str, Any]:
        response = self.request(
            installation_id, "POST", "/graphql", json={"query": query, "variables": variables}
        )
        body = response.json()
        if body.get("errors"):
            raise GitHubError(response.status_code, str(body["errors"][0].get("message")))
        data: dict[str, Any] = body["data"]
        return data

    # --- Comments: the only things the app ever writes ---

    def post_comment(self, installation_id: int, repo: str, issue: int, body: str) -> int | None:
        """Comment on an issue and return the comment's ID. None in dry-run mode."""
        if self.settings.dry_run:
            log.info("dry_run_comment", repo=repo, issue=issue, length=len(body))
            return None
        response = self.request(
            installation_id, "POST", f"/repos/{repo}/issues/{issue}/comments", json={"body": body}
        )
        return int(response.json()["id"])

    def find_comment(self, installation_id: int, repo: str, issue: int, marker: str) -> int | None:
        """The ID of a bot comment on the issue that contains ``marker``, if there is one."""
        for comment in self.paginate(installation_id, f"/repos/{repo}/issues/{issue}/comments"):
            if comment["user"]["type"] == "Bot" and marker in (comment["body"] or ""):
                return int(comment["id"])
        return None

    def edit_comment(self, installation_id: int, repo: str, comment_id: int, body: str) -> None:
        if self.settings.dry_run:
            log.info("dry_run_edit", repo=repo, comment_id=comment_id, length=len(body))
            return
        self.request(
            installation_id,
            "PATCH",
            f"/repos/{repo}/issues/comments/{comment_id}",
            json={"body": body},
        )


def _raise_for_status(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    try:
        message = str(response.json().get("message", ""))
    except ValueError:
        message = response.reason_phrase
    raise GitHubError(response.status_code, message)
