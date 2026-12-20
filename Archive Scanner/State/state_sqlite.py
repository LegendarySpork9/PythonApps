# Load libraries
import logging
import os
import sqlite3
import time
from datetime import datetime

from State import StateBackend

logger = logging.getLogger("archive_scanner.state_sqlite")

RETRY_DELAY_SECONDS = 5
ID_CAP_PER_TAG = 10_000

SCHEMA_SQL = """\
CREATE TABLE IF NOT EXISTS ScannerTag (
    Id INTEGER PRIMARY KEY AUTOINCREMENT,
    Tag TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS SeenWorks (
    Id INTEGER PRIMARY KEY AUTOINCREMENT,
    ScannerTagId INTEGER NOT NULL REFERENCES ScannerTag(Id),
    WorkId INTEGER NOT NULL,
    DateAdded TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(ScannerTagId, WorkId)
);

CREATE INDEX IF NOT EXISTS IX_SeenWorks_ScannerTagId
    ON SeenWorks(ScannerTagId);

CREATE TABLE IF NOT EXISTS ScannerState (
    ScannerTagId INTEGER PRIMARY KEY REFERENCES ScannerTag(Id),
    LastScan TEXT NOT NULL
);
"""

MIGRATION_SQL = """\
INSERT OR IGNORE INTO ScannerTag (Tag)
    SELECT DISTINCT ScannerTag FROM SeenWorks_Old;

INSERT OR IGNORE INTO ScannerTag (Tag)
    SELECT DISTINCT ScannerTag FROM ScannerState_Old
    WHERE ScannerTag NOT IN (SELECT Tag FROM ScannerTag);

INSERT INTO SeenWorks (ScannerTagId, WorkId, DateAdded)
    SELECT t.Id, w.WorkId, w.DateAdded
    FROM SeenWorks_Old w
    JOIN ScannerTag t ON t.Tag = w.ScannerTag;

INSERT INTO ScannerState (ScannerTagId, LastScan)
    SELECT t.Id, s.LastScan
    FROM ScannerState_Old s
    JOIN ScannerTag t ON t.Tag = s.ScannerTag;

DROP TABLE SeenWorks_Old;
DROP TABLE ScannerState_Old;
"""


