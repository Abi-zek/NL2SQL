"""Tests for configuration, model profiles, and upstream MetadataCatalog helpers."""

from nl2sql.config import (
    MODEL_PROFILES,
    EmbeddingBackend,
    ModelProfileName,
    NL2SQLSettings,
)
from nl2sql.contracts.pipeline import SQLExplanation
from nl2sql.contracts.upstream import Dialect
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.providers.openai_compatible import OpenAICompatibleEmbeddingProvider
from tests.fixtures.sample_context import make_sample_catalog


def test_model_profiles_include_all_candidate_slms() -> None:
    expected = {
        ModelProfileName.PHI_4_MINI,
        ModelProfileName.GEMMA_3_4B,
        ModelProfileName.LLAMA_3_2_3B,
        ModelProfileName.GRANITE_3_3_2B,
        ModelProfileName.CUSTOM,
    }
    assert expected.issubset(set(MODEL_PROFILES.keys()))


def test_settings_resolve_default_and_override_model_id() -> None:
    default_settings = NL2SQLSettings(
        _env_file=None,
        model_profile=ModelProfileName.PHI_4_MINI,
        llm_model_id="",
    )
    assert default_settings.resolved_model_id() == "microsoft/Phi-4-mini-instruct"
    assert default_settings.resolved_runtime_model_id() == "phi4-mini:3.8b-q4_K_M"

    custom_settings = NL2SQLSettings(
        _env_file=None,
        model_profile=ModelProfileName.GEMMA_3_4B,
        llm_model_id="gemma-3-4b-it-q4_k_m",
    )
    assert custom_settings.resolved_model_id() == "gemma-3-4b-it-q4_k_m"
    assert custom_settings.resolved_runtime_model_id() == "gemma-3-4b-it-q4_k_m"

def test_factory_respects_embedding_backend_and_llm_runtime_settings() -> None:
    settings = NL2SQLSettings(
        _env_file=None,
        model_profile=ModelProfileName.LLAMA_3_2_3B,
        llm_base_url="http://localhost:11434/v1",
        llm_context_length=4096,
        embedding_backend=EmbeddingBackend.OPENAI_COMPATIBLE,
        embedding_dimensions=768,
    )
    llm = create_llm_provider(settings)
    embedder = create_embedding_provider(settings)
    assert llm.model_id == "llama3.2:3b"
    assert isinstance(embedder, OpenAICompatibleEmbeddingProvider)
    assert embedder.dimensions == 768

def test_sql_explanation_coerces_string_fields_to_lists() -> None:
    exp = SQLExplanation(
        summary="Test",
        tables_used="public.accounts",
        join_logic=None,
        filters_applied="a.status = 'Active'",
        assumptions="Active accounts only.",
    )
    assert exp.tables_used == ["public.accounts"]
    assert exp.join_logic == []
    assert exp.filters_applied == ["a.status = 'Active'"]
    assert exp.assumptions == ["Active accounts only."]


def test_metadata_catalog_lookup_handles_qualified_and_unique_bare_names() -> None:
    catalog = make_sample_catalog()
    assert catalog.dialect == Dialect.POSTGRESQL
    lookup = catalog.table_lookup()
    assert "public.fact_sales" in lookup
    assert "fact_sales" in lookup
    col_map = catalog.column_names_by_table()
    assert "net_sales_amount" in col_map["public.fact_sales"]
