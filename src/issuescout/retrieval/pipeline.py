"""The full retrieval pipeline: issue in, ranked files with a confidence label out.

This is the "full" mode of FR-RET-04 and what the bot will call: query builder, hybrid
search, reranker, file score with history, confidence. If a model fails, it carries on
with the stages that remain, down to keyword search, and says so (FR-RET-13).
"""

from collections.abc import Mapping
from dataclasses import dataclass

from issuescout.indexing.dense import DenseEncoder
from issuescout.retrieval.aggregate import aggregate_files
from issuescout.retrieval.baseline import RankedFile, retrieve_hits
from issuescout.retrieval.confidence import Confidence, label
from issuescout.retrieval.rerank import Reranker
from issuescout.settings import Settings
from issuescout.storage.qdrant import QdrantClient


@dataclass(frozen=True)
class Location:
    files: list[RankedFile]  # best first
    confidence: Confidence
    degraded: tuple[str, ...]  # stages that failed; empty for a normal result


def locate(
    issue: str,
    *,
    client: QdrantClient,
    repo_id: int,
    index_version: int,
    settings: Settings,
    encoder: DenseEncoder,
    reranker: Reranker,
    history: Mapping[str, float] | None = None,
    collection: str | None = None,
) -> Location:
    degraded: list[str] = []
    hits = retrieve_hits(
        issue,
        client=client,
        repo_id=repo_id,
        index_version=index_version,
        mode="hybrid_rerank",
        settings=settings,
        encoder=encoder,
        reranker=reranker,
        collection=collection,
        use_query_builder=True,
        degraded=degraded,
    )
    files = aggregate_files(hits, settings, logits="reranker" not in degraded, history=history)
    return Location(files, label(files, settings, degraded=bool(degraded)), tuple(degraded))
