-- Migration 003: optional vector index storage.
-- Vectors are derived data and can be deleted/rebuilt at any time.

CREATE TABLE IF NOT EXISTS memory_vectors (
  item_id TEXT PRIMARY KEY,
  model TEXT NOT NULL,
  dim INTEGER NOT NULL,
  vector_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_vectors_model ON memory_vectors(model);
