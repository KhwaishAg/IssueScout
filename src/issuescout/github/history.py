"""Closed issues and the pull requests that fixed them, from GitHub's GraphQL API.

REST would need several calls per issue; one GraphQL query returns a page of issues with
their closing pull requests and changed files (FR-HIS-01 to 03).
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from issuescout.github.client import GitHubClient

PAGE_SIZE = 50
MIN_BODY = 30  # FR-HIS-06

_ISSUE_FIELDS = """
number title body closedAt state
author { __typename }
labels(first: 20) { nodes { name } }
closedByPullRequestsReferences(first: 5, includeClosedPrs: true) {
  nodes { number merged baseRefOid files(first: 100) { nodes { path } } }
}
"""

LIST_QUERY = f"""
query($owner: String!, $name: String!, $cursor: String) {{
  repository(owner: $owner, name: $name) {{
    issues(states: CLOSED, first: {PAGE_SIZE}, after: $cursor,
           orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{ {_ISSUE_FIELDS} }}
    }}
  }}
}}
"""

ONE_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{
    issue(number: $number) {{ {_ISSUE_FIELDS} }}
  }}
}}
"""


@dataclass(frozen=True)
class ClosedIssue:
    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    closed_at: str
    fix_pr_number: int | None  # the merged pull request that closed it, if any
    fixed_files: tuple[str, ...]
    base_sha: str | None


def parse_issue(node: dict[str, Any]) -> ClosedIssue | None:
    """None for issues we do not keep: open ones, bots' ones and nearly empty ones."""
    if node.get("state", "CLOSED") != "CLOSED":
        return None
    if (node.get("author") or {}).get("__typename") == "Bot":  # FR-HIS-04
        return None
    body = node.get("body") or ""
    if len(body.strip()) < MIN_BODY:
        return None
    merged = [p for p in node["closedByPullRequestsReferences"]["nodes"] if p["merged"]]
    fix = merged[0] if merged else None
    files = tuple(f["path"] for f in fix["files"]["nodes"]) if fix and fix["files"] else ()
    return ClosedIssue(
        number=node["number"],
        title=node["title"],
        body=body,
        labels=tuple(label["name"] for label in node["labels"]["nodes"]),
        closed_at=node["closedAt"],
        fix_pr_number=fix["number"] if fix else None,
        fixed_files=files,
        base_sha=fix["baseRefOid"] if fix else None,
    )


def closed_issues(
    client: GitHubClient, installation_id: int, repo: str, limit: int
) -> Iterator[ClosedIssue]:
    """Up to ``limit`` closed issues of ``owner/name``, most recently updated first."""
    owner, name = repo.split("/", 1)
    cursor: str | None = None
    seen = 0
    while seen < limit:
        data = client.graphql(
            installation_id, LIST_QUERY, {"owner": owner, "name": name, "cursor": cursor}
        )
        page = data["repository"]["issues"]
        for node in page["nodes"][: limit - seen]:
            if issue := parse_issue(node):
                yield issue
        seen += len(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            return
        cursor = page["pageInfo"]["endCursor"]


def closed_issue(
    client: GitHubClient, installation_id: int, repo: str, number: int
) -> ClosedIssue | None:
    owner, name = repo.split("/", 1)
    data = client.graphql(
        installation_id, ONE_QUERY, {"owner": owner, "name": name, "number": number}
    )
    node = data["repository"]["issue"]
    return parse_issue(node) if node else None
