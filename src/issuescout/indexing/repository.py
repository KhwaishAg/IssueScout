"""Build and update the index of one installed repository (SRS 4.3, 4.4).

A full index is written as a *new* index version and only then switched to, so searches
keep using the old one if the build dies halfway (FR-IDX-18). Point IDs are deterministic,
so running the same build again skips the chunks already written and carries on from there
(FR-IDX-15).
"""

from collections.abc import Sequence
from dataclasses import dataclass

import structlog

from issuescout.indexing.chunker import chunk_file
from issuescout.indexing.dense import DenseEncoder, EmbeddingCache
from issuescout.indexing.filters import BINARY_SNIFF_BYTES, skip_reason
from issuescout.indexing.mirror import RepoMirror, TreeEntry
from issuescout.indexing.models import Chunk
from issuescout.indexing.pipeline import (
    GROUP_SIZE,
    embed_and_upsert,
    forget_points,
    load_termstats,
    termstats_key,
    termstats_store,
)
from issuescout.indexing.termstats import TermStats
from issuescout.settings import Settings
from issuescout.storage.qdrant import (
    QdrantClient,
    delete_points,
    delete_stale_points,
    existing_point_ids,
    fetch_repo_points,
    point_id,
)

log = structlog.get_logger()

BLOB_GROUP = 200  # files read from git per round trip


class RepositoryTooLarge(Exception):
    """Over the limits of FR-IDX-16. Retrying would not help."""


@dataclass
class BuildStats:
    files: int = 0
    chunks: int = 0
    chunks_written: int = 0  # less than ``chunks`` when a build resumes


@dataclass
class IndexTarget:
    """Where the chunks of one repository version go."""

    repo_id: int
    installation_id: int
    version: int
    settings: Settings
    client: QdrantClient
    encoder: DenseEncoder
    cache: EmbeddingCache
    collection: str

    def termstats(self) -> TermStats:
        return load_termstats(
            self.settings, self.client, self.repo_id, self.collection, self.version
        )

    def save_termstats(self, stats: TermStats) -> None:
        key = termstats_key(self.collection, self.version)
        termstats_store(self.settings).save(key, self.repo_id, stats)

    def chunk_id(self, chunk: Chunk) -> str:
        return point_id(self.repo_id, self.version, chunk)

    def write(self, chunks: list[Chunk], commit: str, termstats: TermStats) -> None:
        """Store chunks, replacing any with the same ID. Cached embeddings are reused."""
        for start in range(0, len(chunks), GROUP_SIZE):
            embed_and_upsert(
                chunks[start : start + GROUP_SIZE],
                settings=self.settings,
                client=self.client,
                encoder=self.encoder,
                cache=self.cache,
                repo_id=self.repo_id,
                commit_sha=commit,
                collection=self.collection,
                termstats=termstats,
                index_version=self.version,
                installation_id=self.installation_id,
            )

    def write_missing(self, chunks: list[Chunk], commit: str, termstats: TermStats) -> int:
        """Embed and store the chunks that are not in the index yet. Returns how many."""
        written = 0
        for start in range(0, len(chunks), GROUP_SIZE):
            group = chunks[start : start + GROUP_SIZE]
            present = existing_point_ids(
                self.client, [self.chunk_id(c) for c in group], self.collection
            )
            missing = [c for c in group if self.chunk_id(c) not in present]
            if not missing:
                continue
            self.write(missing, commit, termstats)
            written += len(missing)
        return written


def indexable(
    entries: Sequence[TreeEntry], settings: Settings, exclude_paths: Sequence[str] = ()
) -> list[TreeEntry]:
    """Files worth reading, judged by path and size alone."""
    return [e for e in entries if skip_reason(e.path, b"", e.size, settings, exclude_paths) is None]


def check_size(entries: Sequence[TreeEntry], settings: Settings) -> None:
    files = indexable(entries, settings)
    total = sum(e.size for e in entries)
    if len(files) > settings.max_repo_files:
        raise RepositoryTooLarge(
            f"{len(files)} source files; the limit is {settings.max_repo_files}"
        )
    if total > settings.max_repo_bytes:
        raise RepositoryTooLarge(
            f"{total // 1_000_000} MB; the limit is {settings.max_repo_bytes // 1_000_000} MB"
        )


