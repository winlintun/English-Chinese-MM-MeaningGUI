"""PostgreSQL backend for VocApp's home-server database.

VocApp keeps its raw-SQL style (no ORM, per AGENTS.md): this module adapts
the existing SQLite queries to PostgreSQL instead of rewriting the app.

Pieces:
  * translate_sql()      — minimal dialect translation (?, instr())
  * PgConnection         — makes a psycopg connection behave like the
                          sqlite3 connections the rest of the app uses
                          (? placeholders, tuple rows, bytes for BYTEA,
                          failures raised as sqlite3.Error subclasses)
  * schema DDL           — the PostgreSQL twin of the SQLite schema
                          (migrations are already applied at version 6)
  * copy engines         — full-sync SQLite -> PostgreSQL (bootstrap and
                          push) and PostgreSQL -> SQLite (fallback mirror)

The local SQLite file is never destroyed: it stays the offline fallback
copy (opened read-only while the server is unreachable).
"""
import re
import sqlite3

try:  # optional dependency — the app still runs without it
    import psycopg
except ImportError:  # pragma: no cover - exercised via mocks in tests
    psycopg = None

__all__ = [
    "DatabaseError", "PgConnection", "translate_sql", "pg_backend_ready",
    "open_pg_connection", "init_postgres_schema", "pg_word_count",
    "copy_sqlite_to_pg", "copy_pg_to_sqlite",
]

# Fingerprint marker files stay next to the SQLite mirror file (db.py).
SCHEMA_VERSION = 6

_POSTGRES_SCHEMES = ("postgres://", "postgresql://")

# instr(col, ?) is SQLite; PostgreSQL spells it position(? in col).
_INSTR_RE = re.compile(r"\binstr\(\s*([A-Za-z_][\w.]*)\s*,\s*\?\s*\)")


class DatabaseError(sqlite3.Error):
    """PostgreSQL failure surfacing through the app's sqlite3.Error handlers.

    GUI and web code catch sqlite3.Error around every write; subclassing it
    keeps those handlers working unchanged on the PostgreSQL backend.
    """


def translate_sql(sql):
    """SQLite SQL -> PostgreSQL SQL for the app's query set.

    Three differences exist in this code base: ``?`` placeholders,
    ``instr()``, and a literal ``%`` in the SQL text (psycopg reserves %
    for placeholders, so literals must be doubled). LIKE patterns live in
    parameters (never in the SQL text), so wildcard behaviour stays
    identical on both backends.
    """
    sql = _INSTR_RE.sub(lambda m: "position(? in %s)" % m.group(1), sql)
    sql = sql.replace("%", "%%")
    return sql.replace("?", "%s")


class _CursorAdapter:
    """Cursor whose rows look like sqlite3 rows (tuples of plain values)."""

    def __init__(self, cursor):
        self._cursor = cursor

    @staticmethod
    def _fix(row):
        if row is None:
            return None
        # psycopg returns BYTEA (words.sound) as memoryview; the app expects
        # bytes (len(), file writes, mirror inserts).
        return tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)

    def fetchone(self):
        return self._fix(self._cursor.fetchone())

    def fetchall(self):
        return [self._fix(row) for row in self._cursor.fetchall()]

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def close(self):
        self._cursor.close()


class PgConnection:
    """sqlite3-like facade over a psycopg connection.

    execute()/executemany() translate the dialect; everything else passes
    through. cursor() returns a RAW psycopg cursor (no translation) for
    maintenance code that speaks native PostgreSQL.
    """

    dialect = "postgres"

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        try:
            cursor = self._conn.execute(translate_sql(sql), tuple(params))
        except psycopg.Error as exc:
            raise DatabaseError(str(exc)) from exc
        return _CursorAdapter(cursor)

    def executemany(self, sql, seq):
        try:
            cursor = self._conn.cursor()
            # psycopg3 keeps executemany on the cursor, not the connection.
            cursor.executemany(
                translate_sql(sql), [tuple(params) for params in seq])
        except psycopg.Error as exc:
            raise DatabaseError(str(exc)) from exc
        return _CursorAdapter(cursor)

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()

    def cursor(self):
        return self._conn.cursor()


