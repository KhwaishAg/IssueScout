"""P2.8: the CI quality gate (FR-EVL-12, TC-22)."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from issuescout import cli
from issuescout.evaluation.gate import (
    MANIFEST,
    GateError,
    GateResult,
    index_key,
    load_manifest,
    passes,
    score,
)
from issuescout.settings import Settings

SETTINGS = Settings(_env_file=None)


def test_a_drop_of_more_than_two_points_fails() -> None:
    assert passes(0.913, 0.913)
    assert passes(0.95, 0.913)
    assert passes(0.893, 0.913)  # exactly two points is allowed
    assert not passes(0.892, 0.913)
    assert not passes(0.863, 0.913)  # TC-22: five points below


def test_score_averages_recall_and_names_the_misses() -> None:
    issues = [
        {"instance_id": "a", "gold_files": ["x.py"]},
        {"instance_id": "b", "gold_files": ["y.py", "z.py"]},
    ]
    recall, misses = score(issues, lambda issue: ["x.py", "y.py"])
    assert recall == 0.75
    assert misses == ("b",)


@pytest.mark.parametrize(("recall", "code"), [(0.913, 0), (0.863, 3)])
def test_tc22_the_command_exits_with_3_when_quality_drops(
    monkeypatch: pytest.MonkeyPatch, recall: float, code: int
) -> None:
    def fake_run(*args: Any, **kwargs: Any) -> GateResult:
        return GateResult(recall, kwargs["baseline"], 23, ())

    monkeypatch.setattr(cli, "run_gate", fake_run)
    monkeypatch.setattr(cli, "read_baseline", lambda: 0.913)
    monkeypatch.setattr(cli, "make_client", lambda settings: None)
    monkeypatch.setattr(cli, "make_encoder", lambda settings: None)
    monkeypatch.setattr(cli, "make_reranker", lambda settings: None)
    result = CliRunner().invoke(cli.app, ["gate"])
    assert result.exit_code == code


def test_the_cache_key_follows_indexing_settings_only() -> None:
    key = index_key(SETTINGS)
    assert key == index_key(SETTINGS)
    assert key != index_key(SETTINGS.model_copy(update={"chunk_max_tokens": 123}))
    # A search setting is what the gate tests, so it must not force a rebuild.
    assert key == index_key(SETTINGS.model_copy(update={"rerank_depth": 5}))


def test_a_stale_or_missing_bundle_is_an_error_not_a_pass(tmp_path: Path) -> None:
    with pytest.raises(GateError, match="no usable bundle"):
        load_manifest(tmp_path, SETTINGS)
    (tmp_path / MANIFEST).write_text(json.dumps({"index_key": "old", "issues": []}))
    with pytest.raises(GateError, match="different indexing code"):
        load_manifest(tmp_path, SETTINGS)
