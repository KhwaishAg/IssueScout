"""Handlers that add, rebuild and remove a repository (FR-IDX-01, FR-APP-10)."""

import os
import shutil
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import structlog

from issuescout.indexing.mirror import BranchMissing, RepoMirror, token_env
from issuescout.indexing.pipeline import termstats_store
from issuescout.indexing.repository import (
    IndexTarget,
    RepositoryTooLarge,
    build_index,
    sync_index,
)
from issuescout.storage.mongo import RepoStatus
from issuescout.storage.qdrant import (
    count_points,
    delete_issues,
    delete_other_versions,
    delete_repository,
    issues_collection,
)
from issuescout.workers.jobs import Job, JobType, new_job
from issuescout.workers.runner import Postpone
from issuescout.workers.services import Services

log = structlog.get_logger()


def mirror_path(services: Services, repo_id: int) -> Path:
    return services.settings.state_dir / "mirrors" / f"{repo_id}.git"


def open_mirror(
    services: Services, installation_id: int, repo_id: int, full_name: str, branch: str
) -> RepoMirror:
    """The up-to-date mirror of a repository, fetched with a fresh installation token."""
    base = services.settings.github_clone_url.rstrip("/")
    env = (
        token_env(services.github.installation_token(installation_id), base)
        if base.startswith("https://")
        else {}
    )
    return RepoMirror.branch(f"{base}/{full_name}.git", mirror_path(services, repo_id), branch, env)


def index_target(
    services: Services, installation_id: int, repo_id: int, version: int
) -> IndexTarget:
    return IndexTarget(
        repo_id=repo_id,
        installation_id=installation_id,
        version=version,
        settings=services.settings,
        client=services.qdrant,
        encoder=services.encoder,
        cache=services.cache,
        collection=services.settings.qdrant_collection,
    )


def index_full(services: Services, job: Job) -> None:
    """Build a new index version and switch to it only if the whole build succeeds."""
    store, repo_id, full_name = services.store, job.repo_id, job.payload["repo"]
    info = services.github.request(job.installation_id, "GET", f"/repos/{full_name}").json()
    branch = info["default_branch"]
    if "account" in job.payload:
        store.save_installation(
            job.installation_id, job.payload["account"], job.payload["account_type"]
        )
    store.save_repository(repo_id, job.installation_id, full_name, branch)
    record = store.repository(repo_id)
    assert record is not None
    active: int | None = record["active_index_version"]
    version = (active or 0) + 1
    if active is None:
        store.set_repository_status(repo_id, RepoStatus.INDEXING)
    # Drop superseded versions; keep the live one and any half-built one to resume.
    delete_other_versions(
        services.qdrant,
        repo_id=repo_id,
        keep=[v for v in (active, version) if v is not None],
        collection=services.settings.qdrant_collection,
    )
    try:
        mirror = open_mirror(services, job.installation_id, repo_id, full_name, branch)
        commit = mirror.head(branch)
        target = index_target(services, job.installation_id, repo_id, version)
        stats = build_index(mirror, commit, target, _excluded(record))
    except (RepositoryTooLarge, BranchMissing) as exc:
        log.warning("repository_not_indexable", repo_id=repo_id, reason=str(exc))
        store.set_repository_status(repo_id, RepoStatus.FAILED, str(exc))
        return  # retrying cannot help
    except Exception as exc:
        if active is None:  # otherwise the old index keeps serving
            store.set_repository_status(repo_id, RepoStatus.FAILED, type(exc).__name__)
        raise
    store.activate_index(repo_id, version, commit, {"files": stats.files, "chunks": stats.chunks})
    if active is None:
        # Past issues are fetched separately: if that fails, the code index still works.
        services.schedule(
            new_job(
                JobType.HISTORY_ADD,
                job.installation_id,
                repo_id,
                {"repo": full_name, "all": True},
                job.correlation_id,
            )
        )


def index_sync(services: Services, job: Job) -> None:
    """Bring the live index up to the head of the default branch (SRS 4.4).

    It always syncs to the current head, not to the commit that triggered it, so a burst of
    pushes is handled by the first job and the rest find nothing left to do (FR-SYN-05).
    """
    record = services.store.repository(job.repo_id)
    if record is None:
        return
    version, indexed = record["active_index_version"], record["indexed_sha"]
    if version is None:
        if record["status"] == RepoStatus.INDEXING:
            raise Postpone(services.settings.lock_wait_seconds, "the first index is running")
        # Never indexed, for example because it was empty at install: try now.
        _schedule_full_index(services, job, record)
        return
    branch = record["default_branch"]
    mirror = open_mirror(
        services, record["installation_id"], job.repo_id, record["full_name"], branch
    )
    head = mirror.head(branch)
    if head == indexed:
        return
    if not (mirror.has_commit(indexed) and mirror.is_ancestor(indexed, head)):
        # A force push removed the commit we indexed, so a diff would be wrong (FR-SYN-06).
        log.warning("history_rewritten", repo_id=job.repo_id)
        _schedule_full_index(services, job, record)
        return
    target = index_target(services, record["installation_id"], job.repo_id, version)
    sync_index(mirror, indexed, head, target, _excluded(record))
    chunks = count_points(
        services.qdrant,
        repo_id=job.repo_id,
        index_version=version,
        collection=target.collection,
    )
    services.store.activate_index(
        job.repo_id, version, head, {**record["counts"], "chunks": chunks}
    )


def _schedule_full_index(services: Services, job: Job, record: Mapping[str, Any]) -> None:
    services.schedule(
        new_job(
            JobType.INDEX_FULL,
            record["installation_id"],
            job.repo_id,
            {"repo": record["full_name"]},
            job.correlation_id,
        )
    )


def _excluded(record: dict[str, Any]) -> list[str]:
    return list(record.get("config", {}).get("exclude_paths", []))


def remove_repository(services: Services, repo_id: int) -> None:
    """Delete a repository's vectors, past issues, term statistics, mirror and records."""
    collection = services.settings.qdrant_collection
    if services.qdrant.collection_exists(collection):
        delete_repository(services.qdrant, repo_id=repo_id, collection=collection)
    delete_issues(services.qdrant, repo_id=repo_id, collection=issues_collection(collection))
    for stats in termstats_store(services.settings).root.glob(f"{collection}*/{repo_id}.json"):
        stats.unlink()
    _delete_tree(mirror_path(services, repo_id))
    services.store.delete_repository(repo_id)
    log.info("repository_removed", repo_id=repo_id)


def _delete_tree(path: Path) -> None:
    def make_writable(function: Callable[[str], object], name: str, _: BaseException) -> None:
        os.chmod(name, stat.S_IWRITE)  # git marks its object files read-only on Windows
        function(name)

    if path.exists():
        shutil.rmtree(path, onexc=make_writable)


def data_delete(services: Services, job: Job) -> None:
    if job.payload["scope"] == "installation":
        for repo in services.store.repositories_of(job.installation_id):
            remove_repository(services, repo["_id"])
        services.store.delete_installation(job.installation_id)
        services.github.forget_installation(job.installation_id)
    else:
        remove_repository(services, job.repo_id)
