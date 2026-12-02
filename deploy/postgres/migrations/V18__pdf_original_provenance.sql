-- Preserve legacy rows and active pointers; only complete PDF provenance is trusted.
-- Run after V17. No OCR, model output, page number or hash is inferred here.
BEGIN;

ALTER TABLE clause_revisions
    ADD COLUMN IF NOT EXISTS provenance_version VARCHAR(30),
    ADD COLUMN IF NOT EXISTS extractor_version VARCHAR(60),
    ADD COLUMN IF NOT EXISTS page_count INTEGER;

ALTER TABLE parent_chunks
    ADD COLUMN IF NOT EXISTS source_sha256 VARCHAR(64),
    ADD COLUMN IF NOT EXISTS page_number INTEGER,
    ADD COLUMN IF NOT EXISTS page_text_sha256 VARCHAR(64),
    ADD COLUMN IF NOT EXISTS provenance_version VARCHAR(30),
    ADD COLUMN IF NOT EXISTS extractor_version VARCHAR(60);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_clause_revision_pdf_provenance'
          AND conrelid = 'clause_revisions'::regclass
    ) THEN
        ALTER TABLE clause_revisions
            ADD CONSTRAINT chk_clause_revision_pdf_provenance CHECK (
                (provenance_version IS NULL AND extractor_version IS NULL AND page_count IS NULL)
                OR (
                    provenance_version IS NOT NULL AND extractor_version IS NOT NULL AND page_count IS NOT NULL
                    AND provenance_version = 'pdf_text_v1' AND extractor_version = 'pypdf:7.0.1'
                    AND page_count > 0 AND parent_count = page_count
                    AND source_sha256 ~ '^[0-9a-f]{64}$' AND content_sha256 ~ '^[0-9a-f]{64}$'
                )
            );
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_parent_chunk_pdf_provenance'
          AND conrelid = 'parent_chunks'::regclass
    ) THEN
        ALTER TABLE parent_chunks
            ADD CONSTRAINT chk_parent_chunk_pdf_provenance CHECK (
                (source_sha256 IS NULL AND page_number IS NULL AND page_text_sha256 IS NULL
                    AND provenance_version IS NULL AND extractor_version IS NULL)
                OR (
                    source_sha256 IS NOT NULL AND page_number IS NOT NULL AND page_text_sha256 IS NOT NULL
                    AND provenance_version IS NOT NULL AND extractor_version IS NOT NULL AND revision_id IS NOT NULL
                    AND provenance_version = 'pdf_text_v1' AND extractor_version = 'pypdf:7.0.1'
                    AND page_number > 0 AND length(content) > 0
                    AND source_sha256 ~ '^[0-9a-f]{64}$' AND page_text_sha256 ~ '^[0-9a-f]{64}$'
                )
            );
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_parent_chunks_revision_page'
          AND conrelid = 'parent_chunks'::regclass
    ) THEN
        ALTER TABLE parent_chunks
            ADD CONSTRAINT uq_parent_chunks_revision_page UNIQUE (revision_id, page_number);
    END IF;
END $$;

COMMENT ON COLUMN clause_revisions.provenance_version IS '原文溯源协议；NULL 保留历史修订但不作为当前证据';
COMMENT ON COLUMN clause_revisions.extractor_version IS '原始 PDF 文本提取器及固定版本';
COMMENT ON COLUMN clause_revisions.page_count IS '包含封面和目录的 PDF 物理页数；新协议父块数必须与之相等';
COMMENT ON COLUMN clause_revisions.content_sha256 IS '新协议为按物理页号排序的(number,page_text_sha256)紧凑JSON清单SHA-256；历史值保留原含义';
COMMENT ON COLUMN parent_chunks.source_sha256 IS '该完整物理页所属原始 PDF 字节 SHA-256';
COMMENT ON COLUMN parent_chunks.page_number IS '从1开始的 PDF 物理页号，包含封面和目录，不读取印刷页脚';
COMMENT ON COLUMN parent_chunks.page_text_sha256 IS '未经规范化或模型改写的content UTF-8字节SHA-256';
COMMENT ON COLUMN parent_chunks.provenance_version IS '原文溯源协议；全部新增字段为NULL时仅保留历史块';
COMMENT ON COLUMN parent_chunks.extractor_version IS '该页原始文本提取器及固定版本';
COMMENT ON COLUMN parent_chunks.content IS '新协议为完整单物理页提取原文，原样保留；历史内容不变';
COMMENT ON COLUMN parent_chunks.section_path IS '显示用定位信息；新协议为物理页定位，不作为原文内容';

-- Deliberately no legacy backfill, pointer changes, content rewriting or deletion.
COMMIT;
