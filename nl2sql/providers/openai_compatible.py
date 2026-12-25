"""OpenAI-compatible HTTP providers for vLLM, llama.cpp server, Ollama, and hosted APIs."""

from __future__ import annotations

import logging
import time
from typing import Any
import httpx
import numpy as np

from nl2sql.config import EmbeddingPrefixMode
from nl2sql.providers.base import (
    ChatMessage,
    EmbeddingProvider,
    LLMProvider,
    LLMRateLimitError,
    LLMResponse,
)

logger = logging.getLogger(__name__)


def _l2_normalize(vector: list[float]) -> list[float]:
    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm == 0.0:
        return arr.tolist()
    return (arr / norm).tolist()


class OpenAICompatibleLLMProvider(LLMProvider):
    """Calls any `/v1/chat/completions` endpoint (llama.cpp, vLLM, Ollama, API)."""

    def __init__(
        self,
        *,
        base_url: str,
        model_id: str,
        profile_name: str = "custom",
        api_key: str = "not-needed-for-local",
        temperature: float = 0.0,
        max_tokens: int = 1024,
        context_length: int | None = None,
        timeout_seconds: float = 60.0,
        supports_json_mode: bool = True,
        supports_system_role: bool = True,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model_id = model_id
        self._profile_name = profile_name
        self._api_key = api_key
        self._default_temperature = temperature
        self._default_max_tokens = max_tokens
        self._context_length = context_length
        self._supports_json_mode = supports_json_mode
        self._supports_system_role = supports_system_role
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds)

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def profile_name(self) -> str:
        return self._profile_name

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def _prepare_messages(self, messages: list[ChatMessage]) -> list[dict[str, str]]:
        if self._supports_system_role:
            return [{"role": m.role, "content": m.content} for m in messages]

        system_parts = [m.content for m in messages if m.role == "system"]
        non_system = [{"role": m.role, "content": m.content} for m in messages if m.role != "system"]
        if system_parts and non_system:
            prefix = "\n\n".join(system_parts)
            non_system[0]["content"] = f"{prefix}\n\n{non_system[0]['content']}"
        elif system_parts:
            non_system = [{"role": "user", "content": "\n\n".join(system_parts)}]
        return non_system

    def generate(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self._model_id,
            "messages": self._prepare_messages(messages),
            "temperature": self._default_temperature if temperature is None else temperature,
            "max_tokens": self._default_max_tokens if max_tokens is None else max_tokens,
        }
        if json_mode and self._supports_json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {"Authorization": f"Bearer {self._api_key}"}
        url = f"{self._base_url}/chat/completions"

        start = time.perf_counter()
        resp = self._client.post(url, json=payload, headers=headers)
        if resp.status_code == 400 and "response_format" in payload:
            # Some local llama.cpp/vLLM model templates reject response_format; retry cleanly without it.
            payload.pop("response_format", None)
            resp = self._client.post(url, json=payload, headers=headers)
        if resp.status_code == 429:
            raise LLMRateLimitError(
                "LLM provider rate limit reached. Please retry later.",
                retry_after=resp.headers.get("Retry-After"),
            )
        resp.raise_for_status()
        latency_ms = (time.perf_counter() - start) * 1000.0

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"LLM endpoint returned no choices: {data}")
        message = choices[0].get("message") or {}
        content = message.get("content", "")
        usage = data.get("usage") or {}

        logger.warning(
            "LLM response metadata: model=%s finish_reason=%s "
            "content_type=%s content_length=%s refusal_present=%s "
            "reasoning_present=%s prompt_tokens=%s completion_tokens=%s",
            data.get("model", self._model_id),
            choices[0].get("finish_reason"),
            type(content).__name__,
            len(content) if isinstance(content, str) else None,
            bool(message.get("refusal")),
            bool(message.get("reasoning") or message.get("reasoning_content")),
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )
        return LLMResponse(
            content=content,
            model_id=data.get("model", self._model_id),
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            latency_ms=round(latency_ms, 2),
        )


class OpenAICompatibleEmbeddingProvider(EmbeddingProvider):
    """Calls any `/v1/embeddings` endpoint with Nomic/E5 prefix adaptation."""

    def __init__(
        self,
        *,
        base_url: str,
        model_id: str,
        dimensions: int = 768,
        prefix_mode: EmbeddingPrefixMode = EmbeddingPrefixMode.NOMIC,
        api_key: str = "not-needed-for-local",
        timeout_seconds: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model_id = model_id
        self._dimensions = dimensions
        self._prefix_mode = prefix_mode
        self._api_key = api_key
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds)

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def _apply_prefix(self, text: str, *, is_query: bool) -> str:
        if self._prefix_mode == EmbeddingPrefixMode.NOMIC:
            prefix = "search_query: " if is_query else "search_document: "
            return f"{prefix}{text}"
        if self._prefix_mode == EmbeddingPrefixMode.E5:
            prefix = "query: " if is_query else "passage: "
            return f"{prefix}{text}"
        return text

    def _embed_batch(self, inputs: list[str]) -> list[list[float]]:
        if not inputs:
            return []
        url = f"{self._base_url}/embeddings"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        payload = {"model": self._model_id, "input": inputs}
        resp = self._client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        rows = sorted(data.get("data", []), key=lambda item: item.get("index", 0))
        return [_l2_normalize(row["embedding"]) for row in rows]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        prefixed = [self._apply_prefix(t, is_query=False) for t in texts]
        return self._embed_batch(prefixed)

    def embed_query(self, text: str) -> list[float]:
        prefixed = self._apply_prefix(text, is_query=True)
        vectors = self._embed_batch([prefixed])
        if not vectors:
            raise ValueError("Embedding endpoint returned empty vector list.")
        return vectors[0]