class SqliteStateBackend(StateBackend):
    def __init__(self, db_path: str):
        self._db_path = db_path
        self._ensure_schema()

    # Gets a database connection
    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    # Creates the database schema, migrating from the old layout if needed
    def _ensure_schema(self) -> None:
        db_dir = os.path.dirname(self._db_path)

        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, exist_ok=True)

        conn = self._execute_with_retry(self._get_connection)

        try:
            if self._needs_migration(conn):
                self._migrate(conn)

            else:
                conn.executescript(SCHEMA_SQL)

            conn.commit()

        finally:
            conn.close()

    # Checks whether the database has the old schema that needs migrating
    @staticmethod
    def _needs_migration(conn: sqlite3.Connection) -> bool:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='SeenWorks'"
        )

        if cursor.fetchone() is None:
            return False

        cursor = conn.execute("PRAGMA table_info(SeenWorks)")
        columns = {row[1] for row in cursor.fetchall()}

        return "ScannerTag" in columns and "ScannerTagId" not in columns

    # Migrates from the old string-based schema to the normalised schema
    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        logger.info("Migrating SQLite database to normalised schema")

        conn.execute("ALTER TABLE SeenWorks RENAME TO SeenWorks_Old")
        conn.execute("ALTER TABLE ScannerState RENAME TO ScannerState_Old")
        conn.executescript(SCHEMA_SQL)
        conn.executescript(MIGRATION_SQL)

        logger.info("SQLite migration complete")

    # Executes a database operation with retry on lock
    def _execute_with_retry(self, operation, *args):
        try:
            return operation(*args)

        except sqlite3.OperationalError as e:
            if "database is locked" in str(e):
                logger.warning(
                    "Database locked, retrying in %d seconds", RETRY_DELAY_SECONDS
                )
                time.sleep(RETRY_DELAY_SECONDS)
                return operation(*args)
            raise

    # Gets or creates a ScannerTag row for a key, returning its Id
    @staticmethod
    def _get_or_create_tag_id(conn: sqlite3.Connection, key: str) -> int:
        cursor = conn.execute(
            "SELECT Id FROM ScannerTag WHERE Tag = ?", (key,)
        )
        row = cursor.fetchone()

        if row is not None:
            return row[0]

        cursor = conn.execute(
            "INSERT INTO ScannerTag (Tag) VALUES (?)", (key,)
        )
        return cursor.lastrowid

    # Loads seen work IDs for a key
    def load(self, key: str) -> list[int]:
        def _query():
            conn = self._get_connection()

            try:
                cursor = conn.execute(
                    "SELECT w.WorkId FROM SeenWorks w "
                    "JOIN ScannerTag t ON t.Id = w.ScannerTagId "
                    "WHERE t.Tag = ? ORDER BY w.Id",
                    (key,),
                )
                return [row[0] for row in cursor.fetchall()]

            finally:
                conn.close()

        return self._execute_with_retry(_query)

    # Saves seen work IDs for a key
    def save(self, key: str, work_ids: list[int]) -> None:
        def _write():
            conn = self._get_connection()

            try:
                tag_id = self._get_or_create_tag_id(conn, key)

                conn.execute(
                    "DELETE FROM SeenWorks WHERE ScannerTagId = ?", (tag_id,)
                )
                conn.executemany(
                    "INSERT INTO SeenWorks (ScannerTagId, WorkId) VALUES (?, ?)",
                    [(tag_id, wid) for wid in work_ids],
                )
                conn.commit()

            finally:
                conn.close()

        self._execute_with_retry(_write)

    # Adds new work IDs to the existing set
    def add_works(self, key: str, new_ids: list[int]) -> None:
        def _insert():
            conn = self._get_connection()

            try:
                tag_id = self._get_or_create_tag_id(conn, key)

                conn.executemany(
                    "INSERT OR IGNORE INTO SeenWorks (ScannerTagId, WorkId) VALUES (?, ?)",
                    [(tag_id, wid) for wid in new_ids],
                )
                conn.execute(
                    "DELETE FROM SeenWorks WHERE ScannerTagId = ? AND Id NOT IN "
                    "(SELECT Id FROM SeenWorks WHERE ScannerTagId = ? ORDER BY Id DESC LIMIT ?)",
                    (tag_id, tag_id, ID_CAP_PER_TAG),
                )
                conn.commit()

            finally:
                conn.close()

        self._execute_with_retry(_insert)

    # Gets all stored keys
    def get_all_keys(self) -> list[str]:
        def _query():
            conn = self._get_connection()

            try:
                cursor = conn.execute(
                    "SELECT DISTINCT t.Tag FROM ScannerTag t "
                    "JOIN SeenWorks w ON w.ScannerTagId = t.Id "
                    "ORDER BY t.Tag"
                )
                return [row[0] for row in cursor.fetchall()]

            finally:
                conn.close()

        return self._execute_with_retry(_query)

    # Gets the last scan timestamp for a key
    def get_last_scan(self, key: str) -> datetime | None:
        def _query():
            conn = self._get_connection()

            try:
                cursor = conn.execute(
                    "SELECT s.LastScan FROM ScannerState s "
                    "JOIN ScannerTag t ON t.Id = s.ScannerTagId "
                    "WHERE t.Tag = ?",
                    (key,),
                )
                row = cursor.fetchone()
                return datetime.fromisoformat(row[0]) if row else None

            finally:
                conn.close()

        return self._execute_with_retry(_query)

    # Sets the last scan timestamp for a key
    def set_last_scan(self, key: str, timestamp: datetime) -> None:
        def _write():
            conn = self._get_connection()
            
            try:
                tag_id = self._get_or_create_tag_id(conn, key)

                conn.execute(
                    "INSERT OR REPLACE INTO ScannerState (ScannerTagId, LastScan) VALUES (?, ?)",
                    (tag_id, timestamp.isoformat()),
                )
                conn.commit()

            finally:
                conn.close()

        self._execute_with_retry(_write)
