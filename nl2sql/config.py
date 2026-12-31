"""Configuration and model-agnostic profile registry for the NL2SQL pipeline."""

from __future__ import annotations

from enum import Enum
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from nl2sql.contracts.upstream import Dialect


class ModelProfileName(str, Enum):
    """Supported baseline SLM profiles plus custom OpenAI-compatible override."""

    PHI_4_MINI = "phi-4-mini-instruct"
    GEMMA_3_4B = "gemma-3-4b-it"
    LLAMA_3_2_3B = "llama-3.2-3b-instruct"
    GRANITE_3_3_2B = "granite-3.3-2b-instruct"
    CUSTOM = "custom"


class EmbeddingBackend(str, Enum):
    """Embedding execution backend."""

    LOCAL = "local"
    OPENAI_COMPATIBLE = "openai_compatible"


class EmbeddingPrefixMode(str, Enum):
    """Query/document prefix conventions for embedding models."""

    NONE = "none"
    NOMIC = "nomic"
    E5 = "e5"


class VectorStoreBackend(str, Enum):
    """Vector retrieval backend."""

    MEMORY = "memory"
    PGVECTOR = "pgvector"


class ModelProfile(BaseModel):
    """Capabilities and defaults for an LLM/SLM serving profile."""

    profile_name: ModelProfileName
    default_model_id: str
    local_runtime_tag: str = ""
    context_window: int
    recommended_context_length: int = 4096
    supports_json_mode: bool = True
    supports_system_role: bool = True
    recommended_temperature: float = 0.0
    prompt_notes: str = ""


MODEL_PROFILES: dict[ModelProfileName, ModelProfile] = {
    ModelProfileName.PHI_4_MINI: ModelProfile(
        profile_name=ModelProfileName.PHI_4_MINI,
        default_model_id="microsoft/Phi-4-mini-instruct",
        local_runtime_tag="phi4-mini:3.8b-q4_K_M",
        context_window=128_000,
        recommended_context_length=4096,
        supports_json_mode=True,
        supports_system_role=True,
        recommended_temperature=0.0,
        prompt_notes="Default PoC candidate: Q4_K_M (~2.3 GB) fits 4 GB VRAM at 4K context.",
    ),
    ModelProfileName.GEMMA_3_4B: ModelProfile(
        profile_name=ModelProfileName.GEMMA_3_4B,
        default_model_id="google/gemma-3-4b-it",
        local_runtime_tag="gemma3:4b",
        context_window=128_000,
        recommended_context_length=4096,
        supports_json_mode=True,
        supports_system_role=True,
        recommended_temperature=0.0,
        prompt_notes="Runner-up candidate: strong instruction following and clarification quality.",
    ),
    ModelProfileName.LLAMA_3_2_3B: ModelProfile(
        profile_name=ModelProfileName.LLAMA_3_2_3B,
        default_model_id="meta-llama/Llama-3.2-3B-Instruct",
        local_runtime_tag="llama3.2:3b",
        context_window=128_000,
        recommended_context_length=4096,
        supports_json_mode=True,
        supports_system_role=True,
        recommended_temperature=0.0,
        prompt_notes="Broad llama.cpp/Ollama/vLLM quantization and tool-use ecosystem support.",
    ),
    ModelProfileName.GRANITE_3_3_2B: ModelProfile(
        profile_name=ModelProfileName.GRANITE_3_3_2B,
        default_model_id="ibm-granite/granite-3.3-2b-instruct",
        local_runtime_tag="granite3.3:2b",
        context_window=128_000,
        recommended_context_length=4096,
        supports_json_mode=True,
        supports_system_role=True,
        recommended_temperature=0.0,
        prompt_notes="Lightest memory footprint; suitable for constrained CPU/VRAM benchmarks.",
    ),
    ModelProfileName.CUSTOM: ModelProfile(
        profile_name=ModelProfileName.CUSTOM,
        default_model_id="custom-model",
        local_runtime_tag="custom-model",
        context_window=32_768,
        recommended_context_length=4096,
        supports_json_mode=True,
        supports_system_role=True,
        recommended_temperature=0.0,
        prompt_notes="Custom OpenAI-compatible model endpoint.",
    ),
}


class NL2SQLSettings(BaseSettings):
    """Runtime settings loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="NL2SQL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    model_profile: ModelProfileName = ModelProfileName.PHI_4_MINI
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model_id: str = ""
    llm_context_length: int = Field(default=4096, ge=512, le=131072)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_max_tokens: int = Field(default=1024, ge=64, le=16384)
    llm_timeout_seconds: float = Field(default=120.0, gt=0.0)
    session_ttl_seconds: int = Field(default=14400, ge=300, le=86400)
    oidc_issuer_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = "http://localhost:8000/api/v1/auth/oidc/callback"
    oidc_frontend_url: str = "http://localhost:5173"
    oidc_mfa_amr_values: set[str] = Field(default_factory=lambda: {"mfa", "otp", "hwk"})

    embedding_backend: EmbeddingBackend = EmbeddingBackend.LOCAL
    embedding_base_url: str = "http://localhost:8001/v1"
    embedding_api_key: str = "not-needed-for-local"
    embedding_model_id: str = "intfloat/e5-small-v2"
    embedding_prefix_mode: EmbeddingPrefixMode = EmbeddingPrefixMode.E5
    embedding_dimensions: int = Field(default=384, ge=64, le=4096)
    embedding_device: str = "cpu"
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    model_cache_dir: str = ".models/hf_cache"

    vector_store_backend: VectorStoreBackend = VectorStoreBackend.MEMORY
    pgvector_dsn: str = ""

    max_correction_retries: int = Field(default=2, ge=0, le=5)
    retrieval_top_k: int = Field(default=6, ge=1, le=50)
    ambiguity_confidence_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    default_dialect: Dialect = Dialect.POSTGRESQL

    # Enterprise service integration & execution controls (env-only secrets)
    environment: str = "development"
    dev_mfa_simulation_enabled: bool = False
    require_persistence: bool = False
    app_db_dsn: str = ""
    jwt_secret: str = ""
    metadata_service_url: str = "http://localhost:8080"
    metadata_service_token: str = ""
    approval_signing_secret: str = ""
    approval_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    max_execution_rows: int = Field(default=1000, ge=1, le=50000)
    max_execution_joins: int = Field(default=6, ge=0, le=20)
    max_execution_subquery_depth: int = Field(default=3, ge=1, le=10)
    execution_timeout_ms: int = Field(default=15000, ge=1000, le=120000)

    # Layer 1 NL->SQL query cache controls
    query_cache_enabled: bool = True
    query_cache_semantic_enabled: bool = True
    query_cache_semantic_threshold: float = Field(default=0.95, ge=0.5, le=1.0)
    query_cache_ttl_seconds: int = Field(default=86400, ge=60, le=2592000)
    query_cache_prompt_version: str = "v1"

    def active_profile(self) -> ModelProfile:
        """Return the active ModelProfile metadata."""
        return MODEL_PROFILES[self.model_profile]

    def resolved_model_id(self) -> str:
        """Return explicit llm_model_id if provided, else the active profile default."""
        explicit = self.llm_model_id.strip()
        if explicit:
            return explicit
        return self.active_profile().default_model_id

    def resolved_runtime_model_id(self) -> str:
        """Return explicit llm_model_id, or local_runtime_tag for localhost Ollama endpoints."""
        explicit = self.llm_model_id.strip()
        if explicit:
            return explicit
        profile = self.active_profile()
        if ":11434" in self.llm_base_url and profile.local_runtime_tag:
            return profile.local_runtime_tag
        return profile.default_model_id
