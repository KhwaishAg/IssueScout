"""Run the full pipeline on the calibration set and fit the confidence thresholds.

Usage: uv run python scripts/calibrate.py
Writes eval/calibration.json and logs the run to MLflow. Takes a long time: it indexes
123 commits.
"""

import json
import sys
from pathlib import Path

from issuescout.evaluation.calibration import (
    Outcome,
    calibration_instances,
    cross_validated_high,
    fit,
    summarise,
)
from issuescout.evaluation.configs import CONFIGS
from issuescout.evaluation.history_source import benchmark_history
from issuescout.evaluation.prepare import prepare_split
from issuescout.evaluation.runner import run_config
from issuescout.evaluation.tracking import log_run
from issuescout.indexing.dense import EmbeddingCache, SentenceTransformerEncoder
from issuescout.retrieval.rerank import CrossEncoderReranker
from issuescout.settings import get_settings
from issuescout.storage.qdrant import make_client

OUTPUT = Path("eval/calibration.json")


def main() -> int:
    settings = get_settings()
    config = CONFIGS["A5"]
    encoder = SentenceTransformerEncoder.from_settings(settings)
    reranker = CrossEncoderReranker.from_settings(settings)
    cache = EmbeddingCache(settings.state_dir / "embeddings")

    instances = calibration_instances()
    prepared = [p for p in prepare_split("dev", settings, instances) if p.gold_files_present]
    print(f"calibration set: {len(prepared)} instances", flush=True)
    repos = {p.instance.repo for p in prepared}
    result = run_config(
        prepared,
        settings,
        config=config,
        split="calibration",
        client=make_client(settings),
        encoder=encoder,
        cache=cache,
        reranker=reranker,
        history_for=benchmark_history(settings, encoder, cache, repos),
    )
    outcomes = [
        Outcome(i.confidence_signal or 0.0, i.gold_file_rank == 1) for i in result.instances
    ]
    calibration = fit(outcomes)
    summary = summarise(outcomes, calibration)
    cv_precision, cv_support = cross_validated_high(outcomes)
    run_id = log_run(result, settings, model_id=encoder.model_id, reranker_id=reranker.model_id)

    record = {
        "conf_high": calibration.conf_high,
        "conf_medium": calibration.conf_medium,
        "summary": summary,
        "cross_validated_high_precision": cv_precision,
        "cross_validated_high_support": cv_support,
        "metrics": result.metrics,
        "mlflow_run": run_id,
        "embedding_model": encoder.model_id,
        "reranker": reranker.model_id,
        "outcomes": [
            {"instance_id": i.instance_id, "signal": o.signal, "correct": o.correct}
            for i, o in zip(result.instances, outcomes, strict=True)
        ],
    }
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in record.items() if k != "outcomes"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
