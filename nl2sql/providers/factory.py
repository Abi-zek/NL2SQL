"""Factory helpers to instantiate configured model-agnostic providers."""

from __future__ import annotations

from nl2sql.config import EmbeddingBackend, NL2SQLSettings
from nl2sql.providers.base import EmbeddingProvider, LLMProvider
from nl2sql.providers.local_embedding import SentenceTransformerEmbeddingProvider
from nl2sql.providers.openai_compatible import (
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleLLMProvider,
)


def create_llm_provider(settings: NL2SQLSettings) -> LLMProvider:
    """Create the configured LLMProvider from NL2SQLSettings."""
    profile = settings.active_profile()
    return OpenAICompatibleLLMProvider(
        base_url=settings.llm_base_url,
        model_id=settings.resolved_runtime_model_id(),
        profile_name=profile.profile_name.value,
        api_key=settings.llm_api_key,
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_tokens,
        context_length=settings.llm_context_length,
        timeout_seconds=settings.llm_timeout_seconds,
        supports_json_mode=profile.supports_json_mode,
        supports_system_role=profile.supports_system_role,
        use_ollama_native_api=settings.use_ollama_native_api,
    )


def create_embedding_provider(settings: NL2SQLSettings) -> EmbeddingProvider:
    """Create the configured EmbeddingProvider from NL2SQLSettings."""
    if settings.embedding_backend == EmbeddingBackend.LOCAL:
        return SentenceTransformerEmbeddingProvider(
            model_id=settings.embedding_model_id,
            prefix_mode=settings.embedding_prefix_mode,
            device=settings.embedding_device,
            batch_size=settings.embedding_batch_size,
            cache_dir=settings.model_cache_dir,
            expected_dimensions=settings.embedding_dimensions,
        )

    return OpenAICompatibleEmbeddingProvider(
        base_url=settings.embedding_base_url,
        model_id=settings.embedding_model_id,
        dimensions=settings.embedding_dimensions,
        prefix_mode=settings.embedding_prefix_mode,
        api_key=settings.embedding_api_key,
    )
