"""Core NL2SQL pipeline orchestration: ambiguity detection, SQLGlot verification, and generation."""

from nl2sql.pipeline.ambiguity import AmbiguityDetector
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.pipeline.sql_verifier import SQLGlotVerifier

__all__ = [
    "AmbiguityDetector",
    "NL2SQLPipeline",
    "SQLGlotVerifier",
]
