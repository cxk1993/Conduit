-- N4 双看板与宿主：按关系/角色过滤的本地查询层（纯 SQLite 标准库）
-- 所有原始记录（objects / messages）与派生物（derivatives / search_index / query_cache / notifications）分离存储。
-- 撤权或看板下线不删除原始记录；派生物无来源依据时查询层默认拒展（fail-closed）。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT OR IGNORE INTO meta (key, value) VALUES ('grant_epoch', '1');
INSERT OR IGNORE INTO meta (key, value) VALUES ('data_epoch', '1');

CREATE TABLE IF NOT EXISTS scopes (
    scope_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('public', 'private', 'team', 'personal')),
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS role_grants (
    grant_id TEXT PRIMARY KEY,
    principal_id TEXT NOT NULL,
    role_name TEXT NOT NULL,
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
    granted_at TEXT NOT NULL,
    revoked_at TEXT,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_role_grants_lookup
    ON role_grants (principal_id, role_name, status, scope_id);

CREATE TABLE IF NOT EXISTS objects (
    object_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes_len INTEGER NOT NULL CHECK (bytes_len >= 0),
    visibility_scope TEXT NOT NULL REFERENCES scopes(scope_id),
    owner_role TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'stored' CHECK (state IN ('stored', 'revoked', 'missing')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (object_id, version_id)
);

CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    object_id TEXT,
    version_id TEXT,
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    sender_id TEXT NOT NULL,
    origin_group TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'note' CHECK (kind IN ('note', 'correction', 'repost', 'question', 'verdict')),
    body TEXT NOT NULL,
    is_correction INTEGER NOT NULL DEFAULT 0 CHECK (is_correction IN (0, 1)),
    verifiable_ref TEXT NOT NULL DEFAULT '',
    decision_status TEXT NOT NULL DEFAULT 'accepted' CHECK (decision_status IN ('accepted', 'pending', 'declined')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (object_id, version_id) REFERENCES objects(object_id, version_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_object_version
    ON messages (object_id, version_id, scope_id, created_at);

CREATE INDEX IF NOT EXISTS idx_messages_scope_created
    ON messages (scope_id, created_at DESC);

CREATE TABLE IF NOT EXISTS derivatives (
    derivative_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('summary', 'preview', 'note_card', 'index_card')),
    target_object_id TEXT,
    target_version_id TEXT,
    target_scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    requested_by_principal TEXT NOT NULL DEFAULT '',
    requested_by_role TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    model_id TEXT NOT NULL DEFAULT 'none',
    status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'invalidated')),
    created_at TEXT NOT NULL,
    invalidated_at TEXT,
    invalidation_reason TEXT NOT NULL DEFAULT ''
);

-- 强制来源依据表：无来源记录的 derivative 在查询时一律拒展（fail-closed）
CREATE TABLE IF NOT EXISTS derivative_sources (
    derivative_id TEXT NOT NULL REFERENCES derivatives(derivative_id) ON DELETE CASCADE,
    source_type TEXT NOT NULL CHECK (source_type IN ('message', 'object')),
    source_id TEXT NOT NULL,
    source_version_id TEXT NOT NULL DEFAULT '',
    source_scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    PRIMARY KEY (derivative_id, source_type, source_id, source_version_id)
);

CREATE INDEX IF NOT EXISTS idx_derivative_sources_scope
    ON derivative_sources (source_scope_id, derivative_id);

CREATE TABLE IF NOT EXISTS derivative_jobs (
    job_id TEXT PRIMARY KEY,
    derivative_id TEXT NOT NULL REFERENCES derivatives(derivative_id) ON DELETE CASCADE,
    requested_by_principal TEXT NOT NULL,
    requested_by_role TEXT NOT NULL,
    start_epoch INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'cancelled_revoked')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS search_index (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    term TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('message', 'object', 'derivative')),
    target_id TEXT NOT NULL,
    target_version_id TEXT NOT NULL DEFAULT '',
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    valid INTEGER NOT NULL DEFAULT 1 CHECK (valid IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_search_index_term
    ON search_index (term, valid, scope_id);

CREATE TABLE IF NOT EXISTS query_cache (
    cache_key TEXT PRIMARY KEY,
    principal_id TEXT NOT NULL,
    role_name TEXT NOT NULL,
    grant_epoch INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    valid INTEGER NOT NULL DEFAULT 1 CHECK (valid IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    notification_id TEXT PRIMARY KEY,
    principal_id TEXT NOT NULL,
    role_name TEXT NOT NULL,
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    target_type TEXT NOT NULL CHECK (target_type IN ('message', 'derivative')),
    target_id TEXT NOT NULL,
    text TEXT NOT NULL,
    valid INTEGER NOT NULL DEFAULT 1 CHECK (valid IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
