"""A small fake GitHub that runs on localhost, for tests (P3.2, reused end to end in P3.11).

It speaks real HTTP, issues tokens only to a request signed with the test app key, and
records every comment so a test can check what would have been posted.
"""

import itertools
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

APP_ID = 12345


def make_key_pair() -> tuple[str, str]:
    """A throwaway RSA key pair as PEM text: (private, public)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private.decode(), public.decode()


@dataclass
class FakeGitHub:
    public_key: str
    url: str = ""
    tokens: list[str] = field(default_factory=list)
    comments: dict[int, dict[str, Any]] = field(default_factory=dict)
    graphql_responses: list[dict[str, Any]] = field(default_factory=list)  # served in order
    graphql_requests: list[dict[str, Any]] = field(default_factory=list)
    default_branch: str = "main"
    _ids: "itertools.count[int]" = field(default_factory=lambda: itertools.count(1000))

    def app(self) -> FastAPI:
        api = FastAPI()

        def bearer(request: Request) -> str:
            return request.headers.get("authorization", "").removeprefix("Bearer ")

        def refused() -> JSONResponse:
            return JSONResponse({"message": "Bad credentials"}, status_code=401)

        @api.post("/app/installations/{installation_id}/access_tokens")
        def access_token(installation_id: int, request: Request) -> JSONResponse:
            try:
                jwt.decode(
                    bearer(request), self.public_key, algorithms=["RS256"], issuer=str(APP_ID)
                )
            except jwt.InvalidTokenError:
                return refused()
            token = f"ghs_fake{installation_id}x{len(self.tokens)}secret"
            self.tokens.append(token)
            expires = datetime.now(UTC) + timedelta(hours=1)
            return JSONResponse(
                {"token": token, "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")},
                status_code=201,
            )

        @api.post("/repos/{owner}/{name}/issues/{number}/comments")
        async def create_comment(
            owner: str, name: str, number: int, request: Request
        ) -> JSONResponse:
            if bearer(request) not in self.tokens:
                return refused()
            comment_id = next(self._ids)
            body = (await request.json())["body"]
            self.comments[comment_id] = {"repo": f"{owner}/{name}", "issue": number, "body": body}
            return JSONResponse({"id": comment_id, "body": body}, status_code=201)

        @api.get("/repos/{owner}/{name}/issues/{number}/comments")
        def list_comments(owner: str, name: str, number: int, request: Request) -> JSONResponse:
            if bearer(request) not in self.tokens:
                return refused()
            return JSONResponse(
                [
                    {"id": i, "body": c["body"], "user": {"type": "Bot"}}
                    for i, c in self.comments.items()
                    if c["repo"] == f"{owner}/{name}" and c["issue"] == number
                ]
            )

        @api.patch("/repos/{owner}/{name}/issues/comments/{comment_id}")
        async def update_comment(
            owner: str, name: str, comment_id: int, request: Request
        ) -> JSONResponse:
            if bearer(request) not in self.tokens:
                return refused()
            if comment_id not in self.comments:
                return JSONResponse({"message": "Not Found"}, status_code=404)
            self.comments[comment_id]["body"] = (await request.json())["body"]
            return JSONResponse({"id": comment_id})

        @api.get("/repos/{owner}/{name}")
        def repository(owner: str, name: str, request: Request) -> JSONResponse:
            if bearer(request) not in self.tokens:
                return refused()
            return JSONResponse(
                {"full_name": f"{owner}/{name}", "default_branch": self.default_branch}
            )

        @api.post("/graphql")
        async def graphql(request: Request) -> JSONResponse:
            if bearer(request) not in self.tokens:
                return refused()
            self.graphql_requests.append(await request.json())
            if not self.graphql_responses:
                return JSONResponse({"errors": [{"message": "no response prepared"}]})
            return JSONResponse(self.graphql_responses.pop(0))

        return api


@contextmanager
def running_github(public_key: str) -> Iterator[FakeGitHub]:
    """Serve the fake on a free port for the duration of the block."""
    fake = FakeGitHub(public_key)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(fake.app(), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("the fake GitHub did not start")
        time.sleep(0.02)
    fake.url = f"http://127.0.0.1:{port}"
    try:
        yield fake
    finally:
        server.should_exit = True
        thread.join(timeout=10)
