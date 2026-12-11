"""Run the ten scripted issues of P3.11 on this computer, posting nothing.

The real search models, Qdrant and MongoDB; a local copy of the sample project in
eval/sandbox/ and the fake GitHub from the tests. Run: python -m scripts.rehearse_sandbox
"""

import json
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

from pydantic import SecretStr
from tests.integration.git_helpers import commit, git
from tests.stubs.github import APP_ID, make_key_pair, running_github

from issuescout.settings import Settings
from issuescout.workers.jobs import JobType, new_job
from issuescout.workers.repositories import index_full
from issuescout.workers.respond import KIND, issue_respond
from issuescout.workers.services import build_services

SANDBOX = Path(__file__).parents[1] / "eval" / "sandbox"
REPO_ID, NAME = 1, "example/shop"


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="issuescout-rehearsal-"))
    origin = work / "origins" / f"{NAME}.git"
    shutil.copytree(SANDBOX / "project", origin)
    git(origin, "init", "-q", "-b", "main")
    commit(origin, "sample shop", 1_700_000_000)
    private, public = make_key_pair()
    tag = f"rehearsal_{uuid.uuid4().hex[:8]}"
    with running_github(public) as github:
        settings = Settings(
            _env_file=None,
            dry_run=True,
            github_app_id=APP_ID,
            github_app_private_key=SecretStr(private),
            github_api_url=github.url,
            github_clone_url=(work / "origins").as_uri(),
            mongodb_database=tag,
            qdrant_collection=tag,
            state_dir=work / "state",
        )
        services = build_services(settings, lambda job: None)
        services.store.ensure_schema()
        try:
            index_full(services, new_job(JobType.INDEX_FULL, 7, REPO_ID, {"repo": NAME}, "install"))
            correct = 0
            issues = json.loads((SANDBOX / "issues.json").read_text(encoding="utf-8"))
            for issue in issues:
                payload = {
                    "repo": NAME,
                    "issue_number": issue["number"],
                    "title": issue["title"],
                    "body": issue["body"],
                    "labels": [],
                    "author_type": "User",
                    "reason": "opened",
                }
                issue_respond(
                    services,
                    new_job(JobType.ISSUE_RESPOND, 7, REPO_ID, payload, f"i{issue['number']}"),
                )
                saved = services.store.response(REPO_ID, issue["number"], KIND) or {}
                commented = saved.get("status") == "dry_run"
                top = [f["path"] for f in saved.get("ranked_files", [])[:3]]
                if issue["expect"] is None:
                    ok = not commented
                    wanted = "silence"
                else:
                    ok = commented and issue["expect"] in top
                    wanted = issue["expect"]
                correct += ok
                if commented:
                    got = f"comment {top}"
                else:
                    why = saved.get("reason") or saved.get("confidence")
                    got = f"silent ({why}), top file {top[:1]}"
                print(f"{'ok  ' if ok else 'MISS'} #{issue['number']} wanted {wanted}: {got}")
            print(f"{correct} of {len(issues)} as expected")
        finally:
            services.qdrant.delete_collection(tag)
            services.store.db.client.drop_database(tag)
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
