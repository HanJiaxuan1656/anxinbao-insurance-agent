-- 只使用本连接临时表，验证升级保留旧清单并且不伪造输入版本。
\set ON_ERROR_STOP on
SET search_path = pg_temp;
CREATE TEMP TABLE rag_ingestion_manifest (
    product_id bigint PRIMARY KEY, content_hash char(64) NOT NULL,
    parent_counts jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO rag_ingestion_manifest (product_id, content_hash, parent_counts)
VALUES (1, repeat('a', 64), '{"00000000-0000-0000-0000-000000000001":2}');
CREATE TEMP TABLE original_manifest AS SELECT * FROM rag_ingestion_manifest;
\ir ../migrations/V24__rag_source_manifest.sql
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM rag_ingestion_manifest AS m JOIN original_manifest AS o USING (product_id)
        WHERE m.input_hash IS NOT NULL
           OR (m.content_hash, m.parent_counts, m.updated_at) IS DISTINCT FROM
              (o.content_hash, o.parent_counts, o.updated_at)
    ) THEN RAISE EXCEPTION 'Upgrade changed legacy content or invented an input version'; END IF;
END $$;
UPDATE rag_ingestion_manifest SET input_hash = repeat('b', 64);
CREATE TEMP TABLE migrated_manifest AS SELECT * FROM rag_ingestion_manifest;
\ir ../migrations/V24__rag_source_manifest.sql
DO $$ BEGIN
    IF EXISTS (
        (TABLE rag_ingestion_manifest EXCEPT TABLE migrated_manifest)
        UNION ALL (TABLE migrated_manifest EXCEPT TABLE rag_ingestion_manifest)
    ) THEN RAISE EXCEPTION 'Replay changed a current manifest'; END IF;
END $$;
