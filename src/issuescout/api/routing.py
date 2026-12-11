"""Which jobs a webhook event asks for (SRS 8.1).

A pure function from event to jobs: no network and no database, so every row of the table
in the specification is a one-line test.
"""

from typing import Any

from issuescout.settings import Settings
from issuescout.workers.jobs import Job, JobType, new_job

COMMAND_PREFIX = "/issuescout"
# Events a person's account causes on our behalf; these are the ones a bot could loop on.
FROM_A_BOT_IS_IGNORED = ("issues", "issue_comment", "push")


def route(event: str, payload: dict[str, Any], delivery_id: str, settings: Settings) -> list[Job]:
    """Jobs for an event; an empty list means "acknowledged and ignored".

    Raises KeyError or TypeError if the payload lacks what its event type must have.
    """
    if event in FROM_A_BOT_IS_IGNORED and payload.get("sender", {}).get("type") == "Bot":
        return []  # FR-APP-09: never react to ourselves or another bot
    action = payload.get("action")

    def job(job_type: JobType, repo_id: int, data: dict[str, Any]) -> Job:
        return new_job(job_type, installation_id, repo_id, data, delivery_id)

    if event == "installation":
        installation_id = payload["installation"]["id"]
        account = payload["installation"]["account"]
        if action == "created":
            return [
                job(JobType.INDEX_FULL, r["id"], _repo(r, account))
                for r in payload.get("repositories", [])
            ]
        if action == "deleted":
            return [job(JobType.DATA_DELETE, 0, {"scope": "installation"})]
        return []

    if event == "installation_repositories":
        installation_id = payload["installation"]["id"]
        account = payload["installation"]["account"]
        added = [
            job(JobType.INDEX_FULL, r["id"], _repo(r, account))
            for r in payload.get("repositories_added", [])
        ]
        removed = [
            job(JobType.DATA_DELETE, r["id"], {"scope": "repository"})
            for r in payload.get("repositories_removed", [])
        ]
        return added + removed

    if event == "issues":
        installation_id = payload["installation"]["id"]
        repository, issue = payload["repository"], payload["issue"]
        repo_id = repository["id"]
        data = _issue(repository, issue)
        if action == "opened":
            return [job(JobType.ISSUE_RESPOND, repo_id, {**data, "reason": "opened"})]
        if action == "edited" and "body" in payload.get("changes", {}):
            # The worker replies only if it stayed silent before.
            return [job(JobType.ISSUE_RESPOND, repo_id, {**data, "reason": "edited"})]
        if action == "closed":
            return [
                job(JobType.HISTORY_ADD, repo_id, data),
                job(JobType.LIVE_HIT, repo_id, data),
            ]
        return []

    if event == "issue_comment":
        installation_id = payload["installation"]["id"]
        repository, issue = payload["repository"], payload["issue"]
        if action != "created" or "pull_request" in issue:
            return []
        text = payload["comment"]["body"] or ""
        mention = f"@{settings.github_app_slug}".lower()
        if not (text.lstrip().startswith(COMMAND_PREFIX) or mention in text.lower()):
            return []
        data = {
            **_issue(repository, issue),
            "comment": text,
            "commenter": payload["comment"]["user"]["login"],
        }
        return [job(JobType.COMMENT_ANSWER, repository["id"], data)]

    if event == "push":
        installation_id = payload["installation"]["id"]
        repository = payload["repository"]
        if payload["ref"] != f"refs/heads/{repository['default_branch']}":
            return []
        data = {"repo": repository["full_name"], "after": payload["after"]}
        return [job(JobType.INDEX_SYNC, repository["id"], data)]

    return []


def _repo(repository: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    return {
        "repo": repository["full_name"],
        "account": account["login"],
        "account_type": account["type"],
    }


def _issue(repository: dict[str, Any], issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "repo": repository["full_name"],
        "issue_number": issue["number"],
        "title": issue["title"],
        "body": issue.get("body") or "",
        "labels": [label["name"] for label in issue.get("labels", [])],
        "author_type": issue["user"]["type"],
    }
