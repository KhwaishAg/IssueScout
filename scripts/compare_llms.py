"""Compare language models for the written part of a comment (P3.9).

Usage: python scripts/compare_llms.py MODEL [MODEL ...]   (models served by Ollama)

Each case is an issue about this repository with three real code excerpts. For each model it
records: how often a valid answer came back, how many sentences survived verification, how
often the right file got a reason, and how long it took. Results go to MLflow.
"""

import statistics
import sys
import time
from pathlib import Path

import mlflow

from issuescout.generation.generator import CodeItem, generate
from issuescout.generation.llm import ChatModel, Provider
from issuescout.settings import get_settings

ROOT = Path(__file__).parents[1] / "src" / "issuescout"
PATIENCE = 120  # seconds; long enough to measure a slow model

# (issue, [(file, a line that starts the excerpt), ...]); the first file is the right one.
CASES = [
    (
        "Webhook redelivery is processed twice. GitHub retries a delivery and we queue the "
        "same job again.",
        [
            ("api/app.py", "def signature_is_valid"),
            ("workers/queue.py", "def make_celery"),
            ("github/auth.py", "def app_jwt"),
        ],
    ),
    (
        "The private key from the environment cannot be parsed when it contains literal "
        "backslash-n characters.",
        [
            ("github/auth.py", "def private_key_pem"),
            ("github/client.py", "class GitHubError"),
            ("storage/mongo.py", "def make_database"),
        ],
    ),
    (
        "A file with several weak matches ranks above a file with one very strong match.",
        [
            ("retrieval/aggregate.py", "def aggregate_files"),
            ("retrieval/confidence.py", "def signal"),
            ("retrieval/history.py", "def file_history"),
        ],
    ),
    (
        "The bot stays silent on issues where the first result is obviously right. Is the "
        "confidence label too strict?",
        [
            ("retrieval/confidence.py", "def label"),
            ("retrieval/pipeline.py", "def locate"),
            ("workers/config.py", "class RepoConfig"),
        ],
    ),
    (
        "Closed issues opened by bots are being stored in the history index.",
        [
            ("github/history.py", "def parse_issue"),
            ("workers/history.py", "def history_add"),
            ("workers/jobs.py", "class JobType"),
        ],
    ),
]


def excerpt(path: str, marker: str) -> CodeItem:
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(marker))
    body = lines[start : start + 30]
    return CodeItem(path, marker.split()[-1], start + 1, start + len(body), "\n".join(body))


def evaluate(model: str) -> dict[str, float]:
    settings = get_settings()
    llm = ChatModel(
        [Provider(settings.ollama_url, model, extra={"reasoning_effort": "none"})],
        settings.llm_max_output_tokens,
    )
    generate(llm, "warm up", [excerpt(*CASES[0][1][0])], [], 600)  # load the model
    seconds, answered, kept, removed, right = [], 0, 0, 0, 0
    for issue, refs in CASES:
        code = [excerpt(*ref) for ref in refs]
        started = time.perf_counter()
        result = generate(llm, issue, code, [], PATIENCE)
        seconds.append(time.perf_counter() - started)
        if result is None:
            print(f"  {model}: no usable answer ({seconds[-1]:.0f}s)", flush=True)
            continue
        answered += 1
        kept += len(result.reasons) + len(result.starting_point)
        removed += result.removed
        right += code[0].path in result.reasons
        print(f"  {model} ({seconds[-1]:.0f}s): {' '.join(result.starting_point)}", flush=True)
    return {
        "answered": answered / len(CASES),
        "sentences_kept": kept / max(kept + removed, 1),
        "right_file_explained": right / len(CASES),
        "median_seconds": statistics.median(seconds),
        "within_timeout": sum(s <= settings.llm_timeout_seconds for s in seconds) / len(CASES),
    }


def main() -> None:
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment("generator-comparison")
    for model in sys.argv[1:]:
        metrics = evaluate(model)
        with mlflow.start_run(run_name=model):
            mlflow.log_params(
                {
                    "model": model,
                    "cases": len(CASES),
                    "temperature": 0,
                    "max_tokens": settings.llm_max_output_tokens,
                    "timeout_seconds": settings.llm_timeout_seconds,
                }
            )
            mlflow.log_metrics(metrics)
        print(model, {k: round(v, 2) for k, v in metrics.items()}, flush=True)


if __name__ == "__main__":
    main()
