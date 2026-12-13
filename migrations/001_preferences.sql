CREATE TABLE IF NOT EXISTS user_preferences (
    user_id TEXT PRIMARY KEY CHECK (length(user_id) > 0),
    preferences JSONB NOT NULL CHECK (jsonb_typeof(preferences) = 'object'),
    schema_version SMALLINT NOT NULL DEFAULT 1 CHECK (schema_version = 1),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
