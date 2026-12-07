PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inbox(
 id INTEGER PRIMARY KEY AUTOINCREMENT, request_key TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'queued', command TEXT, receipt TEXT, error TEXT,
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_requests(
 request_key TEXT PRIMARY KEY, tool TEXT NOT NULL, args TEXT NOT NULL, digest TEXT NOT NULL,
 receipt TEXT, state TEXT NOT NULL DEFAULT 'pending_receipt', error TEXT,
 notified TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS commitments(
 id TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS local_writes(
 request_key TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watches(
 id TEXT PRIMARY KEY, last_event TEXT, last_message TEXT
);
PRAGMA user_version=1;
