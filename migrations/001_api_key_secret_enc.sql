-- 001: 补齐 api_keys.secret_enc 列（幂等）
ALTER TABLE IF EXISTS api_keys ADD COLUMN IF NOT EXISTS secret_enc text;
