-- 仅调整内置 v1 试算模板及其模拟绑定。不改写历史报价、订单或保单。
BEGIN;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS incident_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS rag_ingestion_manifest (
    product_id BIGINT PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    content_hash CHAR(64) NOT NULL,
    parent_counts JSONB NOT NULL CHECK (jsonb_typeof(parent_counts) = 'object'),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

UPDATE product_pricing_schemas
SET schema_json = jsonb_set(schema_json, '{plan_options,0}', '{"value":"standard","label":"标准责任"}'::jsonb),
    schema_hash = NULL, schema_version = '2026-12-15.v2'
WHERE id = '40000000-0000-0000-0000-000000000001' AND product_id = 2
  AND schema_version = '2026-06-09.v1' AND schema_json #>> '{plan_options,0,value}' = 'basic';

UPDATE product_pricing_schemas
SET schema_json = jsonb_set(
        jsonb_set(schema_json, '{plan_options,0}', '{"value":"standard","label":"标准计划"}'::jsonb),
        '{fields,2,options}', '[{"value":"1","label":"1类"},{"value":"2","label":"2类"},{"value":"3","label":"3类"}]'::jsonb),
    schema_hash = NULL, schema_version = '2026-12-15.v2'
WHERE id = '40000000-0000-0000-0000-000000000003' AND product_id = 10
  AND schema_version = '2026-06-09.v1' AND schema_json #>> '{plan_options,0,value}' = 'basic'
  AND schema_json #>> '{fields,2,key}' = 'insured.occupation_class';

UPDATE product_pricing_bindings b
SET mock_config = jsonb_set(b.mock_config, '{base_premium_by_plan}',
        ((b.mock_config->'base_premium_by_plan') - 'basic') ||
        jsonb_build_object('standard', b.mock_config #> '{base_premium_by_plan,basic}'))
        || CASE WHEN b.product_id = 10 THEN '{"occupation_factor":{"1":1.0,"2":1.0,"3":1.0}}'::jsonb ELSE '{}'::jsonb END,
    updated_at = CURRENT_TIMESTAMP
FROM product_pricing_schemas s
WHERE b.pricing_schema_id = s.id AND s.schema_version = '2026-12-15.v2'
  AND b.id IN ('42000000-0000-0000-0000-000000000001', '42000000-0000-0000-0000-000000000003')
  AND b.mock_config #> '{base_premium_by_plan,basic}' IS NOT NULL
  AND b.mock_config #> '{base_premium_by_plan,standard}' IS NULL;
COMMIT;
