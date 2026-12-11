"""Typed settings: every tunable value lives here (NFR-MNT-04).

Field names are the lowercase form of the SRS Appendix B names, so the environment
variable ``DENSE_TOP_K`` sets ``Settings.dense_top_k``. Values are read from the
environment and from an ignored ``.env`` file; nothing secret has a default.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # Retrieval (Appendix B)
    dense_top_k: int = Field(50, gt=0, description="Dense candidates per query")
    sparse_top_k: int = Field(50, gt=0, description="Sparse candidates per query")
    fused_top_k: int = Field(50, gt=0, description="Chunks kept after fusing dense and sparse")
    rerank_depth: int = Field(30, gt=0, description="Fused candidates passed to the reranker")
    max_files: int = Field(5, gt=0, description="Files shown in a comment")
    max_symbols_per_file: int = Field(3, gt=0, description="Symbols shown per file")
    agg_alpha: float = Field(0.10, ge=0, description="Credit for further chunks in a file")
    history_beta: float = Field(0.15, ge=0, description="Weight of the history term")
    history_similarity_floor: float = Field(
        0.6, ge=-1, le=1, description="Past issues less similar than this are ignored"
    )
    history_top_k: int = Field(10, gt=0, description="Similar past issues used")
    query_term_boost: float = Field(
        2.0, ge=1, description="Keyword weight of paths, identifiers and errors"
    )
    encode_timeout_seconds: float = Field(10.0, gt=0, description="Then keyword search only")
    rerank_timeout_seconds: float = Field(20.0, gt=0, description="Then the fused ranking")
    # Fitted on 123 issues (scripts/calibrate.py, eval/calibration.json). They depend on the
    # models and the file score, so refit after changing either.
    conf_high: float | None = 1.2742
    conf_medium: float | None = 0.0638

    # Chunking (Appendix B)
    chunk_max_tokens: int = Field(400, gt=0, description="Largest chunk before splitting")
    chunk_overlap_tokens: int = Field(60, ge=0, description="Overlap between split windows")
    window_lines: int = Field(60, gt=0, description="Line-window size for fallback chunking")
    window_overlap_lines: int = Field(10, ge=0, description="Overlap between line windows")

    # Encoders (SRS 4.3 step 7, 5.2). Chosen by measurement, see
    # docs/decisions/0006-embedding-and-reranker-models.md. Revisions are pinned so a model
    # updated upstream cannot silently change benchmark numbers.
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_revision: str | None = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    # Text put in front of a search query (not in front of code). Some models ask for an
    # instruction here; MiniLM does not.
    embedding_query_prefix: str = ""
    embedding_max_seq_length: int = Field(512, gt=0, description="Token cap per chunk")
    dense_batch_size: int = Field(32, gt=0, description="Chunks per encoder batch")
    # "cuda" speeds up bulk indexing on an NVIDIA GPU. The reranker stays on the CPU, so
    # measured latencies match the CPU server the service targets.
    embedding_device: Literal["cpu", "cuda"] = "cpu"
    embedding_cache_dir: Path = Path(".embedding_cache")
    # Cross-encoder reranker (SRS 5.2, 5.3; decision record 0006).
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    reranker_revision: str | None = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
    reranker_max_length: int = Field(512, gt=0, description="Tokens per (query, chunk) pair")
    reranker_batch_size: int = Field(16, gt=0, description="Pairs scored per forward pass")
    # Sparse term weighting (BM25 TF part; Qdrant applies IDF). avgdl is a placeholder
    # until P1.7 measures the real mean chunk length.
    sparse_k1: float = Field(1.2, gt=0)
    sparse_b: float = Field(0.75, ge=0, le=1)
    sparse_avgdl: float = Field(120.0, gt=0)

    # Generation (Appendix B)
    llm_api_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "openai/gpt-oss-20b"  # used when GROQ_API_KEY is set
    groq_api_key: SecretStr | None = None
    ollama_url: str = "http://127.0.0.1:11434/v1"
    ollama_model: str = ""  # local fallback; empty turns it off
    llm_timeout_seconds: int = Field(20, gt=0, description="Hard limit on generation")
    llm_max_output_tokens: int = Field(500, gt=0, description="Output cap per response")

    # Limits (Appendix B)
    max_comments_per_repo_per_day: int = Field(60, gt=0)
    max_locate_per_issue: int = Field(3, gt=0, description="/issuescout locate runs per issue")
    min_issue_body_chars: int = Field(30, ge=0, description="Shorter issues get no reply")
    max_similar_issues: int = Field(3, ge=0, description="Past issues listed in a comment")
    index_wait_seconds: float = Field(3600.0, ge=0, description="Wait this long for an index")
    max_answers_per_issue: int = Field(5, gt=0)
    max_file_bytes: int = Field(500_000, gt=0, description="Largest file indexed")
    max_repo_files: int = Field(20_000, gt=0, description="Largest repository accepted")
    max_repo_bytes: int = Field(500_000_000, gt=0, description="Largest repository accepted")
    history_max_issues: int = Field(5_000, gt=0, description="Closed issues ingested per repo")

    # Jobs (NFR-REL-03, FR-OPS-04). Waits before the first, second and third retry.
    retry_delays_seconds: tuple[float, ...] = (30.0, 120.0, 600.0)
    lock_ttl_seconds: float = Field(300.0, gt=0, description="A dead worker's lock expires")
    lock_wait_seconds: float = Field(30.0, ge=0, description="Wait when a repository is busy")
    queue_prefix: str = ""  # lets tests use their own queues
    sync_delay_seconds: float = Field(60.0, ge=0, description="Pushes this close are merged")

    # How long records are kept (SRS 6.5).
    delivery_ttl_days: int = Field(7, gt=0, description="Webhook dedupe records")
    job_ttl_days: int = Field(30, gt=0, description="Finished job records")

    # Safety switch (FR-OPS-07): process events fully, post nothing.
    dry_run: bool = False

    # Service endpoints; defaults match the local Docker Compose stack (P0.3).
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_collection: str = "code_chunks"  # one collection per ablation configuration
    mongodb_uri: str = "mongodb://127.0.0.1:27017"
    mongodb_database: str = "issuescout"
    rabbitmq_url: str = "amqp://guest:guest@127.0.0.1:5672//"
    mlflow_tracking_uri: str = "http://127.0.0.1:5000"

    # GitHub App credentials (FR-APP-07/08). No defaults; SecretStr keeps them out of
    # reprs and logs. Supplied only through the environment or the ignored .env file.
    github_app_id: int | None = None
    github_app_private_key: SecretStr | None = None
    github_webhook_secret: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    github_rate_limit_floor: int = Field(100, ge=0, description="Pause below this many calls left")
    github_clone_url: str = "https://github.com"
    github_timeout_seconds: float = Field(20.0, gt=0)
    github_app_slug: str = "issuescout"  # how users mention the bot: @<slug>

    # Webhook gateway (SRS 8.1).
    webhook_max_bytes: int = Field(5_000_000, gt=0, description="Larger bodies get HTTP 413")

    # SWE-bench: bare mirrors of the benchmark repositories live under state_dir/swebench.
    # Local state: clones of remote repositories for the CLI.
    state_dir: Path = Path(".issuescout")

    @field_validator("qdrant_url", "mongodb_uri", "rabbitmq_url", "mlflow_tracking_uri")
    @classmethod
    def _use_ipv4_loopback(cls, value: str) -> str:
        """Rewrite a ``localhost`` host to ``127.0.0.1``.

        On Windows, ``localhost`` resolves to IPv6 first; the services listen on IPv4
        only, so every new connection waited about a second for the IPv6 attempt to time
        out before falling back. That made each Qdrant call take about 2 s. The loopback
        address is the same machine without the delay.
        """
        return value.replace("//localhost", "//127.0.0.1").replace("@localhost", "@127.0.0.1")

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"


@lru_cache
def get_settings() -> Settings:
    """Load settings once per process. Tests call ``get_settings.cache_clear()``."""
    return Settings()
