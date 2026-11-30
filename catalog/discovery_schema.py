"""Добавления к версии 1. Существующие таблицы каталога сохраняются."""

TABLES = (
    """CREATE TABLE discovery_runs (
        id INTEGER PRIMARY KEY, topic TEXT NOT NULL, provider TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, finished INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE findings (
        id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES discovery_runs,
        url TEXT NOT NULL, title TEXT NOT NULL, snippet TEXT NOT NULL,
        UNIQUE(run_id, url)
    )""",
    """CREATE TABLE discovery_queries (
        id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES discovery_runs,
        query TEXT NOT NULL, purpose TEXT NOT NULL,
        parent_id INTEGER REFERENCES findings, outcome TEXT NOT NULL, error TEXT
    )""",
    """CREATE TABLE query_hits (
        query_id INTEGER NOT NULL REFERENCES discovery_queries,
        finding_id INTEGER NOT NULL REFERENCES findings,
        PRIMARY KEY(query_id, finding_id)
    )""",
    """CREATE TABLE finding_links (
        finding_id INTEGER NOT NULL REFERENCES findings,
        case_id INTEGER NOT NULL REFERENCES cases, kind TEXT NOT NULL,
        PRIMARY KEY(finding_id, case_id, kind)
    )""",
    """CREATE TABLE discovery_imports (
        selection TEXT PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases
    )""",
)
