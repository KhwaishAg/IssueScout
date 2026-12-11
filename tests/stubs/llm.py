"""A fake OpenAI-compatible chat server."""

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from fastapi import FastAPI, Request


@dataclass
class FakeLlm:
    replies: list[str] = field(default_factory=list)  # used in order; the last one repeats
    delay_seconds: float = 0.0
    requests: list[dict[str, Any]] = field(default_factory=list)
    url: str = ""

    def reply_with(self, locations: list[Any], starting_point: list[Any]) -> None:
        self.replies = [json.dumps({"locations": locations, "starting_point": starting_point})]

    def app(self) -> FastAPI:
        api = FastAPI()

        @api.post("/v1/chat/completions")
        async def complete(request: Request) -> dict[str, Any]:
            self.requests.append(await request.json())
            if self.delay_seconds:
                time.sleep(self.delay_seconds)
            text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            return {"choices": [{"message": {"content": text}}]}

        return api


@contextmanager
def running_llm() -> Iterator[FakeLlm]:
    fake = FakeLlm()
    server = uvicorn.Server(uvicorn.Config(fake.app(), host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    fake.url = f"http://127.0.0.1:{port}/v1"
    try:
        yield fake
    finally:
        server.should_exit = True
        thread.join(timeout=10)
