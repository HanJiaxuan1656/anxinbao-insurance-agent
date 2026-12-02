CREATE TABLE IF NOT EXISTS chat_threads (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL,
    title VARCHAR(200) NOT NULL DEFAULT '新会话',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_chat_threads_user_updated
    ON chat_threads(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS clause_revisions (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL,
    clause_name VARCHAR(300) NOT NULL,
    source_sha256 VARCHAR(64) NOT NULL,
    content_sha256 VARCHAR(64) NOT NULL,
    provenance_version VARCHAR(30),
    extractor_version VARCHAR(60),
    page_count INTEGER,
    parent_count INTEGER NOT NULL,
    child_count INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE products
    ADD COLUMN IF NOT EXISTS active_clause_revision_id UUID;

ALTER TABLE clause_revisions
    ADD COLUMN IF NOT EXISTS provenance_version VARCHAR(30),
    ADD COLUMN IF NOT EXISTS extractor_version VARCHAR(60),
    ADD COLUMN IF NOT EXISTS page_count INTEGER;

CREATE TABLE IF NOT EXISTS parent_chunks (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL,
    revision_id UUID,
    clause_name VARCHAR(300) NOT NULL,
    section_path TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    content TEXT NOT NULL,
    source_sha256 VARCHAR(64),
    page_number INTEGER,
    page_text_sha256 VARCHAR(64),
    provenance_version VARCHAR(30),
    extractor_version VARCHAR(60),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE parent_chunks
    ADD COLUMN IF NOT EXISTS revision_id UUID,
    ADD COLUMN IF NOT EXISTS source_sha256 VARCHAR(64),
    ADD COLUMN IF NOT EXISTS page_number INTEGER,
    ADD COLUMN IF NOT EXISTS page_text_sha256 VARCHAR(64),
    ADD COLUMN IF NOT EXISTS provenance_version VARCHAR(30),
    ADD COLUMN IF NOT EXISTS extractor_version VARCHAR(60);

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

CREATE INDEX IF NOT EXISTS idx_parent_chunks_product
    ON parent_chunks(product_id);
CREATE INDEX IF NOT EXISTS idx_clause_revisions_product_created
    ON clause_revisions(product_id, created_at DESC, id);
CREATE INDEX IF NOT EXISTS idx_parent_chunks_product_revision
    ON parent_chunks(product_id, revision_id, id);
CREATE INDEX IF NOT EXISTS idx_products_active_clause_revision
    ON products(active_clause_revision_id, id)
    WHERE active_clause_revision_id IS NOT NULL;

COMMENT ON TABLE chat_threads IS '用户与智能客服的会话元数据，消息正文由 LangGraph Checkpointer 保存';
COMMENT ON COLUMN chat_threads.id IS '会话主键，同时作为 LangGraph thread_id';
COMMENT ON COLUMN chat_threads.user_id IS 'JWT 中解析出的业务用户主键';
COMMENT ON COLUMN chat_threads.title IS '会话列表展示标题';
COMMENT ON COLUMN chat_threads.created_at IS '会话创建时间';
COMMENT ON COLUMN chat_threads.updated_at IS '最后一次对话或修改标题的时间';

COMMENT ON TABLE clause_revisions IS '条款导入的不可变修订快照；由产品活动指针决定是否发布';
COMMENT ON COLUMN clause_revisions.product_id IS '所属保险产品；复合外键禁止跨产品发布或关联父块';
COMMENT ON COLUMN clause_revisions.clause_name IS '本次导入的条款文件名';
COMMENT ON COLUMN clause_revisions.source_sha256 IS '本次导入源 PDF 字节的 SHA-256';
COMMENT ON COLUMN clause_revisions.content_sha256 IS '新协议为按物理页号排序的(number,page_text_sha256)紧凑JSON清单SHA-256；历史值保留原含义';
COMMENT ON COLUMN clause_revisions.provenance_version IS '原文溯源协议；NULL 保留历史修订但不作为当前证据';
COMMENT ON COLUMN clause_revisions.extractor_version IS '原始 PDF 文本提取器及固定版本';
COMMENT ON COLUMN clause_revisions.page_count IS '包含封面和目录的 PDF 物理页数；新协议父块数必须与之相等';
COMMENT ON COLUMN clause_revisions.parent_count IS '该修订预期父块数量，必须大于零';
COMMENT ON COLUMN clause_revisions.child_count IS '该修订预期子向量数量，必须大于零';
COMMENT ON COLUMN products.active_clause_revision_id IS '当前已发布条款修订；NULL 表示没有可检索的已核验修订';

COMMENT ON TABLE parent_chunks IS '用于完整上下文和引用展示的父知识块';
COMMENT ON COLUMN parent_chunks.id IS '父块主键';
COMMENT ON COLUMN parent_chunks.product_id IS '关联的保险产品主键';
COMMENT ON COLUMN parent_chunks.revision_id IS '所属条款修订；NULL 仅保留迁移前未核验历史块，不参与当前检索';
COMMENT ON COLUMN parent_chunks.clause_name IS '条款文件名，包含 .pdf 后缀';
COMMENT ON COLUMN parent_chunks.section_path IS '显示用定位信息；新协议为物理页定位，不作为原文内容';
COMMENT ON COLUMN parent_chunks.content IS '新协议为完整单物理页提取原文，原样保留；历史内容不变';
COMMENT ON COLUMN parent_chunks.source_sha256 IS '该完整物理页所属原始 PDF 字节 SHA-256';
COMMENT ON COLUMN parent_chunks.page_number IS '从1开始的 PDF 物理页号，包含封面和目录，不读取印刷页脚';
COMMENT ON COLUMN parent_chunks.page_text_sha256 IS '未经规范化或模型改写的content UTF-8字节SHA-256';
COMMENT ON COLUMN parent_chunks.provenance_version IS '原文溯源协议；全部新增字段为NULL时仅保留历史块';
COMMENT ON COLUMN parent_chunks.extractor_version IS '该页原始文本提取器及固定版本';
COMMENT ON COLUMN parent_chunks.created_at IS '创建时间';