def _usable_url(url):
    return isinstance(url, str) and url.startswith(_POSTGRES_SCHEMES)


def is_postgres_url(url):
    """True when the URL points at a PostgreSQL server."""
    return _usable_url(url)


def pg_backend_ready(url, timeout=3):
    """(reachable, reason) — probe the home server without crashing startup."""
    if psycopg is None:
        return False, "psycopg is not installed"
    if not _usable_url(url):
        return False, "unsupported URL scheme (use postgresql://...)"
    try:
        with psycopg.connect(url, connect_timeout=max(1, int(timeout))):
            pass
        return True, ""
    except Exception as exc:  # psycopg.Error, OSError, libpq messages…
        return False, str(exc)


def open_pg_connection(url, timeout=10):
    """Open a translated PostgreSQL connection or raise DatabaseError."""
    if psycopg is None:
        raise DatabaseError("psycopg is not installed")
    try:
        return PgConnection(psycopg.connect(url, connect_timeout=max(1, int(timeout))))
    except psycopg.Error as exc:
        raise DatabaseError(str(exc)) from exc


_PG_DDL = (
    """
    CREATE TABLE IF NOT EXISTS words (
        id             INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        english        TEXT NOT NULL,
        chinese        TEXT DEFAULT '',
        myanmar        TEXT NOT NULL,
        category       TEXT DEFAULT 'TOEIC',
        sound          BYTEA,
        breakdown_mode TEXT DEFAULT 'auto'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_words_english ON words (english)",
    "CREATE INDEX IF NOT EXISTS idx_words_category ON words (category)",
    """
    CREATE TABLE IF NOT EXISTS hanzi (
        hanzi        TEXT PRIMARY KEY,
        simplified   TEXT,
        pinyin       TEXT,
        english      TEXT,
        myanmar      TEXT,
        reading_note TEXT,
        source       TEXT DEFAULT 'cedict',
        updated_at   TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS word_chars (
        id          INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        word_id     INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
        entry_index INTEGER NOT NULL,
        position    INTEGER NOT NULL,
        hanzi       TEXT NOT NULL,
        pinyin      TEXT,
        english     TEXT,
        myanmar     TEXT,
        note        TEXT,
        UNIQUE(word_id, entry_index, position)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_word_chars_word ON word_chars(word_id)",
    "CREATE INDEX IF NOT EXISTS idx_word_chars_hanzi ON word_chars(hanzi)",
    """
    CREATE TABLE IF NOT EXISTS vocapp_meta (
        key   TEXT PRIMARY KEY,
        value TEXT
    )
    """,
    "INSERT INTO vocapp_meta (key, value) VALUES ('user_version', %s) "
    "ON CONFLICT (key) DO NOTHING" % SCHEMA_VERSION,
)


def init_postgres_schema(pg_conn):
    """Create the schema idempotently (the twin of SQLite version 6)."""
    for statement in _PG_DDL:
        pg_conn.execute(statement)


def pg_word_count(pg_conn):
    return pg_conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]


def _fix_sequences(pg_conn):
    """Keep identity sequences ahead of copied explicit ids."""
    pg_conn.execute(
        "SELECT setval(pg_get_serial_sequence('words', 'id'), "
        "GREATEST((SELECT COALESCE(MAX(id), 1) FROM words), 1), true)")
    pg_conn.execute(
        "SELECT setval(pg_get_serial_sequence('word_chars', 'id'), "
        "GREATEST((SELECT COALESCE(MAX(id), 1) FROM word_chars), 1), true)")


def copy_sqlite_to_pg(sqlite_conn, pg_conn):
    """Full sync SQLite -> PostgreSQL (bootstrap + push engine).

    The server tables are truncated and reloaded, then row counts are
    verified. Ids are preserved; identity sequences follow the max id.
    """
    # Fail fast instead of hanging when another session (web request,
    # second copy run) holds conflicting table locks.
    pg_conn.execute("SET lock_timeout = '10s'")
    pg_conn.execute("TRUNCATE TABLE word_chars, hanzi, words "
                    "RESTART IDENTITY CASCADE")
    copies = (
        # (table, SQLite columns, INSERT head with ? placeholders, order by)
        ("words",
         "id, english, chinese, myanmar, category, sound, breakdown_mode",
         "INSERT INTO words (id, english, chinese, myanmar, category, "
         "sound, breakdown_mode) OVERRIDING SYSTEM VALUE",
         "id"),
        ("hanzi",
         "hanzi, simplified, pinyin, english, myanmar, reading_note, "
         "source, updated_at",
         "INSERT INTO hanzi",
         "hanzi"),
        ("word_chars",
         "id, word_id, entry_index, position, hanzi, pinyin, english, "
         "myanmar, note",
         "INSERT INTO word_chars (id, word_id, entry_index, position, "
         "hanzi, pinyin, english, myanmar, note) OVERRIDING SYSTEM VALUE",
         "id"),
    )
    for table, columns, insert_head, order_by in copies:
        rows = sqlite_conn.execute(
            "SELECT %s FROM %s ORDER BY %s" % (columns, table, order_by)
        ).fetchall()
        if not rows:
            continue
        # ? placeholders everywhere — the wrapper owns the dialect.
        placeholders = ", ".join(["?"] * len(rows[0]))
        pg_conn.executemany(
            "%s VALUES (%s)" % (insert_head, placeholders),
            [tuple(row) for row in rows],
        )
    _fix_sequences(pg_conn)
    # Verify: a short copy is a corrupt copy.
    for table in ("words", "hanzi", "word_chars"):
        src = sqlite_conn.execute(
            "SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        dst = pg_conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        if src != dst:
            raise DatabaseError(
                "%s copy incomplete: %d rows on the server, %d expected"
                % (table, dst, src))


def copy_pg_to_sqlite(pg_conn, sqlite_conn):
    """Full sync PostgreSQL -> SQLite (the offline fallback mirror)."""
    # Reads may briefly queue behind another session's exclusive lock —
    # cap the wait instead of hanging a startup.
    pg_conn.execute("SET lock_timeout = '10s'")
    sqlite_conn.execute("DELETE FROM word_chars")
    sqlite_conn.execute("DELETE FROM hanzi")
    sqlite_conn.execute("DELETE FROM words")
    sqlite_conn.executemany(
        "INSERT INTO words (id, english, chinese, myanmar, category, sound, "
        "breakdown_mode) VALUES (?,?,?,?,?,?,?)",
        [tuple(row) for row in pg_conn.execute(
            "SELECT id, english, chinese, myanmar, category, sound, "
            "breakdown_mode FROM words ORDER BY id").fetchall()],
    )
    sqlite_conn.executemany(
        "INSERT INTO hanzi (hanzi, simplified, pinyin, english, myanmar, "
        "reading_note, source, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        [tuple(row) for row in pg_conn.execute(
            "SELECT hanzi, simplified, pinyin, english, myanmar, "
            "reading_note, source, updated_at FROM hanzi "
            "ORDER BY hanzi").fetchall()],
    )
    sqlite_conn.executemany(
        "INSERT INTO word_chars (word_id, entry_index, position, hanzi, "
        "pinyin, english, myanmar, note) VALUES (?,?,?,?,?,?,?,?)",
        [tuple(row) for row in pg_conn.execute(
            "SELECT word_id, entry_index, position, hanzi, pinyin, english, "
            "myanmar, note FROM word_chars "
            "ORDER BY word_id, entry_index, position").fetchall()],
    )
