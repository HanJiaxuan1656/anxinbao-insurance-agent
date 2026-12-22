-- Initializes insurance_biz tables and demo data.
-- Extracted from the former Java business-service Flyway migrations.

-- ==== V1__baseline.sql ====
CREATE TABLE IF NOT EXISTS app_metadata (
    key VARCHAR(100) PRIMARY KEY,
    value TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO app_metadata(key, value)
VALUES ('schema', 'business-service-baseline')
ON CONFLICT (key) DO NOTHING;


-- ==== V2__core_schema.sql ====
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    username VARCHAR(80) NOT NULL UNIQUE,
    email VARCHAR(160) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    display_name VARCHAR(100),
    role VARCHAR(30) NOT NULL DEFAULT 'user',
    status VARCHAR(30) NOT NULL DEFAULT 'active',
    token_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_users_role CHECK (role IN ('user', 'agent', 'admin'))
);

CREATE TABLE IF NOT EXISTS products (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(200) NOT NULL,
    clause_name VARCHAR(300) NOT NULL,
    category VARCHAR(50) NOT NULL,
    insurer VARCHAR(120) NOT NULL,
    image_url TEXT,
    description TEXT,
    min_premium DECIMAL(14,2),
    max_premium DECIMAL(14,2),
    target_group VARCHAR(300),
    highlights TEXT[],
    status VARCHAR(30) NOT NULL DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_products_category CHECK (category IN ('medical', 'critical_illness', 'accident', 'life'))
);

CREATE TABLE IF NOT EXISTS rate_table_files (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL REFERENCES products(id),
    file_name VARCHAR(300) NOT NULL,
    file_path VARCHAR(500) NOT NULL,
    file_hash VARCHAR(64),
    parser_version VARCHAR(50),
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    validation_report JSONB,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    activated_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT chk_rate_table_files_status CHECK (status IN ('pending', 'parsed', 'validated', 'active', 'failed'))
);

CREATE TABLE IF NOT EXISTS rate_plans (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL REFERENCES products(id),
    plan_code VARCHAR(80) NOT NULL,
    plan_name VARCHAR(200) NOT NULL,
    rate_type VARCHAR(50) NOT NULL,
    currency VARCHAR(10) NOT NULL DEFAULT 'CNY',
    required_params JSONB NOT NULL DEFAULT '[]'::jsonb,
    optional_params JSONB NOT NULL DEFAULT '[]'::jsonb,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_rate_plans_product_code UNIQUE (product_id, plan_code),
    CONSTRAINT chk_rate_plans_status CHECK (status IN ('active', 'inactive')),
    CONSTRAINT chk_rate_plans_type CHECK (rate_type IN (
        'fixed_plan_premium',
        'age_band_plan_premium',
        'per_1000_sum_assured',
        'per_10000_sum_assured',
        'coverage_amount_matrix',
        'rider_rate'
    ))
);

CREATE TABLE IF NOT EXISTS rate_table_items (
    id UUID PRIMARY KEY,
    rate_file_id UUID REFERENCES rate_table_files(id),
    product_id BIGINT NOT NULL REFERENCES products(id),
    plan_code VARCHAR(80) NOT NULL,
    rate_type VARCHAR(50) NOT NULL,
    age_min INT,
    age_max INT,
    gender VARCHAR(20) NOT NULL DEFAULT 'all',
    occupation_class VARCHAR(20) NOT NULL DEFAULT 'all',
    social_security VARCHAR(20) NOT NULL DEFAULT 'all',
    payment_period VARCHAR(50),
    coverage_period VARCHAR(50),
    coverage_amount DECIMAL(14,2),
    deductible DECIMAL(14,2),
    dimensions JSONB NOT NULL DEFAULT '{}'::jsonb,
    rate_value DECIMAL(18,6),
    premium DECIMAL(14,2),
    source_page INT,
    source_table VARCHAR(200),
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_rate_table_items_status CHECK (status IN ('active', 'inactive')),
    CONSTRAINT chk_rate_table_items_gender CHECK (gender IN ('male', 'female', 'unisex', 'all')),
    CONSTRAINT chk_rate_table_items_social_security CHECK (social_security IN ('yes', 'no', 'all')),
    CONSTRAINT chk_rate_table_items_non_negative CHECK (
        (rate_value IS NULL OR rate_value >= 0)
        AND (premium IS NULL OR premium >= 0)
    )
);

CREATE TABLE IF NOT EXISTS premium_quotes (
    id UUID PRIMARY KEY,
    user_id BIGINT REFERENCES users(id),
    product_id BIGINT NOT NULL REFERENCES products(id),
    request_params JSONB NOT NULL,
    result JSONB NOT NULL,
    total_premium DECIMAL(14,2) NOT NULL,
    pricing_mode VARCHAR(30) NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_premium_quotes_pricing_mode CHECK (pricing_mode IN ('table', 'demo_formula'))
);

CREATE TABLE IF NOT EXISTS orders (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    thread_id UUID,
    order_number VARCHAR(40) NOT NULL UNIQUE,
    confirmation_id VARCHAR(60) UNIQUE,
    idempotency_key VARCHAR(160) UNIQUE,
    items JSONB NOT NULL,
    quote_ids UUID[] NOT NULL DEFAULT '{}',
    total_premium DECIMAL(14,2) NOT NULL,
    recommendation_snapshot JSONB,
    status VARCHAR(30) NOT NULL DEFAULT 'pending_payment',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_orders_status CHECK (status IN ('pending_payment', 'pending_policy', 'paid', 'completed', 'cancelled'))
);

CREATE TABLE IF NOT EXISTS claims (
    incident_at TIMESTAMPTZ,
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    product_id BIGINT REFERENCES products(id),
    claim_type VARCHAR(50) NOT NULL,
    requested_amount DECIMAL(14,2),
    approved_amount DECIMAL(14,2),
    legacy_amount DECIMAL(14,2),
    description TEXT,
    status VARCHAR(30) NOT NULL DEFAULT 'submitted',
    submitted_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_claims_type CHECK (claim_type IN ('medical', 'accident', 'critical_illness', 'life')),
    CONSTRAINT chk_claims_status CHECK (status IN ('submitted', 'reviewing', 'approved', 'rejected', 'paid'))
);

CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);
CREATE INDEX IF NOT EXISTS idx_products_status ON products(status);
CREATE INDEX IF NOT EXISTS idx_rate_items_lookup
    ON rate_table_items(product_id, plan_code, age_min, age_max, gender, payment_period, coverage_period, status);
