-- Preserve historical chunks. Only a newly ingested, verified revision is published.
-- Run against the application database after the existing business/agent schemas.
BEGIN;

CREATE TABLE IF NOT EXISTS clause_revisions (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL,
    clause_name VARCHAR(300) NOT NULL,
    source_sha256 VARCHAR(64) NOT NULL,
    content_sha256 VARCHAR(64) NOT NULL,
    parent_count INTEGER NOT NULL,
    child_count INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE products
    ADD COLUMN IF NOT EXISTS active_clause_revision_id UUID;
ALTER TABLE parent_chunks
    ADD COLUMN IF NOT EXISTS revision_id UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_clause_revisions_id_product'
          AND conrelid = 'clause_revisions'::regclass
    ) THEN
        ALTER TABLE clause_revisions
            ADD CONSTRAINT uq_clause_revisions_id_product UNIQUE (id, product_id);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_clause_revision_counts'
          AND conrelid = 'clause_revisions'::regclass
    ) THEN
        ALTER TABLE clause_revisions
            ADD CONSTRAINT chk_clause_revision_counts
                CHECK (parent_count > 0 AND child_count > 0);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_clause_revisions_product'
          AND conrelid = 'clause_revisions'::regclass
    ) THEN
        ALTER TABLE clause_revisions
            ADD CONSTRAINT fk_clause_revisions_product
                FOREIGN KEY (product_id) REFERENCES products(id);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_products_active_clause_revision'
          AND conrelid = 'products'::regclass
    ) THEN
        ALTER TABLE products
            ADD CONSTRAINT fk_products_active_clause_revision
                FOREIGN KEY (active_clause_revision_id, id)
                REFERENCES clause_revisions(id, product_id);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_parent_chunks_revision_product'
          AND conrelid = 'parent_chunks'::regclass
    ) THEN
        ALTER TABLE parent_chunks
            ADD CONSTRAINT fk_parent_chunks_revision_product
                FOREIGN KEY (revision_id, product_id)
                REFERENCES clause_revisions(id, product_id);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_clause_revisions_product_created
    ON clause_revisions(product_id, created_at DESC, id);
CREATE INDEX IF NOT EXISTS idx_parent_chunks_product_revision
    ON parent_chunks(product_id, revision_id, id);
CREATE INDEX IF NOT EXISTS idx_products_active_clause_revision
    ON products(active_clause_revision_id, id)
    WHERE active_clause_revision_id IS NOT NULL;

COMMENT ON TABLE clause_revisions IS '条款导入的不可变修订快照；由产品活动指针决定是否发布';
COMMENT ON COLUMN clause_revisions.product_id IS '所属保险产品；复合外键禁止跨产品发布或关联父块';
COMMENT ON COLUMN clause_revisions.clause_name IS '本次导入的条款文件名';
COMMENT ON COLUMN clause_revisions.source_sha256 IS '本次导入源 PDF 字节的 SHA-256';
COMMENT ON COLUMN clause_revisions.content_sha256 IS '本次整理后 Markdown 正文的 SHA-256';
COMMENT ON COLUMN clause_revisions.parent_count IS '该修订预期父块数量，必须大于零';
COMMENT ON COLUMN clause_revisions.child_count IS '该修订预期子向量数量，必须大于零';
COMMENT ON COLUMN products.active_clause_revision_id IS '当前已发布条款修订；NULL 表示没有可检索的已核验修订';
COMMENT ON COLUMN parent_chunks.revision_id IS '所属条款修订；NULL 仅保留迁移前未核验历史块，不参与当前检索';

-- Deliberately do not backfill a revision, set an active pointer, or delete rows.
COMMIT;
