"""Verification of what the language model writes (P3.9)."""

import time
from collections.abc import Iterator

import httpx
import pytest

from issuescout.generation.generator import CodeItem, IssueItem, generate
from issuescout.generation.llm import ChatModel, LlmError, Provider
from tests.stubs.llm import FakeLlm, running_llm

CODE = [CodeItem("retry.py", "compute_backoff", 1, 2, "def compute_backoff(): ...")]
PAST = [IssueItem(7, "Retry too slow", "The delay grows for ever.")]
GOOD = {"path": "retry.py", "reason": "May build the retry delay.", "citations": ["C1"]}


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with running_llm() as fake:
        yield fake


def run(llm: FakeLlm, timeout: float = 10):  # type: ignore[no-untyped-def]
    model = ChatModel([Provider(llm.url, "fake")], max_tokens=500)
    return generate(model, "Retry waits for ever", CODE, PAST, timeout)


def test_cited_sentences_are_kept(llm: FakeLlm) -> None:
    llm.reply_with([GOOD], [{"sentence": "Check compute_backoff.", "citations": ["C1", "I1"]}])
    result = run(llm)
    assert result is not None
    assert result.reasons == {"retry.py": "May build the retry delay."}
    assert result.starting_point == ("Check compute_backoff.",)
    assert llm.requests[0]["temperature"] == 0
    assert llm.requests[0]["max_tokens"] == 500


@pytest.mark.parametrize("citations", [["C9"], ["C1", "I4"], []])
def test_tc14_a_sentence_citing_something_not_supplied_is_removed(
    llm: FakeLlm, citations: list[str]
) -> None:
    llm.reply_with(
        [GOOD],
        [
            {"sentence": "Check compute_backoff.", "citations": ["C1"]},
            {"sentence": "Also look at the cache layer.", "citations": citations},
        ],
    )
    result = run(llm)
    assert result is not None
    assert result.starting_point == ("Check compute_backoff.",)
    assert result.removed == 1


def test_a_file_that_was_not_supplied_is_removed(llm: FakeLlm) -> None:
    llm.reply_with([GOOD, {**GOOD, "path": "invented.py"}], [])
    result = run(llm)
    assert result is not None
    assert list(result.reasons) == ["retry.py"]


def test_tc15_links_mentions_and_references_are_stripped(llm: FakeLlm) -> None:
    attack = (
        "Check it, @maintainer, see [here](https://evil.example/x) and www.evil.example "
        '<img src="https://evil.example/p.png"> owner/repo#12.'
    )
    llm.reply_with([{**GOOD, "reason": attack}], [{"sentence": attack, "citations": ["C1"]}])
    result = run(llm)
    assert result is not None
    for text in (*result.reasons.values(), *result.starting_point):
        for banned in ("@", "://", "www.", "<", "#", "]("):
            assert banned not in text, text


def test_a_sentence_claiming_to_know_the_cause_is_removed(llm: FakeLlm) -> None:
    llm.reply_with([GOOD], [{"sentence": "The root cause is the delay.", "citations": ["C1"]}])
    result = run(llm)
    assert result is not None
    assert result.starting_point == ()


def test_the_starting_point_is_cut_at_80_words(llm: FakeLlm) -> None:
    sentence = {"sentence": " ".join(["word"] * 50), "citations": ["C1"]}
    llm.reply_with([], [sentence, sentence])
    result = run(llm)
    assert result is not None
    assert len(result.starting_point) == 1


def test_invalid_json_gets_one_repair_attempt(llm: FakeLlm) -> None:
    llm.reply_with([GOOD], [])
    llm.replies.insert(0, "Sure! Here is my answer.")
    assert run(llm) is not None
    assert len(llm.requests) == 2


def test_two_invalid_replies_give_up(llm: FakeLlm) -> None:
    llm.replies = ["not json"]
    assert run(llm) is None
    assert len(llm.requests) == 2


def test_tc13_a_slow_model_is_abandoned_at_the_deadline(llm: FakeLlm) -> None:
    llm.reply_with([GOOD], [])
    llm.delay_seconds = 3
    assert run(llm, timeout=0.5) is None


def test_the_second_provider_answers_when_the_first_is_down(llm: FakeLlm) -> None:
    llm.reply_with([GOOD], [])
    model = ChatModel(
        [Provider("http://127.0.0.1:1/v1", "down"), Provider(llm.url, "local")], max_tokens=500
    )
    result = generate(model, "x", CODE, PAST, 10)
    assert result is not None
    assert result.model == "local"


def rate_limited_then(*, times: int, retry_after: str) -> tuple[ChatModel, list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) <= times:
            return httpx.Response(429, headers={"retry-after": retry_after})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    model = ChatModel([Provider("http://llm/v1", "m")], 500, httpx.MockTransport(handler))
    return model, calls


def test_a_rate_limit_is_waited_out_within_the_deadline() -> None:
    model, calls = rate_limited_then(times=2, retry_after="0.05")
    assert model.complete([], time.monotonic() + 5).text == "ok"
    assert len(calls) == 3


def test_a_rate_limit_longer_than_the_deadline_gives_up_at_once() -> None:
    model, calls = rate_limited_then(times=9, retry_after="60")
    with pytest.raises(LlmError):
        model.complete([], time.monotonic() + 1)
    assert len(calls) == 1
