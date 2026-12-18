"""Model-agnostic LLM and embedding provider abstractions."""

from nl2sql.providers.base import ChatMessage, EmbeddingProvider, LLMProvider, LLMResponse, extract_json_payload
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.providers.local_embedding import SentenceTransformerEmbeddingProvider
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.providers.openai_compatible import (
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleLLMProvider,
)

__all__ = [
    "ChatMessage",
    "EmbeddingProvider",
    "HashEmbeddingProvider",
    "LLMProvider",
    "LLMResponse",
    "MockLLMProvider",
    "OpenAICompatibleEmbeddingProvider",
    "OpenAICompatibleLLMProvider",
    "SentenceTransformerEmbeddingProvider",
    "create_embedding_provider",
    "create_llm_provider",
    "extract_json_payload",
]
