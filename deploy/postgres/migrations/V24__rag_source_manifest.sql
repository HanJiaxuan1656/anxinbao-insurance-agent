-- 不从旧输出摘要推断输入版本。首次 --if-empty 核对/构建后再记录输入摘要。
ALTER TABLE rag_ingestion_manifest ADD COLUMN IF NOT EXISTS input_hash CHAR(64);

COMMENT ON COLUMN rag_ingestion_manifest.input_hash IS
    '原条款、处理版本及配置的摘要；为空的旧清单需重建一次后才能在解析前跳过';
