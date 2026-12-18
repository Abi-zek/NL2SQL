"""Deterministic mock LLM and embedding providers for offline development and testing."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
import numpy as np

from nl2sql.providers.base import ChatMessage, EmbeddingProvider, LLMProvider, LLMResponse

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class HashEmbeddingProvider(EmbeddingProvider):
    """Lightweight deterministic embedding provider using hashed token & trigram projections."""

    def __init__(self, dimensions: int = 256, model_id: str = "mock-hash-embed-v1") -> None:
        self._dimensions = dimensions
        self._model_id = model_id

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _encode(self, text: str) -> list[float]:
        vec = np.zeros(self._dimensions, dtype=np.float32)
        tokens = _TOKEN_RE.findall(text.lower())
        features: list[str] = list(tokens)
        for token in tokens:
            if "_" in token:
                features.extend(part for part in token.split("_") if part)
            if len(token) >= 3:
                features.extend(token[i : i + 3] for i in range(len(token) - 2))

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        return vec.tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._encode(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._encode(text)


class MockLLMProvider(LLMProvider):
    """Deterministic LLM stub supporting queued responses or a custom callback."""

    def __init__(
        self,
        *,
        responses: list[str] | None = None,
        responder: Callable[[list[ChatMessage], int], str] | None = None,
        model_id: str = "mock/phi-4-mini-instruct",
        profile_name: str = "phi-4-mini-instruct",
    ) -> None:
        if responses is None and responder is None:
            raise ValueError("Provide either `responses` or `responder` to MockLLMProvider.")
        self._responses = list(responses or [])
        self._responder = responder
        self._model_id = model_id
        self._profile_name = profile_name
        self.calls: list[list[ChatMessage]] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def profile_name(self) -> str:
        return self._profile_name

    def generate(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        call_idx = len(self.calls)
        self.calls.append(messages)

        if self._responder is not None:
            content = self._responder(messages, call_idx)
        else:
            if call_idx >= len(self._responses):
                raise IndexError(f"MockLLMProvider exhausted {len(self._responses)} responses.")
            content = self._responses[call_idx]

        prompt_chars = sum(len(m.content) for m in messages)
        return LLMResponse(
            content=content,
            model_id=self._model_id,
            prompt_tokens=max(1, prompt_chars // 4),
            completion_tokens=max(1, len(content) // 4),
            latency_ms=1.0,
        )
