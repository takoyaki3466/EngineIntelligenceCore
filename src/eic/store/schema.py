"""SQLite schema (requirements 3.1) plus the P2 search tables."""

SCHEMA_VERSION = "2"

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY,
    engine TEXT NOT NULL,
    kind TEXT NOT NULL,
    uri TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_path TEXT NOT NULL,
    line_start INTEGER NOT NULL DEFAULT 0,
    line_end INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL DEFAULT '',
    attrs_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nodes_source ON nodes(source_path);
CREATE INDEX IF NOT EXISTS idx_nodes_name ON nodes(name);
CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);

CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY,
    src_id INTEGER NOT NULL,
    dst_id INTEGER,
    rel TEXT NOT NULL,
    confidence TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    attrs_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id);

CREATE TABLE IF NOT EXISTS props (
    id INTEGER PRIMARY KEY,
    node_id INTEGER NOT NULL,
    prop_key TEXT NOT NULL,
    value_text TEXT NOT NULL,
    is_override INTEGER NOT NULL DEFAULT 0,
    origin_node_id INTEGER,
    origin_uri TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_props_node ON props(node_id);

CREATE TABLE IF NOT EXISTS chunks_vec (
    node_id INTEGER PRIMARY KEY,
    unit_text TEXT NOT NULL,
    model_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    embedding_blob BLOB,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS query_logs (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    intent TEXT NOT NULL,
    route_used TEXT NOT NULL,
    returned_ids_json TEXT NOT NULL DEFAULT '[]',
    l3_opened_ids_json TEXT NOT NULL DEFAULT '[]',
    retried INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0,
    feedback_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_units (
    node_id INTEGER PRIMARY KEY,
    unit_hash TEXT NOT NULL,
    unit_text TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(uri, name, unit_text, tokenize='trigram');

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

TABLES = (
    "nodes",
    "edges",
    "props",
    "chunks_vec",
    "search_units",
    "nodes_fts",
    "query_logs",
    "meta",
)
# Dropped and rebuilt when an older schema is opened (query_logs, meta and chunks_vec survive;
# vectors are reused by content hash).
REBUILT = ("nodes", "edges", "props", "search_units", "nodes_fts")
