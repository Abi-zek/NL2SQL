"""CLI for standardized semantic layer bootstrapping and application.

Usage:
  python scripts/semantic_manager.py bootstrap --connection conn-nabfid --out data/nabfid_semantic_spec.json [--use-llm]
  python scripts/semantic_manager.py apply --connection conn-nabfid --spec data/nabfid_semantic_spec.json
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nl2sql.clients import MetadataServiceClient
from nl2sql.config import NL2SQLSettings
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.semantic import SemanticBootstrapper, SemanticSpec, apply_spec_to_postgres

_CONN_DB_MAP = {
    "conn-bankcorp": {
        "target": "postgresql://postgres:postgres@localhost:5432/bankcorp",
        "catalog": "postgresql://postgres:postgres@localhost:5432/bankcorp_catalog",
        "semantic": "postgresql://postgres:postgres@localhost:5432/bankcorp_semantic",
    },
    "conn-nabfid": {
        "target": "postgresql://postgres:postgres@localhost:5432/NaBFID",
        "catalog": "postgresql://postgres:postgres@localhost:5432/nabfid_catalog",
        "semantic": "postgresql://postgres:postgres@localhost:5432/nabfid_semantic",
    },
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage standardized NL2SQL semantic specs.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    b_p = sub.add_parser("bootstrap", help="Generate a standardized SemanticSpec JSON from catalog + DB profiling.")
    b_p.add_argument("--connection", required=True, choices=sorted(_CONN_DB_MAP))
    b_p.add_argument("--out", required=True)
    b_p.add_argument("--approve", action="store_true", help="Mark generated entries as APPROVED instead of DRAFT.")
    b_p.add_argument("--use-llm", action="store_true", help="Enrich descriptions and synonyms using configured LLM.")

    a_p = sub.add_parser("apply", help="Apply a SemanticSpec JSON to *_semantic Postgres and update embeddings.")
    a_p.add_argument("--connection", required=True, choices=sorted(_CONN_DB_MAP))
    a_p.add_argument("--spec", required=True)
    a_p.add_argument("--skip-embeddings", action="store_true")

    args = parser.parse_args()
    cfg = NL2SQLSettings(_env_file=str(ROOT / ".env"))
    db_cfg = _CONN_DB_MAP[args.connection]

    if args.cmd == "bootstrap":
        client = MetadataServiceClient(cfg.metadata_service_url, internal_token=cfg.metadata_service_token)
        catalog = client.fetch_metadata_catalog(connection_id=args.connection)
        llm = create_llm_provider(cfg) if args.use_llm else None
        spec = SemanticBootstrapper(llm_provider=llm).bootstrap(
            catalog,
            target_dsn=db_cfg["target"],
            approval_status="APPROVED" if args.approve else "DRAFT",
            use_llm=args.use_llm,
        )
        spec.save_json(args.out)
        print(f"Wrote {len(spec.tables)} tables, {sum(len(t.columns) for t in spec.tables)} columns, {len(spec.metrics)} metrics to {args.out}")
        return 0

    if args.cmd == "apply":
        spec = SemanticSpec.load_json(args.spec)
        embedder = None if args.skip_embeddings else create_embedding_provider(cfg)
        counts = apply_spec_to_postgres(
            spec,
            catalog_dsn=db_cfg["catalog"],
            semantic_dsn=db_cfg["semantic"],
            embedding_provider=embedder,
        )
        print(f"Applied semantic spec for {args.connection}: {counts}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
