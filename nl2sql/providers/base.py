"""Base interfaces for model-agnostic LLM and embedding providers."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Literal, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T", bound=BaseModel)


class LLMRateLimitError(RuntimeError):
    """Raised when an LLM provider rejects a request due to rate limiting."""

    def __init__(self, message: str, *, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.DOTALL | re.IGNORECASE)


class ChatMessage(BaseModel):
    """Role-tagged chat message passed to any LLM provider."""

    role: Literal["system", "user", "assistant"]
    content: str


class LLMResponse(BaseModel):
    """Normalized LLM generation response with usage and timing metadata."""

    content: str
    model_id: str
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)


def extract_json_payload(raw_text: str) -> str:
    """Extract a JSON object/array from raw model text, stripping optional markdown fences."""
    text = raw_text.strip()
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        return fence_match.group(1).strip()

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        return text[first_brace : last_brace + 1]
    return text


class LLMProvider(ABC):
    """Provider-independent interface for SLM/LLM serving backends."""

    @property
    @abstractmethod
    def model_id(self) -> str:
        """Return the active model identifier."""

    @property
    @abstractmethod
    def profile_name(self) -> str:
        """Return the logical profile name (e.g., phi-4-mini-instruct)."""

    @abstractmethod
    def generate(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Generate a raw text response for the given chat messages."""

    def generate_structured(
        self,
        messages: list[ChatMessage],
        schema: type[T],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> tuple[T, LLMResponse]:
        """Generate and validate a structured Pydantic model response."""
        response = self.generate(
            messages,
            json_mode=True,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        payload = extract_json_payload(response.content)
        parsed = json.loads(payload)
        return schema.model_validate(parsed), response


class EmbeddingProvider(ABC):
    """Provider-independent interface for text embeddings (Nomic Embed, E5, etc.)."""

    @property
    @abstractmethod
    def model_id(self) -> str:
        """Return the active embedding model identifier."""

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """Return embedding vector dimensionality."""

    @abstractmethod
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed one or more indexed documents/chunks."""

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        """Embed a single retrieval query."""
