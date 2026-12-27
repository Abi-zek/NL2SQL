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
        use_ollama_native_api: bool = False,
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
        self._use_ollama_native_api = use_ollama_native_api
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

    def _generate_ollama_native(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool,
        temperature: float | None,
        max_tokens: int | None,
    ) -> LLMResponse:
        """Generate through Ollama /api/chat with explicit runtime options."""
        base_url = self._base_url
        if base_url.endswith("/v1"):
            base_url = base_url[:-3]

        url = f"{base_url}/api/chat"
        payload: dict[str, Any] = {
            "model": self._model_id,
            "messages": self._prepare_messages(messages),
            "stream": False,
            "think": False,
            "options": {
                "num_ctx": self._context_length or 4096,
                "num_predict": (
                    self._default_max_tokens if max_tokens is None else max_tokens
                ),
                "temperature": (
                    self._default_temperature if temperature is None else temperature
                ),
            },
        }

        if json_mode and self._supports_json_mode:
            payload["format"] = "json"

        start = time.perf_counter()
        resp: httpx.Response | None = None

        for attempt in range(3):
            try:
                resp = self._client.post(url, json=payload)
            except httpx.TimeoutException:
                if attempt == 2:
                    raise
                time.sleep(min(4.0, 0.75 * (2**attempt)))
                continue

            if resp.status_code in {429, 502, 503, 504} and attempt < 2:
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    if retry_after:
                        try:
                            if float(retry_after) > 15:
                                break
                        except ValueError:
                            pass
                time.sleep(1.0 * (2**attempt))
                continue
            break

        assert resp is not None

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After")
            suffix = f" (retry after {retry_after}s)" if retry_after else ""
            raise LLMRateLimitError(
                f"LLM provider rate limit reached{suffix}. Please retry later.",
                retry_after=retry_after,
            )

        resp.raise_for_status()
        data = resp.json()
        message = data.get("message") or {}
        content = message.get("content", "")

        if not isinstance(content, str) or not content.strip():
            raise ValueError(
                "Ollama returned an empty assistant message. "
                f"Response metadata: done_reason={data.get('done_reason')}, "
                f"thinking_present={bool(message.get('thinking'))}"
            )

        latency_ms = (time.perf_counter() - start) * 1000.0

        return LLMResponse(
            content=content,
            model_id=data.get("model", self._model_id),
            prompt_tokens=int(data.get("prompt_eval_count", 0)),
            completion_tokens=int(data.get("eval_count", 0)),
            latency_ms=round(latency_ms, 2),
        )

    def generate(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        if self._use_ollama_native_api:
            return self._generate_ollama_native(
                messages,
                json_mode=json_mode,
                temperature=temperature,
                max_tokens=max_tokens,
            )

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

        max_retries = 2
        start = time.perf_counter()
        resp: httpx.Response | None = None
        for attempt in range(max_retries + 1):
            try:
                resp = self._client.post(url, json=payload, headers=headers)
            except httpx.TimeoutException:
                if attempt >= max_retries:
                    raise
                time.sleep(min(4.0, 0.75 * (2**attempt)))
                continue

            if resp.status_code == 400 and "response_format" in payload:
                # Some local llama.cpp/vLLM model templates reject response_format; retry cleanly without it.
                payload.pop("response_format", None)
                resp = self._client.post(url, json=payload, headers=headers)

            if resp.status_code in {429, 502, 503, 504} and attempt < max_retries:
                retry_after_raw = (resp.headers.get("Retry-After") or "").strip()
                if retry_after_raw:
                    try:
                        retry_after_val = float(retry_after_raw)
                    except ValueError:
                        retry_after_val = None
                    if retry_after_val is not None and retry_after_val > 15.0:
                        break
                    delay = retry_after_val if retry_after_val is not None else 1.0 * (2**attempt)
                else:
                    delay = 1.0 * (2**attempt)
                time.sleep(max(0.25, min(15.0, delay)))
                continue
            break

        assert resp is not None
        if resp.status_code == 429:
            retry_after_hdr = resp.headers.get("Retry-After")
            suffix = f" (retry after {retry_after_hdr}s)" if retry_after_hdr else ""
            raise LLMRateLimitError(
                f"LLM provider rate limit reached{suffix}. Please retry later.",
                retry_after=retry_after_hdr,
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
