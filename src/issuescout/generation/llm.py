"""One call to an OpenAI-compatible chat endpoint: Groq first, local Ollama as fallback."""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog
from pydantic import SecretStr

from issuescout.settings import Settings

log = structlog.get_logger()

Message = dict[str, str]


class LlmError(Exception):
    """No provider answered in time."""


@dataclass(frozen=True)
class Provider:
    url: str  # the API root, ending in /v1
    model: str
    api_key: SecretStr | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)  # provider-specific fields


@dataclass(frozen=True)
class Completion:
    text: str
    model: str


class ChatModel:
    def __init__(
        self,
        providers: Sequence[Provider],
        max_tokens: int,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.providers = list(providers)
        self.max_tokens = max_tokens
        self._http = httpx.Client(transport=transport)

    def complete(self, messages: Sequence[Message], deadline: float) -> Completion:
        """The first provider's answer. ``deadline`` is a ``time.monotonic()`` value."""
        for provider in self.providers:
            headers = {}
            if provider.api_key is not None:
                headers["Authorization"] = f"Bearer {provider.api_key.get_secret_value()}"
            body = {
                "model": provider.model,
                "messages": list(messages),
                "temperature": 0,
                "max_tokens": self.max_tokens,
                "response_format": {"type": "json_object"},
                **provider.extra,
            }
            wait = 1.0
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    response = self._http.post(
                        f"{provider.url.rstrip('/')}/chat/completions",
                        headers=headers,
                        json=body,
                        timeout=remaining,
                    )
                    if response.status_code == 429:  # rate limited: back off (FR-OPS-08)
                        pause = _retry_after(response) or wait
                        if pause < deadline - time.monotonic():
                            log.info("llm_rate_limited", model=provider.model, seconds=pause)
                            time.sleep(pause)
                            wait *= 2
                            continue
                    response.raise_for_status()
                    text = response.json()["choices"][0]["message"]["content"]
                    return Completion(text or "", provider.model)
                except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
                    # The error type only: a message could echo the request and its key.
                    log.warning("llm_failed", model=provider.model, error=type(exc).__name__)
                    break  # try the next provider
        raise LlmError("no language model answered in time")


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None


def chat_model(settings: Settings) -> ChatModel | None:
    """The configured providers, or None when there are none (comments then have no prose)."""
    providers = []
    if settings.groq_api_key is not None and settings.groq_api_key.get_secret_value():
        providers.append(Provider(settings.llm_api_url, settings.llm_model, settings.groq_api_key))
    if settings.ollama_model:
        # Without this, reasoning models spend the whole output limit on thinking.
        providers.append(
            Provider(settings.ollama_url, settings.ollama_model, extra={"reasoning_effort": "none"})
        )
    return ChatModel(providers, settings.llm_max_output_tokens) if providers else None
