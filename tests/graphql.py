"""GraphQL answers shaped like GitHub's."""

from typing import Any


def issue_node(
    number: int,
    title: str,
    body: str,
    files: list[str] | None = None,
    *,
    merged: bool = True,
    author: str = "User",
) -> dict[str, Any]:
    pulls = (
        [
            {
                "number": number + 100,
                "merged": merged,
                "baseRefOid": "abc",
                "files": {"nodes": [{"path": p} for p in files]},
            }
        ]
        if files
        else []
    )
    return {
        "number": number,
        "title": title,
        "body": body,
        "state": "CLOSED",
        "closedAt": "2026-01-01T00:00:00Z",
        "author": {"__typename": author},
        "labels": {"nodes": [{"name": "bug"}]},
        "closedByPullRequestsReferences": {"nodes": pulls},
    }


def issue_page(nodes: list[dict[str, Any]], next_cursor: str | None = None) -> dict[str, Any]:
    info = {"hasNextPage": next_cursor is not None, "endCursor": next_cursor}
    return {"data": {"repository": {"issues": {"pageInfo": info, "nodes": nodes}}}}


def one_issue(node: dict[str, Any] | None) -> dict[str, Any]:
    return {"data": {"repository": {"issue": node}}}
