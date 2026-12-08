-- Migration 001: initial single-instance schema.
-- The event log is the source of truth; every other memory table is rebuildable.

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL UNIQUE,
  recorded_at TEXT NOT NULL,
  event_type TEXT NOT NULL,
  session_id TEXT,
  target_id TEXT,
  scope TEXT,
  category TEXT,
  kind TEXT,
  payload_json TEXT,
  purged_json TEXT,
  applied_at TEXT NOT NULL,
  CHECK (payload_json IS NOT NULL OR purged_json IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_events_target ON memory_events(target_id);
CREATE INDEX IF NOT EXISTS ix_events_session ON memory_events(session_id);
CREATE INDEX IF NOT EXISTS ix_events_time ON memory_events(recorded_at);
CREATE INDEX IF NOT EXISTS ix_events_scope_category ON memory_events(scope, category);
CREATE INDEX IF NOT EXISTS ix_events_type_seq ON memory_events(event_type, seq);

CREATE TABLE IF NOT EXISTS memory_items (
  item_id TEXT PRIMARY KEY,
  version_root_id TEXT NOT NULL,
  supersedes_id TEXT,
  created_event_seq INTEGER NOT NULL,
  updated_event_seq INTEGER NOT NULL,
  scope TEXT NOT NULL,
  category TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT,
  gist_text TEXT,
  occurred_at TEXT,
  occurred_ms INTEGER,
  occurred_end_ms INTEGER,
  recorded_at TEXT NOT NULL,
  recorded_ms INTEGER NOT NULL,
  valid_from TEXT,
  valid_from_ms INTEGER,
  valid_to TEXT,
  valid_to_ms INTEGER,
  sort_ms INTEGER NOT NULL,
  time_precision TEXT NOT NULL DEFAULT 'unknown',
  time_phrase TEXT,
  importance REAL NOT NULL DEFAULT 0.5 CHECK (importance >= 0.0 AND importance <= 1.0),
  emotional_salience REAL NOT NULL DEFAULT 0.0 CHECK (emotional_salience >= 0.0 AND emotional_salience <= 1.0),
  pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
  confidence REAL NOT NULL DEFAULT 0.8 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  sensitivity TEXT NOT NULL DEFAULT 'private',
  tags_json TEXT NOT NULL DEFAULT '[]',
  canonical_key TEXT,
  source_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active','pending','rejected','superseded','archived','stale','deleted','purged')),
  fidelity TEXT NOT NULL DEFAULT 'full'
    CHECK (fidelity IN ('full','summary','gist')),
  retention_score REAL NOT NULL DEFAULT 1.0,
  archived_at TEXT,
  last_recalled_at TEXT,
  recall_count INTEGER NOT NULL DEFAULT 0 CHECK (recall_count >= 0)
);

CREATE INDEX IF NOT EXISTS ix_items_scope_sort ON memory_items(scope, sort_ms DESC);
CREATE INDEX IF NOT EXISTS ix_items_current ON memory_items(scope, status, valid_to_ms);
CREATE INDEX IF NOT EXISTS ix_items_category ON memory_items(category, status);
CREATE INDEX IF NOT EXISTS ix_items_version_root ON memory_items(version_root_id, status);
CREATE INDEX IF NOT EXISTS ix_items_key ON memory_items(canonical_key, status);
CREATE INDEX IF NOT EXISTS ix_items_retention ON memory_items(scope, status, retention_score);
CREATE INDEX IF NOT EXISTS ix_items_status_created ON memory_items(status, created_event_seq);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
  item_id UNINDEXED,
  category UNINDEXED,
  terms,
  tag_terms,
  tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS memory_derivations (
  derived_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  source_fidelity TEXT NOT NULL DEFAULT 'full',
  PRIMARY KEY (derived_id, source_id)
);

CREATE INDEX IF NOT EXISTS ix_derivations_source ON memory_derivations(source_id);
CREATE INDEX IF NOT EXISTS ix_derivations_derived ON memory_derivations(derived_id);

CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  profile TEXT NOT NULL,
  started_at TEXT NOT NULL,
  last_active_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS maintenance_tasks (
  task_id TEXT PRIMARY KEY,
  task_type TEXT NOT NULL,
  target_id TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  claimed_at TEXT,
  completed_at TEXT
);

CREATE INDEX IF NOT EXISTS ix_maintenance_status ON maintenance_tasks(status, created_at);

INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1');
INSERT OR IGNORE INTO meta(key, value) VALUES ('fts_dict_hash', 'none');
