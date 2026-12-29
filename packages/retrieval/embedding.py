"""Turn text into vectors with a small model that runs on this machine. No text leaves it."""

import logging
from collections.abc import Sequence
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

log = logging.getLogger(__name__)
DIMENSIONS = 384


class Embedder(Protocol):
    name: str

    def passages(self, texts: Sequence[str]) -> list[list[float]]: ...

    def query(self, text: str) -> list[float]: ...


class LocalEmbedder:
    """BAAI/bge-small-en-v1.5 (MIT licence, 65 MB), downloaded once and then used offline."""

    name = "BAAI/bge-small-en-v1.5"

    def __init__(self, directory: Path) -> None:
        self._directory, self._model, self._lock = directory, None, Lock()

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding  # slow to import, so only when needed
                from loguru import logger

                logger.disable("fastembed")  # it reports a model that is not downloaded yet as an error

                options = {"model_name": self.name, "cache_dir": str(self._directory)}
                try:
                    self._model = TextEmbedding(**options, local_files_only=True)
                except Exception:
                    log.info("downloading %s to %s", self.name, self._directory)
                    self._model = TextEmbedding(**options)
            return self._model

    def passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [v.tolist() for v in self._load().embed(list(texts), batch_size=64)] if texts else []

    def query(self, text: str) -> list[float]:
        return next(iter(self._load().query_embed(text))).tolist()
