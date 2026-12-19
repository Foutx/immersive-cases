"""Хранилище исследовательского каталога на SQLite."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from .discovery_schema import TABLES as DISCOVERY_TABLES


DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "data" / "catalog.sqlite3"
SCHEMA_VERSION = 3

SCHEMA = (
    """
    CREATE TABLE cases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL CHECK (trim(title) <> ''),
        initial_lead TEXT NOT NULL CHECK (trim(initial_lead) <> ''),
        venue TEXT,
        city TEXT,
        country TEXT,
        creator TEXT,
        mechanic TEXT,
        insight TEXT,
        application_conditions TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE sources (
        id INTEGER PRIMARY KEY,
        case_id INTEGER NOT NULL REFERENCES cases(id),
        url TEXT NOT NULL CHECK (trim(url) <> ''),
        evidence TEXT,
        UNIQUE (case_id, url)
    )
    """,
    """
    CREATE TABLE videos (
        id INTEGER PRIMARY KEY,
        case_id INTEGER NOT NULL REFERENCES cases(id),
        url TEXT NOT NULL CHECK (trim(url) <> ''),
        start_seconds INTEGER CHECK (typeof(start_seconds) IN ('null', 'integer') AND start_seconds >= 0),
        end_seconds INTEGER CHECK (end_seconds IS NULL OR
            (typeof(end_seconds) = 'integer' AND start_seconds IS NOT NULL AND end_seconds > start_seconds)),
        match_evidence TEXT,
        checked_at TEXT,
        UNIQUE (case_id, url)
    )
    """,
    """
    CREATE TABLE search_attempts (
        id INTEGER PRIMARY KEY,
        case_id INTEGER NOT NULL REFERENCES cases(id),
        lead TEXT NOT NULL CHECK (trim(lead) <> ''),
        method TEXT NOT NULL CHECK (trim(method) <> ''),
        outcome TEXT NOT NULL CHECK (outcome IN ('found', 'no_result')),
        result_note TEXT,
        attempted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE curator_decisions (
        id INTEGER PRIMARY KEY,
        case_id INTEGER NOT NULL REFERENCES cases(id),
        decision TEXT NOT NULL CHECK (decision IN ('accepted', 'needs_work')),
        rationale TEXT NOT NULL CHECK (trim(rationale) <> ''),
        decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
)


@contextmanager
def open_catalog(path=DEFAULT_DATABASE):
    """Открыть базу, создать схему при первом запуске и атомарно сохранить изменения."""
    database = Path(path)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database, timeout=30)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in SCHEMA:
                    connection.execute(statement)
                version = 1
            if version == 1:
                for statement in DISCOVERY_TABLES:
                    connection.execute(statement)
                version = 2
            if version == 2:
                connection.execute("""
                    CREATE TABLE photos (
                        id INTEGER PRIMARY KEY,
                        case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                        url TEXT NOT NULL CHECK(trim(url) <> ''),
                        preview BLOB,
                        UNIQUE(case_id, url)
                    )
                """)
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version != SCHEMA_VERSION:
                raise ValueError(f"Неподдерживаемая версия базы: {version}")
        with connection:
            yield connection
    finally:
        connection.close()


if __name__ == "__main__":
    with open_catalog():
        print(DEFAULT_DATABASE)
