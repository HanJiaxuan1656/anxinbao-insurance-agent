ALTER TABLE rag_ingestion_manifest ADD COLUMN IF NOT EXISTS previous_manifest JSONB;
