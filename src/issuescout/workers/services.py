"""What the job handlers work with, built once per worker process."""

from collections.abc import Callable
from dataclasses import dataclass

from issuescout.generation.llm import ChatModel, chat_model
from issuescout.github.client import GitHubClient
from issuescout.indexing.dense import DenseEncoder, EmbeddingCache, SentenceTransformerEncoder
from issuescout.retrieval.rerank import CrossEncoderReranker, Reranker
from issuescout.settings import Settings
from issuescout.storage.mongo import StateStore, make_database
from issuescout.storage.qdrant import QdrantClient, make_client
from issuescout.workers.jobs import Job


@dataclass
class Services:
    settings: Settings
    store: StateStore
    github: GitHubClient
    qdrant: QdrantClient
    encoder: DenseEncoder
    cache: EmbeddingCache
    reranker: Reranker
    schedule: Callable[[Job], None]  # queue a follow-up job
    llm: ChatModel | None = None  # None: comments list files without prose


def build_services(settings: Settings, schedule: Callable[[Job], None]) -> Services:
    store = StateStore(make_database(settings), settings)
    store.ensure_schema()
    return Services(
        settings=settings,
        store=store,
        github=GitHubClient(settings),
        qdrant=make_client(settings),
        # Both models load on first use, so a worker that only deletes data stays small.
        encoder=SentenceTransformerEncoder.from_settings(settings),
        cache=EmbeddingCache(settings.state_dir / "embeddings"),
        reranker=CrossEncoderReranker.from_settings(settings),
        schedule=schedule,
        llm=chat_model(settings),
    )
