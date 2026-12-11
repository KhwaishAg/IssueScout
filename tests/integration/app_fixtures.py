"""A whole service wired to real Qdrant and MongoDB, a fake GitHub and local git repos."""

import os
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import SecretStr
from pymongo.errors import PyMongoError

from issuescout.github.client import GitHubClient
from issuescout.indexing import repository as repository_module
from issuescout.indexing.dense import EmbeddingCache
from issuescout.settings import Settings
from issuescout.storage.mongo import StateStore, make_database
from issuescout.storage.qdrant import QdrantClient
from issuescout.workers.jobs import Job, JobType, new_job
from issuescout.workers.services import Services
from tests.fakes import FakeEncoder, FakeReranker
from tests.integration.git_helpers import commit, git
from tests.stubs.github import APP_ID, FakeGitHub, make_key_pair, running_github

PRIVATE_KEY, PUBLIC_KEY = make_key_pair()


@dataclass
class World:
    services: Services
    github: FakeGitHub
    encoder: FakeEncoder
    root: Path  # origin repositories live at root/<owner>/<name>.git
    scheduled: list[Job]  # follow-up jobs the handlers asked for

    def origin(self, full_name: str) -> Path:
        return self.root / f"{full_name}.git"

    def create_repository(self, full_name: str, files: dict[str, str]) -> str:
        origin = self.origin(full_name)
        origin.mkdir(parents=True)
        git(origin, "init", "-q", "-b", "main")
        return self.push(full_name, files)

    def push(self, full_name: str, files: Mapping[str, str | None]) -> str:
        """Write (or, for None, delete) files and commit them. Returns the commit."""
        origin = self.origin(full_name)
        for path, text in files.items():
            target = origin / path
            if text is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, newline="\n")
        self._when += 100
        return commit(origin, "change", self._when)

    _when: int = 1_700_000_000

    def job(
        self, job_type: JobType, repo_id: int, installation_id: int = 7, **payload: object
    ) -> Job:
        return new_job(job_type, installation_id, repo_id, dict(payload), uuid.uuid4().hex)


@pytest.fixture
def world(
    qdrant_client: QdrantClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[World]:
    tag = uuid.uuid4().hex[:12]
    root = tmp_path / "origins"
    root.mkdir()
    with running_github(PUBLIC_KEY) as fake:
        settings = Settings(
            _env_file=None,
            github_app_id=APP_ID,
            github_app_private_key=SecretStr(PRIVATE_KEY),
            github_api_url=fake.url,
            github_clone_url=root.as_uri(),
            mongodb_database=f"test_{tag}",
            qdrant_collection=f"test_{tag}",
            state_dir=tmp_path / "state",
        )
        db = make_database(settings)
        try:
            db.client.admin.command("ping")
        except PyMongoError as exc:
            if os.environ.get("CI"):
                pytest.fail(f"MongoDB not reachable: {exc}")
            pytest.skip("MongoDB not reachable")
        store = StateStore(db, settings)
        store.ensure_schema()
        encoder = FakeEncoder()
        scheduled: list[Job] = []
        services = Services(
            settings=settings,
            store=store,
            github=GitHubClient(settings),
            qdrant=qdrant_client,
            encoder=encoder,
            cache=EmbeddingCache(tmp_path / "cache"),
            reranker=FakeReranker(),
            schedule=scheduled.append,
        )
        # Write one chunk at a time, so a test can interrupt an index halfway.
        monkeypatch.setattr(repository_module, "GROUP_SIZE", 1)
        yield World(services, fake, encoder, root, scheduled)
        db.client.drop_database(db.name)
        db.client.close()
        for name in (settings.qdrant_collection, f"{settings.qdrant_collection}_issues"):
            if qdrant_client.collection_exists(name):
                qdrant_client.delete_collection(name)
