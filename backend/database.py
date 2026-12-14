import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException


def uid():
    return uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS chats(
                id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS documents(
                id TEXT PRIMARY KEY, chat_id TEXT REFERENCES chats ON DELETE CASCADE,
                original_name TEXT, stored_name TEXT, file_size INTEGER, file_hash TEXT,
                page_count INTEGER DEFAULT 0, chunk_count INTEGER DEFAULT 0,
                status TEXT, created_at TEXT, UNIQUE(chat_id,file_hash));
            CREATE TABLE IF NOT EXISTS messages(
                id TEXT PRIMARY KEY, chat_id TEXT REFERENCES chats ON DELETE CASCADE,
                role TEXT, content TEXT, model TEXT, status TEXT, created_at TEXT);
            CREATE INDEX IF NOT EXISTS messages_by_chat ON messages(chat_id,created_at);
            CREATE TABLE IF NOT EXISTS message_sources(
                id INTEGER PRIMARY KEY, message_id TEXT REFERENCES messages ON DELETE CASCADE,
                number INTEGER, document_id TEXT REFERENCES documents ON DELETE SET NULL,
                document_name TEXT, page_number INTEGER, chunk_id TEXT, excerpt TEXT, distance REAL);
            CREATE INDEX IF NOT EXISTS sources_by_message ON message_sources(message_id);
            CREATE TABLE IF NOT EXISTS pending_chat_deletions(
                chat_id TEXT PRIMARY KEY REFERENCES chats ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS preferences(id INTEGER PRIMARY KEY, value TEXT);
            UPDATE messages SET status='stopped' WHERE status='generating';
            """)

    def rows(self, sql, params=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, params)]

    def execute(self, sql, params=()):
        with self.connect() as db:
            db.execute(sql, params)

    def record(self, table, key):
        assert table in {"chats", "documents"}
        rows = self.rows(f"SELECT * FROM {table} WHERE id=?", (key,))
        if not rows:
            raise HTTPException(404, "Запись не найдена")
        return rows[0]
