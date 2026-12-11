"""The CI regression gate (SRS 10.8; FR-EVL-12, TC-22).

Indexing the 23 development issues is slow, searching them is quick. So the indexes are
built once into a *bundle* (a Qdrant snapshot plus the inputs of each issue), CI caches
the bundle, and every pull request only restores it, runs the full pipeline and compares
Recall@10 with the committed baseline.

Each issue is indexed under its own repository ID, so all 23 indexes live in one
collection and one snapshot. The bundle is keyed by a hash of everything that shapes the
index: change the chunker and the key changes, so CI rebuilds instead of testing the new
code against an old index.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import structlog

from issuescout.evaluation.commit_sync import CommitIndexer
from issuescout.evaluation.history_source import benchmark_history
from issuescout.evaluation.metrics import mean, recall_at_k
from issuescout.evaluation.prepare import mirror_for, prepare_split
from issuescout.indexing.dense import DenseEncoder, EmbeddingCache
from issuescout.indexing.pipeline import CLI_INDEX_VERSION, repo_id_for_name
from issuescout.retrieval.pipeline import locate
from issuescout.retrieval.rerank import Reranker
from issuescout.settings import Settings
from issuescout.storage.qdrant import QdrantClient

log = structlog.get_logger()

COLLECTION = "gate"
SNAPSHOT = "gate.snapshot"
MANIFEST = "manifest.json"
BASELINE = Path("eval/baseline.json")
MAX_DROP = 0.02  # FR-EVL-12: fail if Recall@10 falls more than 2 points
TIMEOUT = 1800.0

PACKAGE = Path(__file__).resolve().parents[1]
# Code whose output is stored in the bundle. Search code is deliberately not here: it is
# what the gate tests.
INDEX_SOURCES = (
    "indexing/chunker.py",
    "indexing/dense.py",
    "indexing/filters.py",
    "indexing/models.py",
    "indexing/pipeline.py",
    "indexing/sparse.py",
    "indexing/tokens.py",
    "evaluation/commit_sync.py",
    "evaluation/history_source.py",
    "evaluation/gate.py",
    "retrieval/history.py",
)
INDEX_SETTINGS = (
    "embedding_model",
    "embedding_revision",
    "embedding_max_seq_length",
    "chunk_max_tokens",
    "chunk_overlap_tokens",
    "window_lines",
    "window_overlap_lines",
    "sparse_k1",
    "sparse_b",
    "sparse_avgdl",
    "history_similarity_floor",
    "history_top_k",
)


class GateError(Exception):
    """The gate could not be run (as opposed to: it ran and quality dropped)."""


@dataclass(frozen=True)
class GateResult:
    recall: float
    baseline: float
    n_instances: int
    misses: tuple[str, ...]  # instances with a gold file outside the top 10

    @property
    def passed(self) -> bool:
        return passes(self.recall, self.baseline)


def passes(recall: float, baseline: float) -> bool:
    return recall >= baseline - MAX_DROP - 1e-9


def index_key(settings: Settings) -> str:
    """Fingerprint of the code and settings that decide what the bundle contains."""
    digest = hashlib.sha256()
    for name in INDEX_SOURCES:
        # Line endings differ between Windows and CI checkouts.
        digest.update((PACKAGE / name).read_bytes().replace(b"\r\n", b"\n"))
    values = {name: getattr(settings, name) for name in INDEX_SETTINGS}
    digest.update(json.dumps(values, sort_keys=True).encode())
    return digest.hexdigest()[:16]


def read_baseline(path: Path = BASELINE) -> float:
    try:
        return float(json.loads(path.read_text(encoding="utf-8"))["recall@10"])
    except (OSError, ValueError, KeyError) as exc:
        raise GateError(f"cannot read the baseline file {path}: {exc}") from exc


def build_bundle(
    bundle: Path,
    settings: Settings,
    *,
    client: QdrantClient,
    encoder: DenseEncoder,
    cache: EmbeddingCache,
) -> None:
    """Index every development issue at its base commit and save the result."""
    prepared = [p for p in prepare_split("dev", settings) if p.gold_files_present]
    bundle.mkdir(parents=True, exist_ok=True)
    if client.collection_exists(COLLECTION):
        client.delete_collection(COLLECTION)
    state_file = bundle / "state.json"
    state_file.unlink(missing_ok=True)

    repos = {p.instance.repo for p in prepared}
    history_for = benchmark_history(settings, encoder, cache, repos)
    issues: list[dict[str, Any]] = []
    for item in prepared:
        inst = item.instance
        CommitIndexer(
            mirror_for(inst.repo, settings),
            repo_name=inst.instance_id,  # one repository ID per issue
            settings=settings,
            client=client,
            encoder=encoder,
            cache=cache,
            collection=COLLECTION,
            state_file=state_file,
        ).advance(inst.base_commit)
        issues.append(
            {
                "instance_id": inst.instance_id,
                "problem_statement": inst.problem_statement,
                "gold_files": list(inst.gold_files),
                "history": history_for(inst),
            }
        )
    save_snapshot(bundle / SNAPSHOT, settings, client)
    manifest = {"index_key": index_key(settings), "issues": issues}
    (bundle / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")


def save_snapshot(
    path: Path, settings: Settings, client: QdrantClient, collection: str = COLLECTION
) -> None:
    # Writing a snapshot of 90,000 chunks takes longer than the client's usual 5 s timeout.
    patient = QdrantClient(url=settings.qdrant_url, timeout=int(TIMEOUT))
    snapshot = patient.create_snapshot(collection_name=collection, wait=True)
    if snapshot is None:
        raise GateError("Qdrant did not create a snapshot")
    url = f"{settings.qdrant_url}/collections/{collection}/snapshots/{snapshot.name}"
    with httpx.stream("GET", url, timeout=TIMEOUT) as response:
        response.raise_for_status()
        with path.open("wb") as out:
            for block in response.iter_bytes():
                out.write(block)
    client.delete_snapshot(collection_name=collection, snapshot_name=snapshot.name)


def restore_snapshot(path: Path, settings: Settings, collection: str = COLLECTION) -> None:
    url = f"{settings.qdrant_url}/collections/{collection}/snapshots/upload"
    with path.open("rb") as handle:
        response = httpx.post(
            url,
            params={"wait": "true", "priority": "snapshot"},
            files={"snapshot": (path.name, handle)},
            timeout=TIMEOUT,
        )
    response.raise_for_status()


def load_manifest(bundle: Path, settings: Settings) -> list[dict[str, Any]]:
    try:
        manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError(f"no usable bundle in {bundle}; run `issuescout gate --build`") from exc
    if manifest["index_key"] != index_key(settings):
        raise GateError(
            "the bundle was built by different indexing code or settings; "
            "run `issuescout gate --build`"
        )
    issues: list[dict[str, Any]] = manifest["issues"]
    return issues


def score(
    issues: list[dict[str, Any]], rank: Callable[[dict[str, Any]], list[str]]
) -> tuple[float, tuple[str, ...]]:
    """Mean Recall@10 of ``rank`` over the issues, and the ones that missed a file."""
    values, misses = [], []
    for issue in issues:
        value = recall_at_k(rank(issue), set(issue["gold_files"]), 10)
        values.append(value)
        if value < 1.0:
            misses.append(issue["instance_id"])
    return mean(values), tuple(misses)


def run_gate(
    bundle: Path,
    settings: Settings,
    *,
    client: QdrantClient,
    encoder: DenseEncoder,
    reranker: Reranker,
    baseline: float,
) -> GateResult:
    """Restore the bundle, run the full pipeline on every issue, compare with the baseline."""
    issues = load_manifest(bundle, settings)
    restore_snapshot(bundle / SNAPSHOT, settings)
    # A slow CI machine must not push the pipeline into degraded mode.
    patient = settings.model_copy(
        update={"encode_timeout_seconds": 600.0, "rerank_timeout_seconds": 600.0}
    )

    def rank(issue: dict[str, Any]) -> list[str]:
        location = locate(
            issue["problem_statement"],
            client=client,
            repo_id=repo_id_for_name(issue["instance_id"]),
            index_version=CLI_INDEX_VERSION,
            settings=patient,
            encoder=encoder,
            reranker=reranker,
            history=issue["history"],
            collection=COLLECTION,
        )
        if location.degraded:
            raise GateError(f"a model failed ({', '.join(location.degraded)}); not a valid run")
        return [f.path for f in location.files]

    recall, misses = score(issues, rank)
    return GateResult(recall, baseline, len(issues), misses)
