"""Local SentenceTransformers embedding provider (independent of any LLM runtime)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import numpy as np

from nl2sql.config import EmbeddingPrefixMode
from nl2sql.providers.base import EmbeddingProvider


def _l2_normalize_batch(vectors: np.ndarray) -> list[list[float]]:
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    safe_norms = np.where(norms > 0.0, norms, 1.0)
    normalized = arr / safe_norms
    return normalized.tolist()


class SentenceTransformerEmbeddingProvider(EmbeddingProvider):
    """Real local embedding provider backed by `sentence-transformers` (e.g. intfloat/e5-small-v2)."""

    def __init__(
        self,
        *,
        model_id: str = "intfloat/e5-small-v2",
        prefix_mode: EmbeddingPrefixMode = EmbeddingPrefixMode.E5,
        device: str = "cpu",
        batch_size: int = 32,
        cache_dir: str | None = ".models/hf_cache",
        expected_dimensions: int | None = None,
        local_files_only: bool = False,
    ) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "SentenceTransformerEmbeddingProvider requires optional dependencies. "
                "Install with `pip install .[local-embeddings]`."
            ) from exc

        resolved_device = self._resolve_device(device)
        resolved_cache = str(Path(cache_dir).resolve()) if cache_dir else None
        if resolved_cache:
            Path(resolved_cache).mkdir(parents=True, exist_ok=True)

        self._model_id = model_id
        self._prefix_mode = prefix_mode
        self._device = resolved_device
        self._batch_size = batch_size
        self._cache_dir = resolved_cache
        self._model: Any = self._load_model(
            SentenceTransformer,
            model_id=model_id,
            device=resolved_device,
            cache_dir=resolved_cache,
            local_files_only=local_files_only,
        )

        get_dim = getattr(self._model, "get_embedding_dimension", None) or getattr(
            self._model, "get_sentence_embedding_dimension"
        )
        actual_dim = get_dim()
        if actual_dim is None:
            raise ValueError(f"Could not determine embedding dimensions for '{model_id}'.")
        if expected_dimensions is not None and int(actual_dim) != expected_dimensions:
            raise ValueError(
                f"Embedding model '{model_id}' produces {actual_dim} dimensions, "
                f"but {expected_dimensions} was configured."
            )
        self._dimensions = int(actual_dim)

    @staticmethod
    def _load_model(
        cls: Any,
        *,
        model_id: str,
        device: str,
        cache_dir: str | None,
        local_files_only: bool,
    ) -> Any:
        if local_files_only:
            return cls(
                model_id,
                device=device,
                cache_folder=cache_dir,
                local_files_only=True,
            )
        # Try already-cached local weights first to avoid multi-minute HuggingFace Hub network timeouts.
        if cache_dir and Path(cache_dir).exists():
            try:
                return cls(
                    model_id,
                    device=device,
                    cache_folder=cache_dir,
                    local_files_only=True,
                )
            except Exception:
                pass
        try:
            return cls(
                model_id,
                device=device,
                cache_folder=cache_dir,
                local_files_only=False,
            )
        except Exception:
            return cls(
                model_id,
                device=device,
                cache_folder=cache_dir,
                local_files_only=True,
            )

    @staticmethod
    def _resolve_device(device: str) -> str:
        normalized = device.strip().lower()
        if normalized != "auto":
            return normalized
        try:
            import torch

            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            return "cpu"

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def device(self) -> str:
        return self._device

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def cache_dir(self) -> str | None:
        return self._cache_dir

    def _apply_prefix(self, text: str, *, is_query: bool) -> str:
        if self._prefix_mode == EmbeddingPrefixMode.E5:
            prefix = "query: " if is_query else "passage: "
            return f"{prefix}{text}"
        if self._prefix_mode == EmbeddingPrefixMode.NOMIC:
            prefix = "search_query: " if is_query else "search_document: "
            return f"{prefix}{text}"
        return text

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        prefixed = [self._apply_prefix(t, is_query=False) for t in texts]
        raw = self._model.encode(
            prefixed,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        vectors = _l2_normalize_batch(raw)
        if vectors and len(vectors[0]) != self._dimensions:
            raise ValueError(
                f"Expected {self._dimensions} dimensions, got {len(vectors[0])}."
            )
        return vectors

    def embed_query(self, text: str) -> list[float]:
        prefixed = self._apply_prefix(text, is_query=True)
        raw = self._model.encode(
            [prefixed],
            batch_size=1,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        vectors = _l2_normalize_batch(raw)
        if not vectors or len(vectors[0]) != self._dimensions:
            raise ValueError(f"Expected {self._dimensions} dimensions from query embedding.")
        return vectors[0]
