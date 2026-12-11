"""A repository's own settings (SRS 8.7), with the defaults used when it sets nothing."""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ValidationError


class RepoConfig(BaseModel):
    enabled: bool = True
    auto_comment: bool = True  # False: reply only to /issuescout locate
    min_confidence: Literal["high", "medium", "low"] = "medium"
    max_files: int = 5
    include_tests: bool = False
    answer_mentions: bool = True
    exclude_paths: list[str] = []
    exclude_labels: list[str] = []


def repo_config(stored: Mapping[str, Any]) -> RepoConfig:
    """The stored settings, or all defaults if they are invalid (FR-CFG-03)."""
    try:
        return RepoConfig.model_validate(dict(stored))
    except ValidationError:
        return RepoConfig()
