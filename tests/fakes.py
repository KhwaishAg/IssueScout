"""Stand-ins for the models, so tests need no downloads."""

import hashlib
from collections.abc import Sequence

import numpy as np

from issuescout.indexing.dense import Vector

DIM = 16


class FakeEncoder:
    """Hash-based unit vectors: identical text gives identical vectors."""

    model_id = "fake-hash@1"

    def __init__(self) -> None:
        self.encoded: list[str] = []
        self.fail_after: int | None = None  # raise once this many texts have been encoded

    def encode(self, texts: Sequence[str]) -> list[Vector]:
        if self.fail_after is not None and len(self.encoded) + len(texts) > self.fail_after:
            raise RuntimeError("encoder crashed")
        self.encoded.extend(texts)
        out: list[Vector] = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()[:DIM]
            raw = np.array([(b - 127.5) / 127.5 for b in digest], dtype=np.float32)
            out.append(raw / np.linalg.norm(raw))
        return out


class FakeReranker:
    """Scores a text by how many query words it contains."""

    model_id = "fake-overlap@1"

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        words = {w.lower() for w in query.split() if len(w) > 3}
        return [float(sum(w in t.lower() for w in words)) - 1.0 for t in texts]
