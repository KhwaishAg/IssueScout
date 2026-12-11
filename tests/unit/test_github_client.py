"""The GitHub client: authentication, rate limits, dry run, and no leaked tokens (P3.2)."""

import logging
from collections.abc import Iterator

import httpx
import jwt
import pytest
from pydantic import SecretStr

from issuescout.github.auth import GitHubConfigError, app_jwt, private_key_pem
from issuescout.github.client import GitHubClient, GitHubError
from issuescout.logging import configure_logging
from issuescout.settings import Settings
from tests.stubs.github import APP_ID, FakeGitHub, make_key_pair, running_github

PRIVATE_KEY, PUBLIC_KEY = make_key_pair()


def settings_for(url: str, **changes: object) -> Settings:
    values: dict[str, object] = {
        "github_app_id": APP_ID,
        "github_app_private_key": SecretStr(PRIVATE_KEY),
        "github_api_url": url,
        "dry_run": False,
        **changes,
    }
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def server() -> Iterator[FakeGitHub]:
    with running_github(PUBLIC_KEY) as fake:
        yield fake


def test_the_app_token_is_signed_with_the_private_key_and_short_lived() -> None:
    token = app_jwt(settings_for("http://unused"))
    claims = jwt.decode(token, PUBLIC_KEY, algorithms=["RS256"])
    assert claims["iss"] == str(APP_ID)
    assert claims["exp"] - claims["iat"] <= 600


def test_a_key_written_with_literal_newlines_still_works() -> None:
    one_line = PRIVATE_KEY.strip().replace("\n", "\\n")
    assert private_key_pem(one_line) == PRIVATE_KEY


def test_a_key_with_both_kinds_of_newline_still_works() -> None:
    header, *body, footer = PRIVATE_KEY.strip().split("\n")
    mixed = header + "\\n\n" + "\n".join(body) + "\\n\n" + footer + "\\n"
    assert private_key_pem(mixed) == PRIVATE_KEY


def test_a_bad_key_is_reported_without_quoting_it() -> None:
    settings = settings_for("http://unused", github_app_private_key=SecretStr("not-a-real-key"))
    with pytest.raises(GitHubConfigError) as caught:
        app_jwt(settings)
    assert "not-a-real-key" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_it_posts_and_edits_a_comment_with_one_token(server: FakeGitHub) -> None:
    client = GitHubClient(settings_for(server.url))
    before = len(server.tokens)
    comment_id = client.post_comment(7, "owner/repo", 3, "first version")
    assert comment_id is not None
    client.edit_comment(7, "owner/repo", comment_id, "second version")
    assert server.comments[comment_id] == {
        "repo": "owner/repo",
        "issue": 3,
        "body": "second version",
    }
    assert len(server.tokens) == before + 1  # the token was reused


def test_an_expiring_token_is_replaced(server: FakeGitHub) -> None:
    now = [0.0]
    client = GitHubClient(settings_for(server.url), clock=lambda: now[0])
    first = client.installation_token(7)
    assert client.installation_token(7) == first
    now[0] = 4e9  # far past any expiry
    assert client.installation_token(7) != first


def test_a_wrong_key_is_refused(server: FakeGitHub) -> None:
    other_key, _ = make_key_pair()
    client = GitHubClient(settings_for(server.url, github_app_private_key=SecretStr(other_key)))
    with pytest.raises(GitHubError) as caught:
        client.installation_token(7)
    assert caught.value.status == 401


def test_dry_run_posts_nothing(server: FakeGitHub) -> None:
    client = GitHubClient(settings_for(server.url, dry_run=True))
    before = (len(server.comments), len(server.tokens))
    assert client.post_comment(7, "owner/repo", 3, "hello") is None
    client.edit_comment(7, "owner/repo", 1, "hello")
    assert (len(server.comments), len(server.tokens)) == before


def test_no_token_or_key_reaches_the_logs(
    server: FakeGitHub, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    configure_logging("DEBUG")
    caplog.set_level(logging.DEBUG)
    settings = settings_for(server.url)
    client = GitHubClient(settings)
    comment_id = client.post_comment(8, "owner/repo", 1, "body")
    assert comment_id is not None
    with pytest.raises(GitHubError) as caught:
        client.edit_comment(8, "owner/repo", 999_999, "body")
    token = client.installation_token(8)

    output = capsys.readouterr()
    everything = output.out + output.err + caplog.text + str(caught.value) + repr(client._tokens)
    everything += repr(settings)
    assert token not in everything
    assert PRIVATE_KEY.splitlines()[1] not in everything


def scripted(responses: list[httpx.Response]) -> httpx.MockTransport:
    """A transport that hands out a token, then the given responses in order."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-01T00:00:00Z"})
        return responses.pop(0)

    return httpx.MockTransport(handle)


def limited_client(responses: list[httpx.Response]) -> tuple[GitHubClient, list[float]]:
    waits: list[float] = []
    client = GitHubClient(
        settings_for("http://github.test"),
        transport=scripted(responses),
        clock=lambda: 1000.0,
        sleep=waits.append,
    )
    return client, waits


def test_it_pauses_until_reset_when_the_quota_is_low() -> None:
    low = {"x-ratelimit-remaining": "99", "x-ratelimit-reset": "1030"}
    client, waits = limited_client(
        [httpx.Response(200, json=[], headers=low), httpx.Response(200, json=[])]
    )
    client.request(7, "GET", "/x")
    assert waits == []  # the call that reveals the low quota is not delayed
    client.request(7, "GET", "/x")
    assert waits == [30.0]


def test_it_retries_after_the_time_github_asks_for() -> None:
    client, waits = limited_client(
        [httpx.Response(429, headers={"retry-after": "5"}), httpx.Response(200, json={})]
    )
    assert client.request(7, "GET", "/x").status_code == 200
    assert waits == [5.0]


def test_a_permission_refusal_is_not_retried() -> None:
    client, waits = limited_client([httpx.Response(403, json={"message": "no access"})])
    with pytest.raises(GitHubError, match="no access"):
        client.request(7, "GET", "/x")
    assert waits == []


def test_it_follows_pages() -> None:
    next_link = '<http://github.test/x?page=2>; rel="next"'
    client, _ = limited_client(
        [
            httpx.Response(200, json=[1, 2], headers={"link": next_link}),
            httpx.Response(200, json=[3]),
        ]
    )
    assert list(client.paginate(7, "/x")) == [1, 2, 3]


def test_graphql_errors_are_raised(server: FakeGitHub) -> None:
    client = GitHubClient(settings_for(server.url))
    server.graphql_responses.append({"errors": [{"message": "bad query"}]})
    with pytest.raises(GitHubError, match="bad query"):
        client.graphql(7, "query {}", {})
    server.graphql_responses.append({"data": {"ok": True}})
    assert client.graphql(7, "query {}", {}) == {"ok": True}