CREATE INDEX IF NOT EXISTS idx_rate_items_dimensions ON rate_table_items USING GIN(dimensions);
CREATE INDEX IF NOT EXISTS idx_premium_quotes_user ON premium_quotes(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_idempotency ON orders(idempotency_key);
-- V21：一个单产品报价只能有一笔未取消订单，包含已经支付的订单。
CREATE UNIQUE INDEX IF NOT EXISTS uk_orders_active_quote
    ON orders (user_id, quote_ids)
    WHERE status <> 'cancelled' AND cardinality(quote_ids) = 1;
CREATE INDEX IF NOT EXISTS idx_claims_user ON claims(user_id);

-- ==== V3__seed_products.sql ====
-- id 1-12 对应 data/kb/ 下的真实条款 PDF；id 13-48 为演示扩展产品，
-- 其 clause_name 指向同目录的简化 Markdown 条款（导入时跳过 PDF 解析与整篇优化）。
-- id 13-24 为首批 12 款（四类各 3 款），id 25-48 为第二批 24 款，按真实市场供给分布：
-- 医疗险 9 款、意外险 7 款、重疾险 5 款、寿险 3 款。
INSERT INTO products (id, name, clause_name, category, insurer, image_url, description, min_premium, max_premium, target_group, highlights)
VALUES
(1, '达尔文宝贝计划12号', '信美相互星辰守护B款少儿重疾险条款.pdf', 'critical_illness', '信美人寿相互保险社', 'https://files.huizecdn.com/file3/M00/91/12/rBYA3Gi1gZ2AXBL7AAYFJxRhbPg411.png', '117种重疾+28种中症+45种轻症，少儿重疾保障灵活。', 285.30, 2501.83, '0-17周岁', ARRAY['117种重疾','少儿保障','可选投保人豁免']),
(2, '达尔文12号重大疾病保险', '复星联合优选K重疾险(达尔文12号)条款.pdf', 'critical_illness', '复星联合健康保险', 'https://files.huizecdn.com/file3/M00/90/E5/rBYA3Gi1BnWALIBtAAYFAsRjzwk030.png', '120种重疾+30种中症+45种轻症，可选多项责任。', 561.00, 4815.00, '28天-35周岁（1-4类职业）', ARRAY['120种重疾','中轻症保障','可选责任丰富']),
(3, '复星联合医联有盟重疾险', '复星联合医联有盟重疾险条款.pdf', 'critical_illness', '复星联合健康保险', 'https://files.huizecdn.com/file3/M00/95/DE/rBYA3GjL0m-AN888AAEX8uDe8d4708.png', '重疾保障产品，含主险及长期医疗附加保障。', 3185.00, 5111.00, '18-59周岁（1-4类职业）', ARRAY['重疾保障','可附加医疗']),
(4, '复星联合星相守2号长期医疗险（个人版）', '复星联合优选二号长期住院医疗险(星相守2号)条款.pdf', 'medical', '复星联合健康保险', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '免赔额灵活可选，保证续保20年特需，外购药不限清单。', 148.00, 3605.00, '1-55周岁（1-4类职业）', ARRAY['长期医疗','门急诊可选','家庭保障']),
(5, '复星联合星相守2号长期医疗险（转保版）', '复星联合优选二号长期住院医疗险(星相守2号)条款.pdf', 'medical', '复星联合健康保险', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '免赔额灵活可选，保证续保20年特需，外购药不限清单。', 180.00, 4409.00, '1-70周岁（1-4类职业）', ARRAY['转保场景','0免赔','特需医疗']),
(6, '众安尊享e生百万医疗险2026版', '众安尊享e生百万医疗险2026版条款.pdf', 'medical', '众安保险', 'https://files.huizecdn.com/file3/M00/B0/02/rBYA3GlTLeGAGS9sAAEwUtrU9VE280.png', '百万医疗险产品，覆盖住院、特殊门诊等医疗责任。', 255.00, 1420.00, '30天-70周岁（1-6类职业）', ARRAY['百万医疗','医疗保障','责任免除清晰']),
(7, '中英人寿福满佳C款（悦享版）', '中英人寿福满佳C款(悦享版)终身寿险分红型条款.pdf', 'life', '中英人寿', 'https://files.huizecdn.com/file3/M00/C1/9A/rBYA3GmJR8qAMR8dAAEJXoRqbAU476.png', '成长型分红险，更高预期收益。', 10000.00, NULL, '30天-57周岁（1-6类职业）', ARRAY['终身寿险','分红型','长期保障']),
(8, '太保福有余2025', '太平洋福有余2025终身寿险分红型条款.pdf', 'life', '太平洋人寿', 'https://files.huizecdn.com/file3/M00/AA/6B/rBYA3Gk34AKAZAQCAAEf3uIE2EQ251.png', '终身寿险分红型产品。', 5000.00, NULL, '5天-68周岁（1-6类职业）', ARRAY['终身寿险','分红型']),
(9, '新华人寿E增福优享版', '新华人寿E增福优享版终身寿险互联网条款.pdf', 'life', '新华人寿', 'https://files.huizecdn.com/file3/M00/8E/92/rBYA3GitLDaAPo2fAADxu5ximjs300.png', '互联网终身寿险产品。', 10000.00, NULL, '0-70周岁（1-6类职业）', ARRAY['终身寿险','互联网产品']),
(10, '太平洋小蜜蜂6号综合意外险', '太平洋小蜜蜂6号综合意外险条款.pdf', 'accident', '太平洋财险', 'https://files.huizecdn.com/file3/M00/97/98/rBYA3GjUtNOASrCtAAP85DM8wvE838.png', '综合意外险，含意外伤害及可选附加医疗、猝死责任。', 136.00, 298.00, '18-50周岁（1-3类职业）', ARRAY['综合意外','意外医疗','猝死附加']),
(11, '太平洋小蜜蜂6号玫瑰版综合意外险', '太平洋小蜜蜂6号综合意外险条款.pdf', 'accident', '太平洋财险', 'https://files.huizecdn.com/file3/M00/97/9A/rBYA3GjUuyyAHuBnAAQ7pqK0eTo763.png', '女性场景综合意外险，与标准版共享基础条款。', 169.00, 439.00, '18-50周岁（1-3类职业）', ARRAY['综合意外','女性场景','共享条款']),
(12, '人保小学童2号Pro学平险', '人保小学童2号Pro学平险学生幼儿意外伤害条款.pdf', 'accident', '中国人保财险', 'https://files.huizecdn.com/file3/M00/8A/2C/rBYA3Gia2NCAPoeMAAOJtnYK38s337.png', '学生幼儿综合保障，含意外、住院、重疾等附加责任。', 240.00, 335.00, '3-24周岁', ARRAY['学平险','意外保障','住院医疗','重疾附加']),
(13, '康护一生2026重大疾病保险', '安和人寿康护一生2026重大疾病保险条款.md', 'critical_illness', '安和人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/91/12/rBYA3Gi1gZ2AXBL7AAYFJxRhbPg411.png', '120种重疾+30种中症+45种轻症，等待期90天，终身保障。', 620.00, 5200.00, '28天-50周岁（1-4类职业）', ARRAY['120种重疾','中轻症保障','终身保障']),
(14, '少儿守护星3号少儿重疾险', '恒安人寿少儿守护星3号重疾险条款.md', 'critical_illness', '恒安人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/90/E5/rBYA3Gi1BnWALIBtAAYFAsRjzwk030.png', '18种少儿特定重疾额外给付100%保额，含投保人豁免，等待期60天。', 320.00, 2600.00, '28天-17周岁（1-2类职业）', ARRAY['少儿特疾额外赔','投保人豁免','保障至30周岁']),
(15, '臻享重疾多次给付计划', '瑞泰健康臻享重疾多次给付计划条款.md', 'critical_illness', '瑞泰健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/95/DE/rBYA3GjL0m-AN888AAEX8uDe8d4708.png', '125种重疾分6组最多给付3次，累计最高120万，等待期180天。', 1980.00, 8600.00, '18-55周岁（1-4类职业）', ARRAY['重疾分6组','最多给付3次','累计最高120万']),
(16, '安心百万医疗险2026（家庭版）', '安和财险安心百万医疗险2026家庭版条款.md', 'medical', '安和财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '家庭共享1万免赔额，一般医疗300万，保证续保20年。', 210.00, 1680.00, '30天-70周岁（1-6类职业）', ARRAY['家庭共享免赔额','保证续保20年','院外特药']),
(17, '悦享中高端住院医疗险', '恒安健康悦享中高端住院医疗险条款.md', 'medical', '恒安健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/B0/02/rBYA3GlTLeGAGS9sAAEwUtrU9VE280.png', '零免赔额，覆盖特需部与国际部，年度限额800万，支持直付。', 890.00, 6800.00, '30天-65周岁（1-4类职业）', ARRAY['零免赔额','特需国际部','直付服务']),
(18, '慢病无忧门急诊医疗险', '瑞泰财险慢病无忧门急诊医疗险条款.md', 'medical', '瑞泰财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '面向高血压、糖尿病等慢病人群，等待期仅15天，含门急诊与药品责任。', 168.00, 980.00, '18-70周岁（慢病人群）', ARRAY['慢病人群可投','等待期15天','门急诊保障']),
(19, '安和传世2026增额终身寿险', '安和人寿安和传世2026增额终身寿险条款.md', 'life', '安和人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/C1/9A/rBYA3GmJR8qAMR8dAAEJXoRqbAU476.png', '有效保额按年复利2.5%递增，支持减保取现与保单贷款。', 5000.00, NULL, '30天-60周岁（1-6类职业）', ARRAY['有效保额2.5%复利','可减保取现','终身寿险']),
(20, '恒安福寿定期寿险B款', '恒安人寿恒安福寿定期寿险B款条款.md', 'life', '恒安人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AA/6B/rBYA3Gk34AKAZAQCAAEf3uIE2EQ251.png', '定期寿险，最高100万保额，航空意外额外给付100%，疾病身故等待期90天。', 380.00, 3200.00, '18-60周岁（1-4类职业）', ARRAY['定期寿险','航空额外给付','最高100万']),
(21, '瑞泰年年盈年金保险（分红型）', '瑞泰人寿瑞泰年年盈年金保险分红型条款.md', 'life', '瑞泰人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8E/92/rBYA3GitLDaAPo2fAADxu5ximjs300.png', '第5个保单周年日起终身给付生存年金，可参与保单红利分配。', 10000.00, NULL, '30天-65周岁', ARRAY['第5年起领年金','分红型','终身领取']),
(22, '行者无忧综合意外险（尊享版）', '安和财险行者无忧综合意外险尊享版条款.md', 'accident', '安和财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/98/rBYA3GjUtNOASrCtAAP85DM8wvE838.png', '意外身故伤残100万，意外医疗0免赔100%赔付，含30万猝死责任。', 158.00, 398.00, '18-50周岁（1-3类职业）', ARRAY['意外医疗0免赔','猝死责任','住院津贴']),
(23, '银发守护老年意外险', '恒安财险银发守护老年意外险条款.md', 'accident', '恒安财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/9A/rBYA3GjUuyyAHuBnAAQ7pqK0eTo763.png', '50-80周岁可投，含意外骨折津贴与救护车费用，无需健康告知。', 128.00, 368.00, '50-80周岁', ARRAY['50-80周岁可投','骨折津贴','救护车费用']),
(24, '安心出行交通意外险', '瑞泰财险安心出行交通意外险条款.md', 'accident', '瑞泰财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8A/2C/rBYA3Gia2NCAPoeMAAOJtnYK38s337.png', '航空意外500万，轨道交通100万，可按单次行程投保。', 66.00, 198.00, '30天-75周岁', ARRAY['航空500万','交通场景专属','按次投保']),
(25, '安康保百万医疗险2027（免健告版）', '安和财险安康保百万医疗险2027免健告版条款.md', 'medical', '安和财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '无需健康告知，一般医疗300万，含院外特药与质子重离子责任。', 268.00, 1890.00, '30天-70周岁（1-6类职业）', ARRAY['免健康告知','一般医疗300万','院外特药']),
(26, '悦享尊享中高端医疗险（家庭版）', '恒安健康悦享尊享中高端医疗险家庭版条款.md', 'medical', '恒安健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/B0/02/rBYA3GlTLeGAGS9sAAEwUtrU9VE280.png', '零免赔额，覆盖特需部、国际部与私立医院，年度限额800万，支持直付。', 1280.00, 8600.00, '30天-65周岁（1-4类职业）', ARRAY['零免赔额','特需国际部','直付服务']),
(27, '三高无忧百万医疗险', '瑞泰财险三高无忧百万医疗险条款.md', 'medical', '瑞泰财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8E/92/rBYA3GitLDaAPo2fAADxu5ximjs300.png', '高血压、糖尿病、高血脂人群可投，等待期仅15天，含慢病门诊药品责任。', 328.00, 1680.00, '18-70周岁（三高人群）', ARRAY['三高可投','等待期15天','慢病门诊']),
(28, '安心门诊急诊医疗险2027', '安和财险安心门诊急诊医疗险2027条款.md', 'medical', '安和财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '门急诊费用可赔，等待期仅7天，年度限额2万元，含线上问诊药品费用。', 168.00, 780.00, '28天-60周岁（1-4类职业）', ARRAY['门急诊可赔','等待期7天','线上问诊']),
(29, '抗癌卫士防癌医疗保险', '恒安财险抗癌卫士防癌医疗保险条款.md', 'medical', '恒安财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/B0/02/rBYA3GlTLeGAGS9sAAEwUtrU9VE280.png', '专保恶性肿瘤，0免赔额，含CAR-T疗法与靶向药，三高人群可投。', 198.00, 1280.00, '28天-80周岁（1-6类职业）', ARRAY['防癌专属','零免赔额','CAR-T疗法']),
(30, '特药安心院外特药险', '瑞泰健康特药安心院外特药险条款.md', 'medical', '瑞泰健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8E/92/rBYA3GitLDaAPo2fAADxu5ximjs300.png', '覆盖120种院外特药，含CAR-T与靶向药，等待期30天，与医保衔接。', 88.00, 480.00, '30天-70周岁（1-6类职业）', ARRAY['120种特药','医保衔接','CAR-T用药']),
(31, '长护安心长期医疗险（20年续保）', '安和人寿长护安心长期医疗险20年续保条款.md', 'medical', '安和人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AC/B9/rBYA3GlFEUWAWcX8AAO1o6m75Qg526.png', '保证续保20年，一般医疗400万，等待期90天，含住院前后门急诊。', 458.00, 3600.00, '28天-55周岁（1-4类职业）', ARRAY['保证续保20年','一般医疗400万','长期保障']),
(32, '童心无忧少儿住院医疗险', '恒安人寿童心无忧少儿住院医疗险条款.md', 'medical', '恒安人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/B0/02/rBYA3GlTLeGAGS9sAAEwUtrU9VE280.png', '少儿专属，0免赔额，含住院津贴与疫苗异常反应责任，等待期30天。', 218.00, 980.00, '28天-17周岁（1-2类职业）', ARRAY['少儿专属','零免赔额','住院津贴']),
(33, '银发安康老年医疗险', '瑞泰人寿银发安康老年医疗险条款.md', 'medical', '瑞泰人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8E/92/rBYA3GitLDaAPo2fAADxu5ximjs300.png', '60-80周岁可投，免赔额2万元，等待期180天，含老年慢病管理。', 668.00, 4280.00, '60-80周岁（1-6类职业）', ARRAY['60-80岁可投','慢病管理','高龄可保']),
(34, '行者安心综合意外险（标准版）', '安和财险行者安心综合意外险标准版条款.md', 'accident', '安和财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/98/rBYA3GjUtNOASrCtAAP85DM8wvE838.png', '意外身故伤残50万，意外医疗2万且0免赔，含25万猝死责任。', 98.00, 268.00, '18-60周岁（1-3类职业）', ARRAY['意外医疗0免赔','猝死责任','住院津贴']),
(35, '福寿安康老年意外险', '恒安财险福寿安康老年意外险条款.md', 'accident', '恒安财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/9A/rBYA3GjUuyyAHuBnAAQ7pqK0eTo763.png', '55-85周岁可投，含意外骨折津贴与救护车费用，无需健康告知。', 158.00, 428.00, '55-85周岁（1-6类职业）', ARRAY['55-85岁可投','骨折津贴','救护车费用']),
(36, '畅行天下交通意外险（航空版）', '瑞泰财险畅行天下交通意外险航空版条款.md', 'accident', '瑞泰财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8A/2C/rBYA3Gia2NCAPoeMAAOJtnYK38s337.png', '航空意外800万，轨道交通150万，可按单次行程投保。', 12.00, 88.00, '30天-75周岁（1-6类职业）', ARRAY['航空800万','按次投保','交通场景']),
(37, '童行守护少儿意外险', '安和人寿童行守护少儿意外险条款.md', 'accident', '安和人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/98/rBYA3GjUtNOASrCtAAP85DM8wvE838.png', '少儿专属，意外医疗5万含自费药，含疫苗异常与误食异物责任。', 68.00, 198.00, '28天-17周岁（1-2类职业）', ARRAY['少儿专属','自费药可赔','误食异物']),
(38, '环球畅游旅行意外险', '恒安人寿环球畅游旅行意外险条款.md', 'accident', '恒安人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/9A/rBYA3GjUuyyAHuBnAAQ7pqK0eTo763.png', '境外旅行专属，医疗补偿50万，含紧急救援与行李延误责任。', 45.00, 380.00, '30天-80周岁（1-4类职业）', ARRAY['境外医疗50万','紧急救援','行李延误']),
(39, '跃动无忧运动意外险', '瑞泰健康跃动无忧运动意外险条款.md', 'accident', '瑞泰健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8A/2C/rBYA3Gia2NCAPoeMAAOJtnYK38s337.png', '承保滑雪、潜水、攀岩等高风险运动，含30万猝死与运动损伤康复责任。', 88.00, 328.00, '18-55周岁（1-6类职业）', ARRAY['高风险运动','运动康复','猝死责任']),
(40, '骑行安心电动自行车意外险', '安和财险骑行安心电动自行车意外险条款.md', 'accident', '安和财产保险股份有限公司', 'https://files.huizecdn.com/file3/M00/97/98/rBYA3GjUtNOASrCtAAP85DM8wvE838.png', '电动自行车场景专属，含第三者责任与车上人员责任，按年投保。', 58.00, 168.00, '18-70周岁（1-6类职业）', ARRAY['电动车专属','第三者责任','按年投保']),
(41, '康宁守护2027重大疾病保险', '安和人寿康宁守护2027重大疾病保险条款.md', 'critical_illness', '安和人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/91/12/rBYA3Gi1gZ2AXBL7AAYFJxRhbPg411.png', '120种重疾分6组最多给付3次，等待期90天，含中轻症与投保人豁免。', 1980.00, 9200.00, '28天-55周岁（1-4类职业）', ARRAY['重疾分6组','最多给付3次','投保人豁免']),
(42, '小星星少儿重疾险（终身版）', '恒安人寿小星星少儿重疾险终身版条款.md', 'critical_illness', '恒安人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/90/E5/rBYA3Gi1BnWALIBtAAYFAsRjzwk030.png', '20种少儿特定重疾额外给付120%保额，等待期60天，保障终身。', 580.00, 3200.00, '28天-17周岁（1-2类职业）', ARRAY['少儿特疾额外赔','保障终身','投保人豁免']),
(43, '多重守护重疾给付计划', '瑞泰健康多重守护重疾给付计划条款.md', 'critical_illness', '瑞泰健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/95/DE/rBYA3GjL0m-AN888AAEX8uDe8d4708.png', '130种重疾不分组最多给付2次，累计最高150万，等待期180天。', 2380.00, 10800.00, '18-50周岁（1-4类职业）', ARRAY['重疾不分组','累计最高150万','多次给付']),
(44, '康悦安心重疾险（单次给付）', '安和健康康悦安心重疾险单次给付条款.md', 'critical_illness', '安和健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/91/12/rBYA3Gi1gZ2AXBL7AAYFJxRhbPg411.png', '110种重疾单次给付，等待期45天，含身故责任，保费门槛低。', 780.00, 4200.00, '28天-60周岁（1-4类职业）', ARRAY['等待期45天','身故责任','低保费']),
(45, '银发康宁防癌疾病保险', '恒安健康银发康宁防癌疾病保险条款.md', 'critical_illness', '恒安健康保险股份有限公司', 'https://files.huizecdn.com/file3/M00/90/E5/rBYA3Gi1BnWALIBtAAYFAsRjzwk030.png', '50-75周岁可投，专保恶性肿瘤，等待期120天，含原位癌责任。', 1280.00, 6800.00, '50-75周岁（1-6类职业）', ARRAY['50-75岁可投','防癌专属','含原位癌']),
(46, '安和传世2027增额终身寿险（分红型）', '安和人寿安和传世2027增额终身寿险分红型条款.md', 'life', '安和人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/C1/9A/rBYA3GmJR8qAMR8dAAEJXoRqbAU476.png', '有效保额按年复利2.0%递增，可参与红利分配，支持减保取现。', 5000.00, NULL, '30天-65周岁（1-6类职业）', ARRAY['有效保额2.0%复利','分红型','可减保取现']),
(47, '恒安福享定期寿险2027', '恒安人寿恒安福享定期寿险2027条款.md', 'life', '恒安人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/AA/6B/rBYA3Gk34AKAZAQCAAEf3uIE2EQ251.png', '定期寿险，最高150万保额，航空意外额外给付150%，等待期90天。', 420.00, 3600.00, '18-60周岁（1-4类职业）', ARRAY['最高150万','航空额外给付','定期寿险']),
(48, '瑞泰岁岁盈养老年金保险', '瑞泰人寿瑞泰岁岁盈养老年金保险条款.md', 'life', '瑞泰人寿保险股份有限公司', 'https://files.huizecdn.com/file3/M00/8A/2C/rBYA3Gia2NCAPoeMAAOJtnYK38s337.png', '第5个保单周年日起终身给付，保证领取20年，含投保人豁免。', 10000.00, NULL, '30天-60周岁（1-6类职业）', ARRAY['第5年起领','保证领取20年','终身领取'])
ON CONFLICT (id) DO NOTHING;

SELECT setval(pg_get_serial_sequence('products', 'id'), 48, true);

INSERT INTO rate_table_files (id, product_id, file_name, file_path, status)
VALUES
('10000000-0000-0000-0000-000000000001', 2, '复星联合优选K重疾险(达尔文12号)费率表.pdf', 'data/rate_tables/复星联合优选K重疾险(达尔文12号)费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000002', 3, '复星联合医联有盟重疾险费率表.pdf', 'data/rate_tables/复星联合医联有盟重疾险费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000003', 4, '复星联合优选二号长期住院医疗险(星相守2号)费率表.pdf', 'data/rate_tables/复星联合优选二号长期住院医疗险(星相守2号)费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000004', 6, '众安尊享e生百万医疗险2026版费率表.pdf', 'data/rate_tables/众安尊享e生百万医疗险2026版费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000005', 10, '太平洋小蜜蜂6号综合意外险费率表.pdf', 'data/rate_tables/太平洋小蜜蜂6号综合意外险费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000006', 11, '太平洋小蜜蜂6号玫瑰版综合意外险费率表.pdf', 'data/rate_tables/太平洋小蜜蜂6号玫瑰版综合意外险费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000007', 12, '人保小学童2号Pro学平险费率表.pdf', 'data/rate_tables/人保小学童2号Pro学平险费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000008', 7, '中英人寿福满佳C款(悦享版)终身寿险分红型费率表.pdf', 'data/rate_tables/中英人寿福满佳C款(悦享版)终身寿险分红型费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000009', 8, '太平洋福有余2025终身寿险分红型费率表.pdf', 'data/rate_tables/太平洋福有余2025终身寿险分红型费率表.pdf', 'pending'),
('10000000-0000-0000-0000-000000000010', 9, '新华人寿E增福优享版终身寿险互联网费率表.pdf', 'data/rate_tables/新华人寿E增福优享版终身寿险互联网费率表.pdf', 'pending')
ON CONFLICT (id) DO NOTHING;

-- ==== V4__order_idempotency_and_demo_user.sql ====
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS idempotency_fingerprint VARCHAR(64);

INSERT INTO users (id, username, email, password_hash, display_name, status)
VALUES (
    1,
    'demo',
    'demo@example.com',
    '$2a$12$demo.password.hash.placeholder',
    '演示用户',
    'active'
)
ON CONFLICT (id) DO NOTHING;

SELECT setval(pg_get_serial_sequence('users', 'id'), 1, true);


-- ==== V5__seed_structured_rate_tables.sql ====
UPDATE rate_table_files
SET status = 'active',
    parser_version = COALESCE(parser_version, 'manual_seed_v1'),
    activated_at = COALESCE(activated_at, CURRENT_TIMESTAMP)
WHERE id IN (
    '10000000-0000-0000-0000-000000000001',
    '10000000-0000-0000-0000-000000000004',
    '10000000-0000-0000-0000-000000000005'
);

INSERT INTO rate_plans (
    id, product_id, plan_code, plan_name, rate_type,
    required_params, optional_params, status
)
VALUES
('20000000-0000-0000-0000-000000000001', 2, 'standard', '标准责任', 'per_10000_sum_assured',
 '["age","gender","coverage_amount","payment_period","coverage_period"]'::jsonb,
 '["occupation_class","social_security"]'::jsonb, 'active'),
('20000000-0000-0000-0000-000000000002', 6, 'standard', '标准计划', 'age_band_plan_premium',
 '["age","social_security","deductible"]'::jsonb,
 '["gender","occupation_class"]'::jsonb, 'active'),
('20000000-0000-0000-0000-000000000003', 10, 'standard', '标准计划', 'fixed_plan_premium',
 '["coverage_amount","occupation_class"]'::jsonb,
 '["age","gender"]'::jsonb, 'active')
ON CONFLICT (product_id, plan_code) DO UPDATE
SET plan_name = EXCLUDED.plan_name,
    rate_type = EXCLUDED.rate_type,
    required_params = EXCLUDED.required_params,
    optional_params = EXCLUDED.optional_params,
    status = EXCLUDED.status,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO rate_table_items (
    id, rate_file_id, product_id, plan_code, rate_type,
    age_min, age_max, gender, occupation_class, social_security,
    payment_period, coverage_period, coverage_amount, deductible,
    dimensions, rate_value, premium, source_page, source_table, status
)
VALUES
('30000000-0000-0000-0000-000000000001',
 '10000000-0000-0000-0000-000000000001', 2, 'standard', 'per_10000_sum_assured',
 30, 30, 'female', 'all', 'all',
 '20y', 'lifetime', NULL, NULL,
 '{"note":"manual sample from structured rate table pipeline"}'::jsonb, 78.000000, NULL, 3, '女性30岁20年交终身费率样例', 'active'),
('30000000-0000-0000-0000-000000000002',
 '10000000-0000-0000-0000-000000000001', 2, 'standard', 'per_10000_sum_assured',
 30, 30, 'male', 'all', 'all',
 '20y', 'lifetime', NULL, NULL,
 '{"note":"manual sample from structured rate table pipeline"}'::jsonb, 86.000000, NULL, 3, '男性30岁20年交终身费率样例', 'active'),
('30000000-0000-0000-0000-000000000003',
 '10000000-0000-0000-0000-000000000004', 6, 'standard', 'age_band_plan_premium',
 0, 30, 'all', 'all', 'yes',
 'annual', '1y', 1000000.00, 10000.00,
 '{"note":"manual sample from structured rate table pipeline"}'::jsonb, NULL, 350.00, 2, '有社保1万免赔0-30岁样例', 'active'),
('30000000-0000-0000-0000-000000000004',
 '10000000-0000-0000-0000-000000000004', 6, 'standard', 'age_band_plan_premium',
 31, 50, 'all', 'all', 'yes',
 'annual', '1y', 1000000.00, 10000.00,
 '{"note":"manual sample from structured rate table pipeline"}'::jsonb, NULL, 600.00, 2, '有社保1万免赔31-50岁样例', 'active'),
('30000000-0000-0000-0000-000000000005',
 '10000000-0000-0000-0000-000000000004', 6, 'standard', 'age_band_plan_premium',
 51, 70, 'all', 'all', 'yes',
 'annual', '1y', 1000000.00, 10000.00,
 '{"note":"manual sample from structured rate table pipeline"}'::jsonb, NULL, 1200.00, 2, '有社保1万免赔51-70岁样例', 'active'),
('30000000-0000-0000-0000-000000000006',
 '10000000-0000-0000-0000-000000000005', 10, 'standard', 'fixed_plan_premium',
 NULL, NULL, 'all', '1', 'all',
 'annual', NULL, 500000.00, NULL,
 '{"note":"manual sample from structured rate table pipeline"}'::jsonb, NULL, 136.00, 1, '综合意外标准计划样例', 'active')
ON CONFLICT (id) DO NOTHING;

-- ==== V6__pricing_schema_mock_adapter.sql ====
CREATE TABLE IF NOT EXISTS product_pricing_schemas (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL REFERENCES products(id),
    scenario VARCHAR(80) NOT NULL DEFAULT 'premium_by_coverage',
    schema_version VARCHAR(80) NOT NULL,
    schema_json JSONB NOT NULL,
    schema_hash VARCHAR(64),
    status VARCHAR(20) NOT NULL DEFAULT 'draft',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    activated_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT uk_product_pricing_schema_version UNIQUE (product_id, scenario, schema_version),
    CONSTRAINT chk_product_pricing_schemas_status CHECK (status IN ('draft', 'active', 'inactive'))
);

CREATE TABLE IF NOT EXISTS insurer_api_adapters (
    id UUID PRIMARY KEY,
    insurer_code VARCHAR(80) NOT NULL UNIQUE,
    adapter_type VARCHAR(40) NOT NULL,
    adapter_name VARCHAR(120) NOT NULL,
    base_url VARCHAR(500),
    auth_type VARCHAR(40) NOT NULL DEFAULT 'none',
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_insurer_api_adapters_type CHECK (adapter_type IN ('mock', 'http')),
    CONSTRAINT chk_insurer_api_adapters_status CHECK (status IN ('active', 'inactive'))
);

CREATE TABLE IF NOT EXISTS product_pricing_bindings (
    id UUID PRIMARY KEY,
    product_id BIGINT NOT NULL REFERENCES products(id),
    pricing_schema_id UUID NOT NULL REFERENCES product_pricing_schemas(id),
    adapter_id UUID NOT NULL REFERENCES insurer_api_adapters(id),
    external_product_code VARCHAR(120) NOT NULL,
    api_code VARCHAR(120) NOT NULL,
    field_mapping JSONB NOT NULL DEFAULT '{}'::jsonb,
    response_mapping JSONB NOT NULL DEFAULT '{}'::jsonb,
    mock_config JSONB NOT NULL DEFAULT '{}'::jsonb,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_product_pricing_bindings_status CHECK (status IN ('active', 'inactive'))
);

ALTER TABLE premium_quotes
    ADD COLUMN IF NOT EXISTS pricing_schema_id UUID REFERENCES product_pricing_schemas(id),
    ADD COLUMN IF NOT EXISTS schema_version VARCHAR(80),
    ADD COLUMN IF NOT EXISTS adapter_id UUID REFERENCES insurer_api_adapters(id),
    ADD COLUMN IF NOT EXISTS answers JSONB,
    ADD COLUMN IF NOT EXISTS external_request JSONB,
    ADD COLUMN IF NOT EXISTS external_response JSONB;

ALTER TABLE premium_quotes DROP CONSTRAINT IF EXISTS chk_premium_quotes_pricing_mode;

ALTER TABLE premium_quotes
    ADD CONSTRAINT chk_premium_quotes_pricing_mode CHECK (
        pricing_mode IN ('table', 'demo_formula', 'mock_adapter', 'insurer_api', 'local_fallback')
    );

CREATE INDEX IF NOT EXISTS idx_product_pricing_schemas_product
    ON product_pricing_schemas(product_id, scenario, status);

CREATE INDEX IF NOT EXISTS idx_product_pricing_bindings_product
    ON product_pricing_bindings(product_id, status);

INSERT INTO insurer_api_adapters (
    id, insurer_code, adapter_type, adapter_name, config, status
)
VALUES
('41000000-0000-0000-0000-000000000001', 'mock_fosun', 'mock', '复星联合 mock 试算适配器', '{}'::jsonb, 'active'),
('41000000-0000-0000-0000-000000000002', 'mock_zhongan', 'mock', '众安保险 mock 试算适配器', '{}'::jsonb, 'active'),
('41000000-0000-0000-0000-000000000003', 'mock_cpci', 'mock', '太平洋财险 mock 试算适配器', '{}'::jsonb, 'active')
ON CONFLICT (insurer_code) DO UPDATE
SET adapter_type = EXCLUDED.adapter_type,
    adapter_name = EXCLUDED.adapter_name,
    config = EXCLUDED.config,
    status = EXCLUDED.status,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO product_pricing_schemas (
    id, product_id, scenario, schema_version, schema_json, schema_hash, status, activated_at
)
VALUES
('40000000-0000-0000-0000-000000000001', 2, 'premium_by_coverage', '2026-12-15.v2',
 '{
   "title": "达尔文12号重大疾病保险试算",
   "fields": [
     {"key": "plan_code", "label": "保障计划", "type": "plan_select", "required": true, "options_ref": "plan_options"},
     {"key": "insured.age", "label": "被保人年龄", "type": "integer", "required": true, "min": 0, "max": 35},
     {"key": "insured.gender", "label": "被保人性别", "type": "select", "required": true, "options": [{"value": "male", "label": "男"}, {"value": "female", "label": "女"}]},
     {"key": "coverage.coverage_amount", "label": "基本保险金额", "type": "money", "required": true, "options": [300000, 500000, 1000000]},
     {"key": "coverage.payment_period", "label": "缴费年限", "type": "select", "required": true, "options": [{"value": "10y", "label": "10年"}, {"value": "20y", "label": "20年"}, {"value": "30y", "label": "30年"}]},
     {"key": "coverage.coverage_period", "label": "保障期限", "type": "select", "required": true, "options": [{"value": "lifetime", "label": "终身"}]}
   ],
   "plan_options": [
     {"value": "standard", "label": "标准责任"},
     {"value": "classic", "label": "经典责任"},
     {"value": "premium", "label": "尊享责任"}
   ],
   "rules": []
 }'::jsonb, NULL, 'active', CURRENT_TIMESTAMP),
('40000000-0000-0000-0000-000000000002', 6, 'premium_by_coverage', '2026-06-09.v1',
 '{
   "title": "众安尊享e生百万医疗险2026版试算",
   "fields": [
     {"key": "plan_code", "label": "保障计划", "type": "plan_select", "required": true, "options_ref": "plan_options"},
     {"key": "insured.age", "label": "被保人年龄", "type": "integer", "required": true, "min": 0, "max": 70},
     {"key": "insured.social_security", "label": "是否有社保", "type": "select", "required": true, "options": [{"value": "yes", "label": "有"}, {"value": "no", "label": "无"}]},
     {"key": "coverage.deductible", "label": "免赔额", "type": "money", "required": true, "options": [0, 10000]},
     {"key": "coverage.coverage_amount", "label": "一般医疗保额", "type": "money", "required": true, "options": [1000000, 2000000]}
   ],
   "plan_options": [
     {"value": "standard", "label": "标准版"},
     {"value": "plus", "label": "升级版"}
   ],
   "rules": []
 }'::jsonb, NULL, 'active', CURRENT_TIMESTAMP),
('40000000-0000-0000-0000-000000000003', 10, 'premium_by_coverage', '2026-12-15.v2',
 '{
   "title": "太平洋小蜜蜂6号综合意外险试算",
   "fields": [
     {"key": "plan_code", "label": "保障计划", "type": "plan_select", "required": true, "options_ref": "plan_options"},
     {"key": "insured.age", "label": "被保人年龄", "type": "integer", "required": true, "min": 18, "max": 65},
     {"key": "insured.occupation_class", "label": "承保职业", "type": "select", "required": true, "options": [{"value": "1", "label": "1类"}, {"value": "2", "label": "2类"}, {"value": "3", "label": "3类"}]},
     {"key": "coverage.coverage_amount", "label": "意外身故/伤残保额", "type": "money", "required": true, "options": [300000, 500000, 1000000]}
   ],
   "plan_options": [
     {"value": "standard", "label": "标准计划"},
     {"value": "classic", "label": "经典版", "description": "均衡保障"},
     {"value": "premium", "label": "尊享版", "description": "高额保障"}
   ],
   "rules": []
 }'::jsonb, NULL, 'active', CURRENT_TIMESTAMP)
ON CONFLICT (product_id, scenario, schema_version) DO UPDATE
SET schema_json = EXCLUDED.schema_json,
    schema_hash = EXCLUDED.schema_hash,
    status = EXCLUDED.status,
    activated_at = EXCLUDED.activated_at;

INSERT INTO product_pricing_bindings (
    id, product_id, pricing_schema_id, adapter_id,
    external_product_code, api_code, field_mapping, response_mapping, mock_config, status
)
VALUES
('42000000-0000-0000-0000-000000000001', 2, '40000000-0000-0000-0000-000000000001', '41000000-0000-0000-0000-000000000001',
 'FOSUN_DW12', 'mock_premium_trial_v1',
 '{"plan_code":"packageCode","insured.age":"age","insured.gender":"gender","coverage.coverage_amount":"sumInsured","coverage.payment_period":"paymentPeriod","coverage.coverage_period":"coveragePeriod"}'::jsonb,
 '{}'::jsonb,
 '{"base_premium_by_plan":{"standard":500,"classic":700,"premium":950},"age_factor":[{"min":0,"max":17,"factor":0.8},{"min":18,"max":35,"factor":1.0}],"gender_factor":{"male":1.1,"female":1.0},"coverage_unit":500000,"coverage_factor_enabled":true}'::jsonb,
 'active'),
('42000000-0000-0000-0000-000000000002', 6, '40000000-0000-0000-0000-000000000002', '41000000-0000-0000-0000-000000000002',
 'ZA_ZXES_2026', 'mock_premium_trial_v1',
 '{"plan_code":"packageCode","insured.age":"age","insured.social_security":"hasSocialSecurity","coverage.deductible":"deductible","coverage.coverage_amount":"sumInsured"}'::jsonb,
 '{}'::jsonb,
 '{"base_premium_by_plan":{"standard":300,"plus":460},"age_factor":[{"min":0,"max":30,"factor":1.0},{"min":31,"max":50,"factor":1.6},{"min":51,"max":70,"factor":3.0}],"social_security_factor":{"yes":1.0,"no":1.3},"deductible_factor":{"0":1.5,"10000":1.0},"coverage_unit":1000000,"coverage_factor_enabled":true}'::jsonb,
 'active'),
('42000000-0000-0000-0000-000000000003', 10, '40000000-0000-0000-0000-000000000003', '41000000-0000-0000-0000-000000000003',
 'CPCI_XMF6', 'mock_premium_trial_v1',
 '{"plan_code":"packageCode","insured.age":"age","insured.occupation_class":"occupationClass","coverage.coverage_amount":"sumInsured"}'::jsonb,
 '{}'::jsonb,
 '{"base_premium_by_plan":{"standard":120,"classic":180,"premium":260},"age_factor":[{"min":18,"max":45,"factor":1.0},{"min":46,"max":65,"factor":1.4}],"occupation_factor":{"1":1.0,"2":1.0,"3":1.0},"coverage_unit":500000,"coverage_factor_enabled":true}'::jsonb,
 'active')
ON CONFLICT (id) DO UPDATE
SET pricing_schema_id = EXCLUDED.pricing_schema_id,
    adapter_id = EXCLUDED.adapter_id,
    external_product_code = EXCLUDED.external_product_code,
    api_code = EXCLUDED.api_code,
    field_mapping = EXCLUDED.field_mapping,
    response_mapping = EXCLUDED.response_mapping,
    mock_config = EXCLUDED.mock_config,
    status = EXCLUDED.status,
    updated_at = CURRENT_TIMESTAMP;

-- ==== V7__insurance_plans.sql ====
CREATE TABLE IF NOT EXISTS insurance_plans (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    plan_name VARCHAR(120) NOT NULL,
    summary TEXT,
    insured_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
    annual_premium_budget DECIMAL(14, 2),
    status VARCHAR(30) NOT NULL DEFAULT 'uninsured',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_insurance_plans_budget
        CHECK (annual_premium_budget IS NULL OR annual_premium_budget >= 0),
    CONSTRAINT chk_insurance_plans_status
        CHECK (status IN ('uninsured', 'applying', 'insured'))
);

CREATE TABLE IF NOT EXISTS insurance_plan_items (
    id UUID PRIMARY KEY,
    plan_id UUID NOT NULL REFERENCES insurance_plans(id) ON DELETE CASCADE,
    product_id BIGINT NOT NULL REFERENCES products(id),
    priority INT NOT NULL DEFAULT 1 CHECK (priority >= 1),
    recommendation_reason TEXT,
    annual_premium_budget DECIMAL(14, 2),
    status VARCHAR(30) NOT NULL DEFAULT 'uninsured',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_insurance_plan_items_budget
        CHECK (annual_premium_budget IS NULL OR annual_premium_budget >= 0),
    CONSTRAINT chk_insurance_plan_items_status
        CHECK (status IN ('uninsured', 'applying', 'insured')),
    CONSTRAINT uk_insurance_plan_items_plan_product
        UNIQUE (plan_id, product_id)
);

CREATE INDEX IF NOT EXISTS idx_insurance_plans_user
    ON insurance_plans(user_id, status);

CREATE INDEX IF NOT EXISTS idx_insurance_plan_items_plan
    ON insurance_plan_items(plan_id, status);

-- ==== V12__policies_and_claim_tracking.sql ====
CREATE TABLE IF NOT EXISTS policies (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    product_id BIGINT NOT NULL REFERENCES products(id),
    policy_number VARCHAR(60) NOT NULL UNIQUE,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    effective_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_policies_status
        CHECK (status IN ('pending', 'active', 'expired', 'terminated'))
);

ALTER TABLE claims
    ADD COLUMN IF NOT EXISTS policy_id UUID REFERENCES policies(id),
    ADD COLUMN IF NOT EXISTS claim_number VARCHAR(60);

CREATE UNIQUE INDEX IF NOT EXISTS uk_claims_claim_number
    ON claims(claim_number)
    WHERE claim_number IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_policies_user_status_effective
    ON policies(user_id, status, effective_at DESC);

CREATE INDEX IF NOT EXISTS idx_claims_user_policy_updated
    ON claims(user_id, policy_id, updated_at DESC);

INSERT INTO policies (
    id, user_id, product_id, policy_number, status, effective_at, expires_at
)
VALUES
(
    '10000000-0000-0000-0000-000000000001',
    1,
    6,
    'POL-DEMO-2026-0001',
    'active',
    CURRENT_TIMESTAMP - INTERVAL '120 days',
    CURRENT_TIMESTAMP + INTERVAL '245 days'
),
(
    '10000000-0000-0000-0000-000000000002',
    1,
    10,
    'POL-DEMO-2024-0002',
    'expired',
    CURRENT_TIMESTAMP - INTERVAL '730 days',
    CURRENT_TIMESTAMP - INTERVAL '365 days'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO claims (
    id, user_id, policy_id, product_id, claim_number, claim_type,
    approved_amount, description, status, submitted_at, updated_at
)
VALUES
(
    '20000000-0000-0000-0000-000000000001',
    1,
    '10000000-0000-0000-0000-000000000001',
    6,
    'CLM-DEMO-2026-0001',
    'medical',
    NULL,
    '住院医疗费用理赔材料审核中',
    'reviewing',
    CURRENT_TIMESTAMP - INTERVAL '5 days',
    CURRENT_TIMESTAMP - INTERVAL '1 day'
),
(
    '20000000-0000-0000-0000-000000000002',
    1,
    '10000000-0000-0000-0000-000000000002',
    10,
    'CLM-DEMO-2025-0002',
    'accident',
    1200.00,
    '意外医疗理赔已完成赔付',
    'paid',
    CURRENT_TIMESTAMP - INTERVAL '400 days',
    CURRENT_TIMESTAMP - INTERVAL '390 days'
)
ON CONFLICT (id) DO NOTHING;

COMMENT ON TABLE app_metadata IS '业务服务的数据库元数据与初始化标记';
COMMENT ON COLUMN app_metadata.key IS '元数据键';
COMMENT ON COLUMN app_metadata.value IS '元数据值';
COMMENT ON COLUMN app_metadata.created_at IS '创建时间';

COMMENT ON TABLE users IS '保险商城用户账户';
COMMENT ON COLUMN users.id IS '用户主键';
COMMENT ON COLUMN users.username IS '登录用户名';
COMMENT ON COLUMN users.email IS '用户邮箱';
COMMENT ON COLUMN users.password_hash IS '加密后的登录密码';
COMMENT ON COLUMN users.display_name IS '用户展示名称';
COMMENT ON COLUMN users.status IS '账户状态';
COMMENT ON COLUMN users.created_at IS '创建时间';
COMMENT ON COLUMN users.updated_at IS '最后更新时间';

COMMENT ON TABLE products IS '保险商城在售及历史保险产品';
COMMENT ON COLUMN products.id IS '产品主键';
COMMENT ON COLUMN products.name IS '商城展示名称';
COMMENT ON COLUMN products.clause_name IS '主条款文件名：.pdf 走 MinerU 解析与整篇优化，.md 直接作为结构化正文导入';
COMMENT ON COLUMN products.category IS '险种分类：医疗、重疾、意外或寿险';
COMMENT ON COLUMN products.insurer IS '承保保险公司';
COMMENT ON COLUMN products.image_url IS '产品展示图片地址';
COMMENT ON COLUMN products.description IS '产品简介';
COMMENT ON COLUMN products.min_premium IS '产品公开的最低年缴保费参考';
COMMENT ON COLUMN products.max_premium IS '产品公开的最高保费参考，可为空';
COMMENT ON COLUMN products.target_group IS '适用人群说明';
COMMENT ON COLUMN products.highlights IS '产品亮点列表';
COMMENT ON COLUMN products.status IS '产品状态';
COMMENT ON COLUMN products.created_at IS '创建时间';
COMMENT ON COLUMN products.updated_at IS '最后更新时间';

COMMENT ON TABLE rate_table_files IS '从保险公司费率文件抽取的文件级记录';
COMMENT ON COLUMN rate_table_files.id IS '费率文件主键';
COMMENT ON COLUMN rate_table_files.product_id IS '所属产品';
COMMENT ON COLUMN rate_table_files.file_name IS '费率文件名';
COMMENT ON COLUMN rate_table_files.file_path IS '费率文件路径';
COMMENT ON COLUMN rate_table_files.file_hash IS '文件内容哈希';
COMMENT ON COLUMN rate_table_files.parser_version IS '解析器版本';
COMMENT ON COLUMN rate_table_files.status IS '解析和校验状态';
COMMENT ON COLUMN rate_table_files.validation_report IS '结构化校验报告';
COMMENT ON COLUMN rate_table_files.created_at IS '创建时间';
COMMENT ON COLUMN rate_table_files.activated_at IS '启用时间';

COMMENT ON TABLE rate_plans IS '产品费率计划及试算参数定义';
COMMENT ON COLUMN rate_plans.id IS '费率计划主键';
COMMENT ON COLUMN rate_plans.product_id IS '所属产品';
COMMENT ON COLUMN rate_plans.plan_code IS '产品内唯一的计划编码';
COMMENT ON COLUMN rate_plans.plan_name IS '计划展示名称';
COMMENT ON COLUMN rate_plans.rate_type IS '费率计算类型';
COMMENT ON COLUMN rate_plans.currency IS '保费币种';
COMMENT ON COLUMN rate_plans.required_params IS '必填试算参数定义';
COMMENT ON COLUMN rate_plans.optional_params IS '可选试算参数定义';
COMMENT ON COLUMN rate_plans.status IS '计划状态';
COMMENT ON COLUMN rate_plans.created_at IS '创建时间';
COMMENT ON COLUMN rate_plans.updated_at IS '最后更新时间';

COMMENT ON TABLE rate_table_items IS '费率表中的结构化费率明细';
COMMENT ON COLUMN rate_table_items.id IS '费率明细主键';
COMMENT ON COLUMN rate_table_items.rate_file_id IS '来源费率文件';
COMMENT ON COLUMN rate_table_items.product_id IS '所属产品';
COMMENT ON COLUMN rate_table_items.plan_code IS '费率计划编码';
COMMENT ON COLUMN rate_table_items.rate_type IS '费率计算类型';
COMMENT ON COLUMN rate_table_items.age_min IS '适用最小年龄';
COMMENT ON COLUMN rate_table_items.age_max IS '适用最大年龄';
COMMENT ON COLUMN rate_table_items.gender IS '适用性别';
COMMENT ON COLUMN rate_table_items.occupation_class IS '适用职业类别';
COMMENT ON COLUMN rate_table_items.social_security IS '社保条件';
COMMENT ON COLUMN rate_table_items.payment_period IS '缴费期限';
COMMENT ON COLUMN rate_table_items.coverage_period IS '保障期限';
COMMENT ON COLUMN rate_table_items.coverage_amount IS '保险金额';
COMMENT ON COLUMN rate_table_items.deductible IS '免赔额';
COMMENT ON COLUMN rate_table_items.dimensions IS '其他费率维度';
COMMENT ON COLUMN rate_table_items.rate_value IS '费率值';
COMMENT ON COLUMN rate_table_items.premium IS '固定保费值';
COMMENT ON COLUMN rate_table_items.source_page IS '来源页码';
COMMENT ON COLUMN rate_table_items.source_table IS '来源表格名称';
COMMENT ON COLUMN rate_table_items.status IS '费率明细状态';
COMMENT ON COLUMN rate_table_items.created_at IS '创建时间';

COMMENT ON TABLE product_pricing_schemas IS '产品动态保费试算表单定义';
COMMENT ON COLUMN product_pricing_schemas.id IS '试算模板主键';
COMMENT ON COLUMN product_pricing_schemas.product_id IS '所属产品';
COMMENT ON COLUMN product_pricing_schemas.scenario IS '试算业务场景';
COMMENT ON COLUMN product_pricing_schemas.schema_version IS '模板版本';
COMMENT ON COLUMN product_pricing_schemas.schema_json IS '前端动态表单 JSON Schema';
COMMENT ON COLUMN product_pricing_schemas.schema_hash IS '模板内容哈希';
COMMENT ON COLUMN product_pricing_schemas.status IS '模板状态';
COMMENT ON COLUMN product_pricing_schemas.created_at IS '创建时间';
COMMENT ON COLUMN product_pricing_schemas.activated_at IS '启用时间';

COMMENT ON TABLE insurer_api_adapters IS '保险公司保费试算接口适配器配置';
COMMENT ON COLUMN insurer_api_adapters.id IS '适配器主键';
COMMENT ON COLUMN insurer_api_adapters.insurer_code IS '保险公司适配器编码';
COMMENT ON COLUMN insurer_api_adapters.adapter_type IS '适配器类型：mock 或 HTTP';
COMMENT ON COLUMN insurer_api_adapters.adapter_name IS '适配器名称';
COMMENT ON COLUMN insurer_api_adapters.base_url IS '保险公司接口基础地址';
COMMENT ON COLUMN insurer_api_adapters.auth_type IS '接口认证方式';
COMMENT ON COLUMN insurer_api_adapters.config IS '适配器非敏感配置';
COMMENT ON COLUMN insurer_api_adapters.status IS '适配器状态';
COMMENT ON COLUMN insurer_api_adapters.created_at IS '创建时间';
COMMENT ON COLUMN insurer_api_adapters.updated_at IS '最后更新时间';

COMMENT ON TABLE product_pricing_bindings IS '产品、试算模板与保险公司适配器的绑定';
COMMENT ON COLUMN product_pricing_bindings.id IS '绑定主键';
COMMENT ON COLUMN product_pricing_bindings.product_id IS '所属产品';
COMMENT ON COLUMN product_pricing_bindings.pricing_schema_id IS '试算模板主键';
COMMENT ON COLUMN product_pricing_bindings.adapter_id IS '适配器主键';
COMMENT ON COLUMN product_pricing_bindings.external_product_code IS '保险公司外部产品编码';
COMMENT ON COLUMN product_pricing_bindings.api_code IS '保险公司接口编码';
COMMENT ON COLUMN product_pricing_bindings.field_mapping IS '内部字段到外部字段的映射';
COMMENT ON COLUMN product_pricing_bindings.response_mapping IS '外部响应到统一响应的映射';
COMMENT ON COLUMN product_pricing_bindings.mock_config IS '教学 Mock 试算配置';
COMMENT ON COLUMN product_pricing_bindings.status IS '绑定状态';
COMMENT ON COLUMN product_pricing_bindings.created_at IS '创建时间';
COMMENT ON COLUMN product_pricing_bindings.updated_at IS '最后更新时间';

COMMENT ON TABLE premium_quotes IS '单产品保费试算结果';
COMMENT ON COLUMN premium_quotes.id IS '试算结果主键';
COMMENT ON COLUMN premium_quotes.user_id IS '发起试算的用户';
COMMENT ON COLUMN premium_quotes.product_id IS '试算产品';
COMMENT ON COLUMN premium_quotes.request_params IS '原始试算请求参数';
COMMENT ON COLUMN premium_quotes.result IS '统一试算响应';
COMMENT ON COLUMN premium_quotes.total_premium IS '试算年缴保费';
COMMENT ON COLUMN premium_quotes.pricing_mode IS '试算实现方式';
COMMENT ON COLUMN premium_quotes.expires_at IS '试算结果失效时间';
COMMENT ON COLUMN premium_quotes.created_at IS '创建时间';
COMMENT ON COLUMN premium_quotes.pricing_schema_id IS '使用的试算模板';
COMMENT ON COLUMN premium_quotes.schema_version IS '试算模板版本';
COMMENT ON COLUMN premium_quotes.adapter_id IS '使用的保险公司适配器';
COMMENT ON COLUMN premium_quotes.answers IS '用户填写的动态表单答案';
COMMENT ON COLUMN premium_quotes.external_request IS '发送给适配器的请求快照';
COMMENT ON COLUMN premium_quotes.external_response IS '适配器原始响应快照';

COMMENT ON TABLE orders IS '单产品投保流程末端创建的商城订单';
COMMENT ON COLUMN orders.id IS '订单主键';
COMMENT ON COLUMN orders.user_id IS '下单用户';
COMMENT ON COLUMN orders.thread_id IS '下单时关联的客服会话，可为空';
COMMENT ON COLUMN orders.order_number IS '商城订单号';
COMMENT ON COLUMN orders.confirmation_id IS '前端最终确认标识';
COMMENT ON COLUMN orders.idempotency_key IS '防止重复创建订单的幂等键';
COMMENT ON COLUMN orders.idempotency_fingerprint IS '幂等请求内容指纹';
COMMENT ON COLUMN orders.items IS '订单产品和投保信息快照';
COMMENT ON COLUMN orders.quote_ids IS '订单引用的试算结果';
COMMENT ON COLUMN orders.total_premium IS '订单总保费';
COMMENT ON COLUMN orders.recommendation_snapshot IS '下单时的推荐方案快照';
COMMENT ON COLUMN orders.status IS '订单状态';
COMMENT ON COLUMN orders.created_at IS '创建时间';
COMMENT ON COLUMN orders.updated_at IS '最后更新时间';

COMMENT ON TABLE insurance_plans IS '用户保存的保险产品组合方案';
COMMENT ON COLUMN insurance_plans.id IS '方案主键';
COMMENT ON COLUMN insurance_plans.user_id IS '方案所属用户';
COMMENT ON COLUMN insurance_plans.plan_name IS '方案名称';
COMMENT ON COLUMN insurance_plans.summary IS '方案整体说明';
COMMENT ON COLUMN insurance_plans.insured_profile IS '推荐时使用的被保险人画像';
COMMENT ON COLUMN insurance_plans.status IS '方案投保状态';
COMMENT ON COLUMN insurance_plans.annual_premium_budget IS '组合年缴预算参考';
COMMENT ON COLUMN insurance_plans.created_at IS '创建时间';
COMMENT ON COLUMN insurance_plans.updated_at IS '最后更新时间';

COMMENT ON TABLE insurance_plan_items IS '保险组合方案中的产品项';
COMMENT ON COLUMN insurance_plan_items.id IS '方案项主键';
COMMENT ON COLUMN insurance_plan_items.plan_id IS '所属保险方案';
COMMENT ON COLUMN insurance_plan_items.product_id IS '推荐产品';
COMMENT ON COLUMN insurance_plan_items.priority IS '方案内展示顺序';
COMMENT ON COLUMN insurance_plan_items.recommendation_reason IS '推荐该产品的理由';
COMMENT ON COLUMN insurance_plan_items.annual_premium_budget IS '产品年缴预算参考';
COMMENT ON COLUMN insurance_plan_items.status IS '方案项投保状态，applying 表示已有待支付订单';
COMMENT ON COLUMN insurance_plan_items.created_at IS '创建时间';
COMMENT ON COLUMN insurance_plan_items.updated_at IS '最后更新时间';

COMMENT ON TABLE policies IS '用户已承保的教学保单';
COMMENT ON COLUMN policies.id IS '保单主键';
COMMENT ON COLUMN policies.user_id IS '保单所属用户';
COMMENT ON COLUMN policies.product_id IS '承保产品';
COMMENT ON COLUMN policies.policy_number IS '保险公司保单号';
COMMENT ON COLUMN policies.status IS '保单状态';
COMMENT ON COLUMN policies.effective_at IS '保单生效时间';
COMMENT ON COLUMN policies.expires_at IS '保单到期时间';
COMMENT ON COLUMN policies.created_at IS '创建时间';
COMMENT ON COLUMN policies.updated_at IS '最后更新时间';

COMMENT ON TABLE claims IS '用户理赔案件及查询进度';
COMMENT ON COLUMN claims.id IS '理赔案件主键';
COMMENT ON COLUMN claims.user_id IS '案件所属用户';
COMMENT ON COLUMN claims.policy_id IS '关联保单';
COMMENT ON COLUMN claims.product_id IS '关联保险产品';
COMMENT ON COLUMN claims.claim_number IS '保险公司理赔案件号';
COMMENT ON COLUMN claims.claim_type IS '理赔险种类型';
COMMENT ON COLUMN claims.requested_amount IS '原始申请金额，未提供或历史值不可还原时为空';
COMMENT ON COLUMN claims.approved_amount IS '审核核定金额，赔付沿用该值，退回重审时清空';
COMMENT ON COLUMN claims.legacy_amount IS '来源待核对的旧版金额，仅作历史留存，不作为原申请额或核定额';
COMMENT ON COLUMN claims.description IS '案件说明';
COMMENT ON COLUMN claims.status IS '理赔处理状态';
COMMENT ON COLUMN claims.submitted_at IS '理赔申请时间';
COMMENT ON COLUMN claims.updated_at IS '进度最后更新时间';

-- ==== V14__extend_policy_claim_demo_fields.sql ====
ALTER TABLE policies
    ADD COLUMN IF NOT EXISTS application_no VARCHAR(60),
    ADD COLUMN IF NOT EXISTS holder_name VARCHAR(80),
    ADD COLUMN IF NOT EXISTS insured_name VARCHAR(80),
    ADD COLUMN IF NOT EXISTS insured_id_no_masked VARCHAR(40),
    ADD COLUMN IF NOT EXISTS insured_phone VARCHAR(40),
    ADD COLUMN IF NOT EXISTS coverage_amount NUMERIC(14, 2),
    ADD COLUMN IF NOT EXISTS premium_amount NUMERIC(14, 2),
    ADD COLUMN IF NOT EXISTS payment_frequency VARCHAR(30),
    ADD COLUMN IF NOT EXISTS beneficiary JSONB,
    ADD COLUMN IF NOT EXISTS policy_snapshot JSONB,
    ADD COLUMN IF NOT EXISTS coverage_snapshot JSONB,
    ADD COLUMN IF NOT EXISTS paid_at TIMESTAMP WITH TIME ZONE,
    ADD COLUMN IF NOT EXISTS issued_at TIMESTAMP WITH TIME ZONE;

CREATE UNIQUE INDEX IF NOT EXISTS uk_policies_application_no
    ON policies(application_no)
    WHERE application_no IS NOT NULL;

COMMENT ON COLUMN policies.application_no IS '投保单号，教学演示中用于串联投保流程';
COMMENT ON COLUMN policies.holder_name IS '投保人姓名';
COMMENT ON COLUMN policies.insured_name IS '被保人姓名';
COMMENT ON COLUMN policies.insured_id_no_masked IS '被保人证件号脱敏展示';
COMMENT ON COLUMN policies.insured_phone IS '被保人联系电话';
COMMENT ON COLUMN policies.coverage_amount IS '本保单教学演示保额';
COMMENT ON COLUMN policies.premium_amount IS '本保单教学演示保费';
COMMENT ON COLUMN policies.payment_frequency IS '缴费频率，例如 annual';
COMMENT ON COLUMN policies.beneficiary IS '受益人信息快照';
COMMENT ON COLUMN policies.policy_snapshot IS '投保当时产品、方案、推荐理由等信息快照';
COMMENT ON COLUMN policies.coverage_snapshot IS '理赔演示使用的保障责任摘要快照';
COMMENT ON COLUMN policies.paid_at IS '支付完成时间';
COMMENT ON COLUMN policies.issued_at IS '承保出单时间';

-- ==== V15__human_handoff_tickets.sql ====
CREATE TABLE IF NOT EXISTS human_handoff_tickets (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    thread_id UUID NOT NULL,
    draft_id UUID NOT NULL,
    category VARCHAR(50) NOT NULL,
    reason TEXT NOT NULL,
    contact_name VARCHAR(100),
    contact_phone VARCHAR(40),
    policy_no VARCHAR(80),
    preferred_time VARCHAR(100),
    status VARCHAR(30) NOT NULL DEFAULT 'open',
    handler_note TEXT,
    handled_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_human_handoff_tickets_thread_draft
        UNIQUE (thread_id, draft_id),
    CONSTRAINT chk_human_handoff_tickets_status
        CHECK (status IN ('open', 'in_progress', 'unreachable', 'escalated', 'resolved', 'closed'))
);

-- 已初始化过的库重跑本脚本时，幂等补齐客服处理字段并放宽状态约束。
-- 新枚举是旧枚举的超集，重建约束不会与存量数据冲突。
ALTER TABLE human_handoff_tickets ADD COLUMN IF NOT EXISTS handler_note TEXT;
ALTER TABLE human_handoff_tickets ADD COLUMN IF NOT EXISTS handled_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE human_handoff_tickets DROP CONSTRAINT IF EXISTS chk_human_handoff_tickets_status;
ALTER TABLE human_handoff_tickets ADD CONSTRAINT chk_human_handoff_tickets_status
    CHECK (status IN ('open', 'in_progress', 'unreachable', 'escalated', 'resolved', 'closed'));

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_user_created
    ON human_handoff_tickets(user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_thread
    ON human_handoff_tickets(thread_id);

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_status_created
    ON human_handoff_tickets(status, created_at DESC);

COMMENT ON TABLE human_handoff_tickets IS '用户确认后创建的人工服务工单';
COMMENT ON COLUMN human_handoff_tickets.user_id IS '工单所属用户';
COMMENT ON COLUMN human_handoff_tickets.thread_id IS '来源客服会话';
COMMENT ON COLUMN human_handoff_tickets.draft_id IS '用户确认的服务工单草稿';
COMMENT ON COLUMN human_handoff_tickets.contact_phone IS '用户侧接口返回时脱敏，客服侧接口返回完整值';
COMMENT ON COLUMN human_handoff_tickets.policy_no IS '用户侧接口返回时脱敏，客服侧接口返回完整值';
COMMENT ON COLUMN human_handoff_tickets.handler_note IS '客服处理备注或向上反馈内容';
COMMENT ON COLUMN human_handoff_tickets.handled_at IS '客服最近一次更新处理结果的时间';

-- ==== V16__claim_review_and_agent_handoff.sql ====
ALTER TABLE claims
    ADD COLUMN IF NOT EXISTS thread_id UUID,
    ADD COLUMN IF NOT EXISTS draft_id UUID,
    ADD COLUMN IF NOT EXISTS review_note TEXT,
    ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP WITH TIME ZONE;

CREATE UNIQUE INDEX IF NOT EXISTS uk_claims_thread_draft
    ON claims(thread_id, draft_id)
    WHERE thread_id IS NOT NULL AND draft_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_claims_status_submitted
    ON claims(status, submitted_at DESC);

COMMENT ON COLUMN claims.thread_id IS '对话报案来源会话主键，个人中心直接提交时为空';
COMMENT ON COLUMN claims.draft_id IS '对话报案草稿标识，与 thread_id 组合保证幂等创建';
COMMENT ON COLUMN claims.review_note IS '理赔审核备注或驳回原因';
COMMENT ON COLUMN claims.reviewed_at IS '最近一次审核处理时间';

-- ==== V17__insurance_plan_confirmations.sql ====
-- 回执与方案同时提交。删除未投保方案时保留确认记录，旧检查点不能再创建方案。
CREATE TABLE IF NOT EXISTS insurance_plan_confirmations (
    thread_id UUID NOT NULL,
    draft_id UUID NOT NULL,
    user_id BIGINT NOT NULL REFERENCES users(id),
    plan_id UUID UNIQUE REFERENCES insurance_plans(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thread_id, draft_id)
);

COMMENT ON TABLE insurance_plan_confirmations IS '按会话和草稿唯一的方案保存回执';
COMMENT ON COLUMN insurance_plan_confirmations.plan_id IS '首次保存的方案，方案删除后置空，草稿仍已使用';

-- ==== V22__claim_request.sql ====
-- 个人中心报案使用用户范围内的请求编号。对话报案继续使用 thread_id + draft_id。
ALTER TABLE claims
    ADD COLUMN IF NOT EXISTS client_request_id UUID,
    ADD COLUMN IF NOT EXISTS request_fingerprint VARCHAR(64);

CREATE UNIQUE INDEX IF NOT EXISTS uk_claims_user_request
    ON claims(user_id, client_request_id)
    WHERE client_request_id IS NOT NULL;

-- ==== V23__plan_change_receipts.sql ====
-- 修改和删除使用同一确认键，指纹绑定操作、目标快照及新内容。
ALTER TABLE insurance_plan_confirmations
    ADD COLUMN IF NOT EXISTS change_fingerprint VARCHAR(64);

-- ==== V25__architecture_normalization.sql ====
-- 产品承保与试算约束规则表（取代 _CLAUSE_RULES 与 target_group 年龄正则硬编码）
CREATE TABLE IF NOT EXISTS product_underwriting_rules (
    product_id BIGINT PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    age_min INT,
    age_max INT,
    min_days INT NOT NULL DEFAULT 0,
    min_months INT NOT NULL DEFAULT 0,
    amounts JSONB NOT NULL DEFAULT '[]'::jsonb,
    periods JSONB NOT NULL DEFAULT '[]'::jsonb,
    payments JSONB NOT NULL DEFAULT '[]'::jsonb,
    occupation_options JSONB DEFAULT NULL,
    deductible INT,
    match_payment BOOLEAN NOT NULL DEFAULT FALSE,
    health_required BOOLEAN NOT NULL DEFAULT TRUE,
    guardian_required BOOLEAN NOT NULL DEFAULT FALSE,
    amount_label VARCHAR(120),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO product_underwriting_rules (
    product_id, age_min, age_max, min_days, min_months,
    amounts, periods, payments, occupation_options, deductible,
    match_payment, health_required, guardian_required, amount_label
)
VALUES
(1, 0, 17, 0, 0, '[]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(2, 0, 35, 28, 0, '[]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(3, 18, 59, 0, 0, '[]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(4, 1, 55, 0, 0, '[]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(5, 1, 70, 0, 0, '[]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(6, 0, 70, 30, 0, '[]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(7, 0, 57, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(8, 0, 68, 5, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(9, 0, 70, 0, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(10, 18, 50, 0, 0, '[]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(11, 18, 50, 0, 0, '[]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(12, 3, 24, 0, 0, '[]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(13, 0, 50, 28, 0, '[500000]'::jsonb, '["lifetime"]'::jsonb, '["10y", "20y", "30y"]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(14, 0, 17, 28, 0, '[300000, 500000, 800000]'::jsonb, '["to_30"]'::jsonb, '["10y", "20y"]'::jsonb, '["1", "2"]'::jsonb, NULL, FALSE, TRUE, TRUE, NULL),
(15, 18, 55, 0, 0, '[400000]'::jsonb, '["lifetime"]'::jsonb, '["15y", "20y", "30y"]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(16, 0, 70, 30, 0, '[3000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 10000, FALSE, TRUE, FALSE, NULL),
(17, 0, 65, 30, 0, '[8000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, 0, FALSE, TRUE, FALSE, '住院医疗保额'),
(18, 18, 70, 0, 0, '[20000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 100, FALSE, TRUE, FALSE, '门急诊医疗保额'),
(19, 0, 60, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '["3y", "5y", "10y"]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(20, 18, 60, 0, 0, '[500000, 1000000]'::jsonb, '["20y", "30y", "to_60", "to_70"]'::jsonb, '["20y", "30y", "to_60", "to_70"]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, TRUE, TRUE, FALSE, NULL),
(21, 0, 65, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(22, 18, 50, 0, 0, '[1000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(23, 50, 80, 0, 0, '[200000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, FALSE, FALSE, NULL),
(24, 0, 75, 30, 0, '[5000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, TRUE, FALSE, '航空意外保额'),
(25, 0, 70, 30, 0, '[3000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 10000, FALSE, FALSE, FALSE, NULL),
(26, 0, 65, 30, 0, '[8000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, 0, FALSE, TRUE, FALSE, NULL),
(27, 18, 70, 0, 0, '[2000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 5000, FALSE, TRUE, FALSE, NULL),
(28, 0, 60, 28, 0, '[20000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, 100, FALSE, TRUE, FALSE, '门急诊医疗保额'),
(29, 0, 80, 28, 0, '[4000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, '防癌医疗保额'),
(30, 0, 70, 30, 0, '[2000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, '院外特药保额'),
(31, 0, 55, 28, 0, '[4000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, 10000, FALSE, TRUE, FALSE, NULL),
(32, 0, 17, 28, 0, '[500000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2"]'::jsonb, 0, FALSE, TRUE, FALSE, '住院医疗保额'),
(33, 60, 80, 0, 0, '[2000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '[]'::jsonb, 20000, FALSE, TRUE, FALSE, NULL),
(34, 18, 60, 0, 0, '[500000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(35, 55, 85, 0, 0, '[200000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, FALSE, FALSE, NULL),
(36, 0, 75, 30, 0, '[8000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, TRUE, FALSE, '航空意外保额'),
(37, 0, 17, 28, 0, '[200000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2"]'::jsonb, NULL, FALSE, TRUE, FALSE, '意外伤残保额（身故另有限额）'),
(38, 0, 80, 30, 0, '[1000000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(39, 18, 55, 0, 0, '[600000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(40, 18, 70, 0, 0, '[300000]'::jsonb, '["1y"]'::jsonb, '[]'::jsonb, '["1-4", "5-6"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(41, 0, 55, 28, 0, '[600000]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(42, 0, 17, 28, 0, '[500000]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '["1", "2"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(43, 18, 50, 0, 0, '[750000]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(44, 0, 60, 28, 0, '[400000]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(45, 50, 75, 0, 0, '[300000]'::jsonb, '["to_70", "lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(46, 0, 65, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(47, 18, 60, 0, 0, '[500000, 1000000, 1500000]'::jsonb, '["20y", "30y"]'::jsonb, '[]'::jsonb, '["1", "2", "3", "4"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(48, 0, 60, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL)
ON CONFLICT (product_id) DO UPDATE
SET age_min = EXCLUDED.age_min,
    age_max = EXCLUDED.age_max,
    min_days = EXCLUDED.min_days,
    min_months = EXCLUDED.min_months,
    amounts = EXCLUDED.amounts,
    periods = EXCLUDED.periods,
    payments = EXCLUDED.payments,
    occupation_options = EXCLUDED.occupation_options,
    deductible = EXCLUDED.deductible,
    match_payment = EXCLUDED.match_payment,
    health_required = EXCLUDED.health_required,
    guardian_required = EXCLUDED.guardian_required,
    amount_label = EXCLUDED.amount_label,
    updated_at = CURRENT_TIMESTAMP;

ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS quote_id UUID REFERENCES premium_quotes(id),
    ADD COLUMN IF NOT EXISTS plan_id UUID REFERENCES insurance_plans(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS plan_item_id UUID REFERENCES insurance_plan_items(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_orders_quote_id ON orders(quote_id) WHERE quote_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orders_plan_item_status ON orders(plan_item_id, status) WHERE plan_item_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uk_orders_active_quote_v2
    ON orders (user_id, quote_id)
    WHERE status <> 'cancelled' AND quote_id IS NOT NULL;

-- ==== V26__normalize_rules_and_audit.sql ====
CREATE TABLE IF NOT EXISTS agent_audit_logs (
    id UUID PRIMARY KEY,
    entity_type VARCHAR(30) NOT NULL,
    entity_id UUID NOT NULL,
    action VARCHAR(50) NOT NULL,
    operator_type VARCHAR(30) NOT NULL,
    operator_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
    operator_name VARCHAR(120) NOT NULL,
    before_state JSONB NOT NULL DEFAULT '{}'::jsonb,
    after_state JSONB NOT NULL DEFAULT '{}'::jsonb,
    note TEXT,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_agent_audit_entity_type CHECK (entity_type IN ('human_ticket', 'claim')),
    CONSTRAINT chk_agent_audit_operator_type CHECK (operator_type IN ('agent_key', 'user_role'))
);

CREATE INDEX IF NOT EXISTS idx_agent_audit_logs_entity
    ON agent_audit_logs(entity_type, entity_id, created_at DESC);

COMMENT ON TABLE agent_audit_logs IS '客服工单与理赔审核工作台操作审计流水';
