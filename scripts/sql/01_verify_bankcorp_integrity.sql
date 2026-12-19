-- Read-only integrity verification queries for bankcorp and nl2sql_app.
-- Safe to run anytime; performs SELECT only.

SELECT table_schema, table_name
FROM information_schema.tables
WHERE table_schema = 'public'
ORDER BY table_name;

SELECT s.sequencename, s.last_value, t.relname AS owned_by_table, a.attname AS owned_by_col
FROM pg_sequences s
LEFT JOIN pg_class sc ON sc.relname = s.sequencename AND sc.relnamespace = 'public'::regnamespace
LEFT JOIN pg_depend d ON d.objid = sc.oid AND d.deptype = 'a'
LEFT JOIN pg_class t ON t.oid = d.refobjid
LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
WHERE s.schemaname = 'public'
ORDER BY s.sequencename;

SELECT extname, extversion FROM pg_extension ORDER BY extname;

SELECT 'metadata_snapshots' AS table_name, count(*) AS row_count FROM metadata_snapshots
UNION ALL SELECT 'catalog_databases', count(*) FROM catalog_databases
UNION ALL SELECT 'catalog_schemas', count(*) FROM catalog_schemas
UNION ALL SELECT 'catalog_tables', count(*) FROM catalog_tables
UNION ALL SELECT 'catalog_columns', count(*) FROM catalog_columns
UNION ALL SELECT 'catalog_relationships', count(*) FROM catalog_relationships
UNION ALL SELECT 'semantic_table_metadata', count(*) FROM semantic_table_metadata
UNION ALL SELECT 'semantic_column_metadata', count(*) FROM semantic_column_metadata
UNION ALL SELECT 'semantic_terms', count(*) FROM semantic_terms
UNION ALL SELECT 'semantic_metrics', count(*) FROM semantic_metrics
UNION ALL SELECT 'semantic_approved_joins', count(*) FROM semantic_approved_joins
UNION ALL SELECT 'semantic_version_history', count(*) FROM semantic_version_history
UNION ALL SELECT 'semantic_embeddings', count(*) FROM semantic_embeddings;
