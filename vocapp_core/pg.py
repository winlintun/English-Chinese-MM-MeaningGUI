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
  * provisioning         — missing_database_name()/ensure_database() for
                          the first run against a fresh server

The local SQLite file is never destroyed: it stays the offline fallback
copy (opened read-only while the server is unreachable).
"""
import queue
import re
import sqlite3
import threading
import urllib.parse

try:  # optional dependency — the app still runs without it
    import psycopg
    from psycopg import sql as pg_sql
except ImportError:  # pragma: no cover - exercised via mocks in tests
    psycopg = None
    pg_sql = None

__all__ = [
    "DatabaseError", "PgConnection", "translate_sql", "pg_backend_ready",
    "open_pg_connection", "close_pg_pools", "init_postgres_schema",
    "pg_word_count", "copy_sqlite_to_pg", "copy_pg_to_sqlite",
    "ensure_database", "missing_database_name",
]

# Fingerprint marker files stay next to the SQLite mirror file (db.py).
SCHEMA_VERSION = 6

_POSTGRES_SCHEMES = ("postgres://", "postgresql://")

# instr(col, ?) is SQLite; PostgreSQL spells it position(? in col).
_INSTR_RE = re.compile(r"\binstr\(\s*([A-Za-z_][\w.]*)\s*,\s*\?\s*\)")

# libpq's fatal message when the target database was never created.
_MISSING_DB_RE = re.compile(r'database "([^"]+)" does not exist')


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

    def __iter__(self):
        # Match sqlite3.Cursor so `for row in conn.execute(...)` works on PG.
        return (self._fix(row) for row in self._cursor)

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

    def __init__(self, conn, on_close=None):
        self._conn = conn
        self._on_close = on_close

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
        try:
            self._conn.commit()
        except psycopg.Error as exc:
            raise DatabaseError(str(exc)) from exc

    def rollback(self):
        try:
            self._conn.rollback()
        except psycopg.Error as exc:
            raise DatabaseError(str(exc)) from exc

    def close(self):
        if self._on_close is not None:
            release, self._on_close = self._on_close, None
            release(self._conn)
            return
        try:
            self._conn.close()
        except psycopg.Error:
            pass

    def cursor(self):
        return self._conn.cursor()


def _usable_url(url):
    return isinstance(url, str) and url.startswith(_POSTGRES_SCHEMES)


def is_postgres_url(url):
    """True when the URL points at a PostgreSQL server."""
    return _usable_url(url)


def missing_database_name(exc_text):
    """The database name from libpq's 'database "x" does not exist' fatal,
    or None when the failure is something else."""
    match = _MISSING_DB_RE.search(exc_text or "")
    return match.group(1) if match else None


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
        missing = missing_database_name(str(exc))
        if missing:
            return False, (
                'database "%s" does not exist on the server — create it '
                "first (createdb %s), or run migrate_sqlite_to_postgres.py "
                "which creates it when your user has CREATEDB rights"
                % (missing, missing))
        return False, str(exc)


def ensure_database(url, timeout=5):
    """CREATE DATABASE when the server is up but the target is missing.

    Returns (created, note): created is True right after creating the
    database; (False, "") when it already exists; (False, note) when it
    could not be created (no CREATEDB right, no access to the maintenance
    database) — the note then carries the manual fix.
    """
    if psycopg is None:
        return False, "psycopg is not installed"
    parsed = urllib.parse.urlparse(url)
    name = urllib.parse.unquote(parsed.path.lstrip("/"))
    if not name:
        return False, "no database name in the URL"
    admin_url = urllib.parse.urlunparse(parsed._replace(path="/postgres"))
    try:
        # CREATE DATABASE cannot run inside a transaction — autocommit it.
        with psycopg.connect(admin_url,
                             connect_timeout=max(1, int(timeout)),
                             autocommit=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
            ).fetchone()
            if exists:
                return False, ""
            conn.execute(
                pg_sql.SQL("CREATE DATABASE {}").format(
                    pg_sql.Identifier(name)))
            return True, ""
    except psycopg.Error as exc:
        return False, (
            "could not create the database — create it manually, e.g. "
            "sudo -u postgres createdb -O <your_pg_user> %s (%s)"
            % (name, exc))


_PG_POOL_MAX_IDLE = 4
_pg_pools = {}
_pg_pools_lock = threading.Lock()


def _pool_for(url):
    with _pg_pools_lock:
        pool = _pg_pools.get(url)
        if pool is None:
            pool = queue.LifoQueue(maxsize=_PG_POOL_MAX_IDLE)
            _pg_pools[url] = pool
        return pool


def _release_to_pool(url, raw_conn):
    """Return a clean, open connection to the idle pool or close it."""
    try:
        if getattr(raw_conn, "closed", False) or getattr(raw_conn, "broken", False):
            raw_conn.close()
            return
        # Ensure no open transaction leaks into the next borrower.
        try:
            raw_conn.rollback()
        except Exception:
            raw_conn.close()
            return
        _pool_for(url).put_nowait(raw_conn)
    except queue.Full:
        try:
            raw_conn.close()
        except Exception:
            pass
    except Exception:
        try:
            raw_conn.close()
        except Exception:
            pass


def close_pg_pools():
    """Close all idle pooled PostgreSQL connections (e.g. on fallback)."""
    with _pg_pools_lock:
        pools = list(_pg_pools.values())
        _pg_pools.clear()
    for pool in pools:
        while True:
            try:
                raw_conn = pool.get_nowait()
            except queue.Empty:
                break
            try:
                raw_conn.close()
            except Exception:
                pass


def open_pg_connection(url, timeout=10, pooled=True):
    """Open a translated PostgreSQL connection (reusing an idle pooled one)."""
    if psycopg is None:
        raise DatabaseError("psycopg is not installed")
    if pooled:
        pool = _pool_for(url)
        while True:
            try:
                raw_conn = pool.get_nowait()
            except queue.Empty:
                break
            if not getattr(raw_conn, "closed", False) and not getattr(raw_conn, "broken", False):
                return PgConnection(
                    raw_conn, on_close=lambda c: _release_to_pool(url, c))
            try:
                raw_conn.close()
            except Exception:
                pass
    try:
        raw_conn = psycopg.connect(url, connect_timeout=max(1, int(timeout)))
        on_close = (lambda c: _release_to_pool(url, c)) if pooled else None
        return PgConnection(raw_conn, on_close=on_close)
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
        "INSERT INTO word_chars (id, word_id, entry_index, position, hanzi, "
        "pinyin, english, myanmar, note) VALUES (?,?,?,?,?,?,?,?,?)",
        [tuple(row) for row in pg_conn.execute(
            "SELECT id, word_id, entry_index, position, hanzi, pinyin, "
            "english, myanmar, note FROM word_chars "
            "ORDER BY id").fetchall()],
    )
    for table in ("words", "hanzi", "word_chars"):
        src = pg_conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        dst = sqlite_conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        if src != dst:
            raise DatabaseError(
                "%s mirror incomplete: %d rows locally, %d expected"
                % (table, dst, src))
