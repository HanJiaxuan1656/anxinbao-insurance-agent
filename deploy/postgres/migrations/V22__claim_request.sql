-- 个人中心报案使用用户范围内的请求编号。对话报案继续使用 thread_id + draft_id。
ALTER TABLE claims
    ADD COLUMN IF NOT EXISTS client_request_id UUID,
    ADD COLUMN IF NOT EXISTS request_fingerprint VARCHAR(64);

CREATE UNIQUE INDEX IF NOT EXISTS uk_claims_user_request
    ON claims(user_id, client_request_id)
    WHERE client_request_id IS NOT NULL;
