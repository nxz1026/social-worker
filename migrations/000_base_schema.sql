-- 基础核心表幂等建表（保证全新空库执行 migrations/*.sql 不会因缺失 users/sessions 等表而失败）
CREATE TABLE IF NOT EXISTS users(
  id serial PRIMARY KEY,
  username text UNIQUE NOT NULL,
  password_hash text NOT NULL DEFAULT '',
  real_name text DEFAULT '',
  role text NOT NULL CHECK (role IN ('admin','supervisor','editor','viewer')),
  enabled boolean DEFAULT true,
  created_at timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS user_projects(
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  project text NOT NULL,
  access text NOT NULL DEFAULT 'write',
  PRIMARY KEY(user_id, project)
);

CREATE TABLE IF NOT EXISTS sessions(
  id serial PRIMARY KEY,
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  token text UNIQUE NOT NULL,
  expires_at timestamptz NOT NULL,
  ip text,
  ua text,
  created_at timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log(
  id bigserial PRIMARY KEY,
  user_id int,
  action text NOT NULL,
  project text,
  target text,
  detail jsonb,
  ip text,
  ts timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS api_keys(
  id serial PRIMARY KEY,
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  name text NOT NULL DEFAULT '',
  key_hash text NOT NULL DEFAULT '',
  key_prefix text NOT NULL DEFAULT '',
  scopes text[],
  expires_at timestamptz,
  revoked_at timestamptz,
  last_used_at timestamptz,
  created_at timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS user_credentials(
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  provider text NOT NULL,
  config_enc text NOT NULL,
  updated_at timestamptz DEFAULT now(),
  PRIMARY KEY(user_id, provider)
);
