"""Past issues for the benchmark, from the full SWE-bench dataset (FR-EVL-06).

SWE-bench Lite is a sample of SWE-bench; the full dataset holds many more issues of the
same repositories with their fixes, so no GitHub calls are needed.

The dataset records when an issue was filed but not when it was closed. A date check
alone would admit an old issue that was still open. So each candidate must also pass a
test against git: its fix has to be present in the code at the instance's base commit.
"""

from collections.abc import Callable, Collection

from issuescout.evaluation.gitstore import RepoMirror
from issuescout.evaluation.prepare import mirror_for
from issuescout.evaluation.swebench import EvalInstance, gold_files_from_patch
from issuescout.indexing.dense import DenseEncoder, EmbeddingCache
from issuescout.retrieval.history import HistoryIndex, HistoryItem, file_history
from issuescout.settings import Settings

FULL_DATASET = "princeton-nlp/SWE-bench"


def load_history(repos: Collection[str]) -> list[HistoryItem]:
    """Every SWE-bench issue (dev and test splits) of the given repositories."""
    from datasets import load_dataset  # type: ignore[import-untyped]

    items: list[HistoryItem] = []
    for split in ("dev", "test"):
        for r in load_dataset(FULL_DATASET, split=split):
            if r["repo"] in repos:
                items.append(
                    HistoryItem(
                        item_id=r["instance_id"],
                        repo=r["repo"],
                        created_at=r["created_at"],
                        text=r["problem_statement"],
                        files=tuple(gold_files_from_patch(r["patch"])),
                        patch=r["patch"],
                    )
                )
    return items


def merged_before(mirror: RepoMirror, base_commit: str) -> Callable[[HistoryItem], bool]:
    """A check that an item's fix is already part of ``base_commit``."""

    def accept(item: HistoryItem) -> bool:
        return mirror.contains_patch(base_commit, item.patch)

    return accept


def benchmark_history(
    settings: Settings,
    encoder: DenseEncoder,
    cache: EmbeddingCache | None,
    repos: Collection[str],
) -> Callable[[EvalInstance], dict[str, float]]:
    """A function giving each instance its history score per file, with no leakage."""
    index = HistoryIndex(load_history(repos), encoder, cache)

    def history_for(inst: EvalInstance) -> dict[str, float]:
        neighbours = index.similar(
            inst.problem_statement,
            repo=inst.repo,
            before=inst.created_at,
            exclude_id=inst.instance_id,
            floor=settings.history_similarity_floor,
            top_k=settings.history_top_k,
            accept=merged_before(mirror_for(inst.repo, settings), inst.base_commit),
        )
        return file_history(neighbours)

    return history_for
