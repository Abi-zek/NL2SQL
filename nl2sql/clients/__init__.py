"""HTTP clients and contract mappers for external enterprise NL2SQL services."""

from nl2sql.clients.metadata_client import (
    CatalogMapper,
    MetadataServiceClient,
    is_internal_app_table,
)

__all__ = [
    "CatalogMapper",
    "MetadataServiceClient",
    "is_internal_app_table",
]