def chunk_entries(
    mirror: RepoMirror,
    entries: Sequence[TreeEntry],
    settings: Settings,
    exclude_paths: Sequence[str] = (),
) -> tuple[int, list[Chunk]]:
    """``(files read, their chunks)``, skipping files whose content rules them out."""
    blobs = mirror.read_blobs([e.sha for e in entries])
    files, chunks = 0, []
    for entry in entries:
        data = blobs[entry.sha]
        head = data[:BINARY_SNIFF_BYTES]
        if skip_reason(entry.path, head, entry.size, settings, exclude_paths) is not None:
            continue
        files += 1
        chunks.extend(chunk_file(entry.path, data, settings))
    return files, chunks


def build_index(
    mirror: RepoMirror, commit: str, target: IndexTarget, exclude_paths: Sequence[str] = ()
) -> BuildStats:
    """Index every file of ``commit`` into ``target.version``."""
    entries = mirror.list_tree(commit)
    check_size(entries, target.settings)
    candidates = indexable(entries, target.settings, exclude_paths)
    stats = BuildStats()
    termstats = target.termstats()
    wanted: set[str] = set()
    for start in range(0, len(candidates), BLOB_GROUP):
        batch = candidates[start : start + BLOB_GROUP]
        files, chunks = chunk_entries(mirror, batch, target.settings, exclude_paths)
        stats.files += files
        stats.chunks += len(chunks)
        stats.chunks_written += target.write_missing(chunks, commit, termstats)
        wanted.update(target.chunk_id(c) for c in chunks)
        target.save_termstats(termstats)
    if wanted:
        # A resumed build may hold chunks of an earlier commit that no longer exist.
        delete_stale_points(
            target.client,
            repo_id=target.repo_id,
            index_version=target.version,
            keep_ids=wanted,
            collection=target.collection,
            on_delete=forget_points(termstats),
        )
        target.save_termstats(termstats)
    log.info(
        "index_built",
        repo_id=target.repo_id,
        version=target.version,
        files=stats.files,
        chunks=stats.chunks,
        written=stats.chunks_written,
    )
    return stats


@dataclass
class SyncResult:
    files_changed: int
    chunks_removed: int


def sync_index(
    mirror: RepoMirror,
    old: str,
    new: str,
    target: IndexTarget,
    exclude_paths: Sequence[str] = (),
) -> SyncResult:
    """Move the live index from commit ``old`` to ``new``, touching only changed files.

    Every chunk of a changed file is written again, because an unchanged function may have
    moved to other lines. Its embedding comes from the cache, so only code that actually
    changed is encoded (FR-SYN-02). Chunks that no longer exist are deleted (FR-SYN-03).
    """
    changes = mirror.changed_files(old, new)
    if not changes:
        return SyncResult(0, 0)
    entries = {e.path: e for e in mirror.list_tree(new)}
    present = [entries[path] for status, path in changes if status != "D" and path in entries]
    _, chunks = chunk_entries(
        mirror, indexable(present, target.settings, exclude_paths), target.settings, exclude_paths
    )
    wanted = {target.chunk_id(c) for c in chunks}
    termstats = target.termstats()
    gone = [
        point
        for point in fetch_repo_points(
            target.client,
            repo_id=target.repo_id,
            index_version=target.version,
            paths=[path for _, path in changes],
            collection=target.collection,
        )
        if point.id not in wanted
    ]
    forget_points(termstats)(gone)
    delete_points(target.client, [p.id for p in gone], target.collection)
    target.write(chunks, new, termstats)
    target.save_termstats(termstats)
    log.info(
        "index_synced",
        repo_id=target.repo_id,
        files=len(changes),
        chunks=len(chunks),
        removed=len(gone),
    )
    return SyncResult(len(changes), len(gone))
