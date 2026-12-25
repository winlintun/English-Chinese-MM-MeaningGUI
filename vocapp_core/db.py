"""SQLite connection helper (with foreign keys), migrations, backups, breakdown DB ops.

Backend selection (home-server PostgreSQL primary, SQLite fallback):
  * ``VOCAPP_DATABASE_URL`` (or the ``vocapp.DATABASE_URL`` override in
    tests) selects a PostgreSQL server as the primary database.
  * An unreachable server switches every session to the local SQLite file
    in READ-ONLY mode, so the fallback copy never diverges.
  * No URL configured keeps the classic local-SQLite behaviour.
"""
import contextlib
import hashlib
import os
import sqlite3
import threading

from vocapp_core import pg as core_pg
from vocapp_core.config import BACKUP_FILE, BACKUP_HASH_FILE, DB_FILE, resolve_setting
from vocapp_core.pg import DatabaseError  # noqa: F401  (re-export for app code)
from vocapp_core.text_utils import (
    _HANZI_RE,
    _contextual_pinyin,
    _split_pinyin_syllables,
    normalize_chinese_entry,
    normalize_myanmar_text,
    split_chinese_entries,
)

# Seconds spent waiting for the home server before falling back.
PG_PROBE_TIMEOUT = 3.0
# Seconds for per-session PostgreSQL connections (LAN latency is fine,
# this only guards against a server dying mid-request).
PG_SESSION_TIMEOUT = 10

_NO_URL = object()

_backend_state = {
    "mode": "sqlite",     # "postgres" | "sqlite"
    "read_only": False,   # True only in offline fallback
    "url": "",            # active PostgreSQL URL ("" in SQLite mode)
    "reason": "",         # why the fallback was entered
}
_backend_lock = threading.Lock()
_fallback_lock = threading.Lock()


def _set_backend(mode, url="", read_only=False, reason=""):
    with _backend_lock:
        _backend_state.update(
            {"mode": mode, "url": url, "read_only": read_only, "reason": reason})


def current_backend():
    """Copy of the active backend state (mode / read_only / url / reason)."""
    with _backend_lock:
        return dict(_backend_state)


def db_read_only():
    """True while the offline fallback serves the local SQLite file."""
    with _backend_lock:
        return _backend_state["read_only"]


def current_database_url():
    """Active PostgreSQL URL (empty = classic local SQLite mode).

    Honour the ``vocapp.DATABASE_URL`` module override (tests, same
    pattern as DB_FILE) and otherwise read the environment fresh, so
    deployments can set it any time before launch.
    """
    override = resolve_setting("DATABASE_URL", _NO_URL)
    if override is not _NO_URL:
        return override or ""
    return os.environ.get("VOCAPP_DATABASE_URL") or ""


def current_db_file():
    """Return the active vocabulary database path."""
    return resolve_setting("DB_FILE", DB_FILE)


def current_backup_files():
    """Return (backup_db_path, backup_hash_path) aligned with current DB_FILE."""
    db_path = current_db_file()
    default_backup = db_path.replace(".db", "") + "_backup.db"
    backup_path = resolve_setting("BACKUP_FILE", BACKUP_FILE)
    # If DB_FILE was redirected (e.g. in tests) while BACKUP_FILE was not
    # explicitly redirected, derive the backup path from DB_FILE so tests
    # never touch the real vocabulary_backup.db.
    if db_path != DB_FILE and backup_path == BACKUP_FILE:
        backup_path = default_backup
    hash_path = resolve_setting("BACKUP_HASH_FILE", BACKUP_HASH_FILE)
    if backup_path != BACKUP_FILE and hash_path == BACKUP_HASH_FILE:
        hash_path = backup_path + ".sha256"
    return backup_path, hash_path


def connect_db(db_path=None, timeout=30.0, query_only=False):
    """Open a SQLite connection to VocApp's DB with PRAGMA foreign_keys = ON.

    ``query_only`` is used by the offline fallback so no session can ever
    modify the local mirror of the server data.
    """
    path = db_path or current_db_file()
    conn = sqlite3.connect(path, timeout=timeout)
    conn.execute("PRAGMA foreign_keys = ON")
    if query_only:
        conn.execute("PRAGMA query_only = ON")
    return conn


def _open_session(db_path=None, timeout=30.0):
    """Pick the connection for db_session: PostgreSQL primary, SQLite else."""
    if db_path is None:
        backend = current_backend()
        if backend["mode"] == "postgres":
            try:
                return core_pg.open_pg_connection(
                    backend["url"], timeout=PG_SESSION_TIMEOUT)
            except core_pg.DatabaseError as exc:
                # The server died since startup: degrade this and every
                # later session to the read-only fallback copy.
                _enter_fallback("session could not reach the server (%s)" % exc)
                return connect_db(query_only=True)
        if backend["read_only"]:
            return connect_db(query_only=True)
    return connect_db(db_path=db_path, timeout=timeout)


@contextlib.contextmanager
def db_session(db_path=None, timeout=30.0):
    """Context manager yielding the active backend's connection.

    An explicit ``db_path`` always opens that SQLite file (maintenance
    and copy engines); without one, the configured PostgreSQL backend
    serves the session, falling back to the local SQLite file —
    read-only when the server is unreachable.

    Uncommitted work is rolled back on any exception. A PostgreSQL
    failure mid-session degrades the backend to the read-only fallback
    before the error propagates (callers still see a sqlite3.Error).
    """
    conn = _open_session(db_path=db_path, timeout=timeout)
    try:
        yield conn
    except BaseException as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        if (isinstance(exc, core_pg.DatabaseError)
                and getattr(conn, "dialect", None) == "postgres"):
            _enter_fallback(
                "session failed talking to the server (%s)" % exc)
        raise
    finally:
        conn.close()


def insert_returning_id(conn, sql, params):
    """INSERT helper returning the new row id on both backends.

    SQLite uses cursor.lastrowid; PostgreSQL appends RETURNING id.
    """
    if getattr(conn, "dialect", None) == "postgres":
        row = conn.execute(sql + " RETURNING id", params).fetchone()
        if row is None:
            raise DatabaseError("INSERT did not return an id")
        return row[0]
    return conn.execute(sql, params).lastrowid


def _hanzi_glosses(conn, chars=None):
    """Load the shared per-character dictionary: hanzi char -> info dict.

    ``chars`` limits the lookup to the characters a single-word rebuild
    actually needs (the whole hanzi table is only read for full rebuilds).
    """
    base = ("SELECT hanzi, simplified, pinyin, english, myanmar, "
            "reading_note, source FROM hanzi")
    if chars is None:
        rows = conn.execute(base)
    else:
        wanted = sorted({ch for ch in chars if ch})
        if not wanted:
            return {}
        fetched = []
        for start in range(0, len(wanted), 500):
            chunk = wanted[start:start + 500]
            fetched.extend(conn.execute(
                base + " WHERE hanzi IN (%s)" % ",".join("?" * len(chunk)),
                chunk,
            ).fetchall())
        rows = fetched
    glosses = {}
    for row in rows:
        glosses[row[0]] = {
            "simplified": row[1] or "",
            "pinyin": row[2] or "",
            "english": row[3] or "",
            "myanmar": row[4] or "",
            "note": row[5] or "",
            "source": row[6] or "",
        }
    return glosses


def _entry_rows(entry, glosses, whole):
    """Compute the word_chars rows for one comma-separated entry."""
    core = entry["core"]
    hanzi_chars = _HANZI_RE.findall(core)
    if whole or len(hanzi_chars) <= 1:
        pinyin = entry["pinyin"] or "".join(_contextual_pinyin(hanzi_chars))
        info = glosses.get("".join(hanzi_chars)) or glosses.get(core) or {}
        return [
            (
                0,
                core,
                pinyin,
                info.get("english", ""),
                info.get("myanmar", ""),
                info.get("note", ""),
            )
        ]
    readings = _contextual_pinyin(hanzi_chars)
    stored = _split_pinyin_syllables(entry["pinyin"]) if entry["pinyin"] else []
    if len(stored) == len(hanzi_chars):
        readings = stored
    rows = []
    for position, char in enumerate(hanzi_chars):
        info = glosses.get(char, {})
        rows.append(
            (
                position,
                char,
                readings[position] if position < len(readings) else "",
                info.get("english", ""),
                info.get("myanmar", ""),
                info.get("note", ""),
            )
        )
    return rows


def rebuild_word_chars(conn, word_ids=None):
    """(Re)compute word_chars rows from words.chinese + the hanzi dictionary."""
    if word_ids is None:
        words = conn.execute(
            "SELECT id, chinese, breakdown_mode FROM words "
            "WHERE chinese IS NOT NULL AND chinese != ''"
        ).fetchall()
        glosses = _hanzi_glosses(conn)
    else:
        words = []
        for start in range(0, len(word_ids), 500):
            chunk = word_ids[start: start + 500]
            words.extend(
                conn.execute(
                    "SELECT id, chinese, breakdown_mode FROM words WHERE id IN (%s)"
                    % ",".join("?" * len(chunk)),
                    chunk,
                ).fetchall()
            )
        needed = set()
        for _word_id, chinese, _mode in words:
            for entry in split_chinese_entries(chinese or ""):
                chars = _HANZI_RE.findall(entry["core"])
                needed.update(chars)
                needed.add(entry["core"])
                needed.add("".join(chars))
        glosses = _hanzi_glosses(conn, needed)
    changed = 0
    for word_id, chinese, mode in words:
        computed = []
        for entry in split_chinese_entries(chinese):
            chars = _HANZI_RE.findall(entry["core"])
            whole = (mode == "whole") or (
                len(chars) > 1 and any(ch not in glosses for ch in chars)
            )
            for row in _entry_rows(entry, glosses, whole):
                computed.append((entry["entry_index"],) + row)
        existing = [
            tuple(v if v is not None else "" for v in row)
            for row in conn.execute(
                "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
                "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
                (word_id,),
            )
        ]
        if existing != computed:
            conn.execute("DELETE FROM word_chars WHERE word_id=?", (word_id,))
            conn.executemany(
                "INSERT INTO word_chars (word_id, entry_index, position, hanzi, "
                "pinyin, english, myanmar, note) VALUES (?,?,?,?,?,?,?,?)",
                [(word_id,) + row for row in computed],
            )
            changed += 1
    return changed


def _load_word_breakdown_once(word_id):
    with db_session() as conn:
        row = conn.execute(
            "SELECT chinese, myanmar, breakdown_mode FROM words WHERE id=?", (word_id,)
        ).fetchone()
        if not row or not (row[0] or "").strip():
            return None
        chinese, myanmar, mode = row[0], row[1] or "", row[2] or "auto"
        rows = conn.execute(
            "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
            "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
            (word_id,),
        ).fetchall()
        if not rows:
            try:
                rebuild_word_chars(conn, [word_id])
                conn.commit()
            except sqlite3.Error:
                # Read-only fallback (or a busy file): compute the breakdown
                # in memory so the view still works without persisting.
                # A dead PostgreSQL connection raises again here and is
                # handled by the retry wrapper below.
                chars = {
                    ch for entry in split_chinese_entries(chinese)
                    for ch in _HANZI_RE.findall(entry["core"])
                }
                glosses = _hanzi_glosses(conn, chars)
                rows = []
                for entry in split_chinese_entries(chinese):
                    chars_entry = _HANZI_RE.findall(entry["core"])
                    whole = (mode == "whole") or (
                        len(chars_entry) > 1
                        and any(ch not in glosses for ch in chars_entry)
                    )
                    for entry_row in _entry_rows(entry, glosses, whole):
                        rows.append((entry["entry_index"],) + entry_row)
            else:
                rows = conn.execute(
                    "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
                    "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
                    (word_id,),
                ).fetchall()
        return chinese, myanmar, mode, split_chinese_entries(chinese), rows


def load_word_breakdown(word_id):
    """Everything the breakdown dialog needs for one word.

    Retries once on the local fallback if the PostgreSQL session dies
    mid-request (``db_session`` has already switched backends).
    """
    was_read_only = db_read_only()
    try:
        return _load_word_breakdown_once(word_id)
    except core_pg.DatabaseError:
        if not was_read_only and db_read_only():
            return _load_word_breakdown_once(word_id)
        raise


def get_sound(word_id):
    """Stored MP3 bytes for a word row (or None)."""
    with db_session(timeout=30) as conn:
        row = conn.execute("SELECT sound FROM words WHERE id=?", (word_id,)).fetchone()
    return row[0] if row and row[0] else None


def store_sound(word_id, data):
    with db_session(timeout=30) as conn:
        conn.execute("UPDATE words SET sound=? WHERE id=?", (data, word_id))
        conn.commit()


def _harden_db_permissions():
    """Restrict the database file to the current user only."""
    for path in (current_db_file(), current_backup_files()[0]):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _db_data_fingerprint(conn):
    """SHA-256 over words, sounds count, word_chars, breakdown_mode, hanzi, and user_version."""
    hasher = hashlib.sha256()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    hasher.update(("user_version=%d" % version).encode("utf-8"))
    for row in conn.execute(
        "SELECT id, english, chinese, myanmar, category FROM words ORDER BY id"
    ):
        hasher.update(repr(row).encode("utf-8"))
    sound_count = conn.execute(
        "SELECT COUNT(*) FROM words WHERE sound IS NOT NULL"
    ).fetchone()[0]
    hasher.update(("sound=%d" % sound_count).encode("utf-8"))
    # Hash the actual audio bytes too: replacing audio without changing the
    # count must still refresh the backup.
    for word_id, data in conn.execute(
        "SELECT id, sound FROM words WHERE sound IS NOT NULL ORDER BY id"
    ):
        blob = bytes(data or b"")
        hasher.update(repr((word_id, len(blob))).encode("utf-8"))
        hasher.update(hashlib.sha256(blob).digest())
    for row in conn.execute(
        "SELECT word_id, entry_index, position, hanzi, pinyin, english, myanmar, note "
        "FROM word_chars ORDER BY word_id, entry_index, position"
    ):
        hasher.update(repr(row).encode("utf-8"))
    for row in conn.execute("SELECT id, breakdown_mode FROM words ORDER BY id"):
        hasher.update(repr(row).encode("utf-8"))
    for row in conn.execute(
        "SELECT hanzi, pinyin, english, myanmar, reading_note, source FROM hanzi ORDER BY hanzi"
    ):
        hasher.update(repr(row).encode("utf-8"))
    return hasher.hexdigest()


def backup_database_if_changed():
    """On startup: refresh vocabulary_backup.db only when the data changed.

    Always snapshots the local SQLite file (the offline fallback mirror
    when PostgreSQL is primary) — never the server, whose backups belong
    to the server's own tooling (pg_dump etc.).
    """
    backup_file, backup_hash_file = current_backup_files()
    try:
        conn = connect_db()
        try:
            fingerprint = _db_data_fingerprint(conn)
        finally:
            conn.close()
        if os.path.exists(backup_hash_file):
            with open(backup_hash_file, "r", encoding="utf-8") as handle:
                stored = handle.read().strip()
            if stored == fingerprint:
                print("Database unchanged — backup is up to date")
                return False
        destination = sqlite3.connect(backup_file)
        try:
            conn = connect_db()
            try:
                conn.backup(destination)
            finally:
                conn.close()
        finally:
            destination.close()
        with open(backup_hash_file, "w", encoding="utf-8") as handle:
            handle.write(fingerprint)
        for path in (backup_file, backup_hash_file):
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        print("Database changed — backup updated")
        return True
    except Exception as exc:
        print("Backup skipped (%s)" % exc)
        return False


def _migrate_myanmar_text(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 1:
        return
    rows = conn.execute("SELECT id, myanmar FROM words").fetchall()
    updated = 0
    for word_id, mm in rows:
        fixed = normalize_myanmar_text(mm)
        if fixed != (mm or ""):
            conn.execute("UPDATE words SET myanmar=? WHERE id=?", (fixed, word_id))
            updated += 1
    conn.execute("PRAGMA user_version=1")
    if updated:
        print("Normalized Myanmar text in %d row(s)" % updated)


def _migrate_chinese_text(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 2:
        return
    rows = conn.execute(
        "SELECT id, chinese FROM words WHERE chinese IS NOT NULL AND chinese != ''"
    ).fetchall()
    updated = 0
    samples = []
    for word_id, cn in rows:
        fixed = normalize_chinese_entry(cn)
        if fixed != (cn or ""):
            conn.execute("UPDATE words SET chinese=? WHERE id=?", (fixed, word_id))
            updated += 1
            if len(samples) < 8:
                samples.append((cn, fixed))
    conn.execute("PRAGMA user_version=2")
    if updated:
        print("Converted Chinese to Traditional + pinyin in %d row(s)" % updated)
        for old, new in samples:
            print("  %r -> %r" % (old, new))
    else:
        print("Chinese entries already use Traditional + pinyin (checked %d)" % len(rows))


def _migrate_sound_column(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 3:
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "sound" not in columns:
        conn.execute("ALTER TABLE words ADD COLUMN sound BLOB")
        print("Added sound column for word pronunciations")
    conn.execute("PRAGMA user_version=3")


def _migrate_chinese_chars(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 4:
        return
    conn.execute(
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
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS word_chars (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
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
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_word_chars_word ON word_chars(word_id)")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "breakdown_mode" not in columns:
        conn.execute("ALTER TABLE words ADD COLUMN breakdown_mode TEXT DEFAULT 'auto'")
    conn.execute("PRAGMA user_version=4")
    print("Added hanzi/word_chars tables and breakdown_mode column")


def _migrate_word_chars_maintenance(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    missing = [
        name
        for name in ("hanzi", "word_chars")
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    ]
    columns = {row[1] for row in conn.execute("PRAGMA table_info(words)").fetchall()}
    needs_repair = bool(missing) or "breakdown_mode" not in columns
    if needs_repair:
        if missing:
            print("breakdown tables missing (%s) — recreating" % ", ".join(missing))
        else:
            print("words.breakdown_mode missing — recreating")
        conn.execute("PRAGMA user_version=3")
        _migrate_chinese_chars(conn)
    elif version >= 5:
        return
    conn.execute("CREATE INDEX IF NOT EXISTS idx_word_chars_hanzi ON word_chars(hanzi)")
    conn.execute(
        "DELETE FROM word_chars WHERE NOT EXISTS "
        "(SELECT 1 FROM words WHERE words.id=word_chars.word_id)"
    )
    conn.execute("PRAGMA user_version=5")
    print("Added idx_word_chars_hanzi, cleaned orphan word_chars rows")


def _migrate_hanzi_sources(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 6:
        return
    changed = conn.execute(
        "UPDATE hanzi SET source='note' "
        "WHERE source='curated' AND COALESCE(myanmar,'')=''"
    ).rowcount
    conn.execute("PRAGMA user_version=6")
    print("Re-classified %d curated-but-empty hanzi row(s) as 'note'" % changed)


def init_db(backup=True):
    """Create/migrate the database and select the active backend.

    Returns True when the PostgreSQL backend is active. With a URL
    configured but the server unreachable, the local SQLite file serves
    reads only (writes blocked, backup untouched) until the next start.
    """
    url = current_database_url()
    if url:
        ok, reason = core_pg.pg_backend_ready(url, timeout=PG_PROBE_TIMEOUT)
        if ok:
            return _init_postgres(url, backup=backup)
        _enter_fallback(reason)
        return False
    _init_sqlite(backup=backup)
    _set_backend(mode="sqlite")
    return False


def _init_sqlite(backup=True):
    """Create/migrate the local SQLite database (classic mode)."""
    _harden_db_permissions()
    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS words (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                english TEXT NOT NULL,
                chinese TEXT DEFAULT '',
                myanmar TEXT NOT NULL
            )
            """
        )
        cur.execute("PRAGMA table_info(words)")
        columns = {row[1] for row in cur.fetchall()}
        if "category" not in columns:
            cur.execute("ALTER TABLE words ADD COLUMN category TEXT DEFAULT 'TOEIC'")
            cur.execute(
                "UPDATE words SET category='TOEIC' WHERE category IS NULL OR category=''"
            )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_words_english ON words (english)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_words_category ON words (category)")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA secure_delete=ON")
        _migrate_myanmar_text(conn)
        _migrate_chinese_text(conn)
        _migrate_sound_column(conn)
        _migrate_chinese_chars(conn)
        _migrate_word_chars_maintenance(conn)
        _migrate_hanzi_sources(conn)
        conn.commit()
    finally:
        conn.close()
    if backup:
        backup_database_if_changed()


def _enter_fallback(reason):
    """Offline fallback: local SQLite stays readable, never writable."""
    with _fallback_lock:
        if db_read_only():
            return
        core_pg.close_pg_pools()
        # Idempotent and cheap on an up-to-date file; it also prepares a
        # fresh clone's schema before the first read-only session.
        _init_sqlite(backup=False)
        _set_backend(mode="sqlite", read_only=True, reason=reason)
        print("PostgreSQL unreachable — serving the local SQLite file "
              "read-only (%s)" % reason)


def try_reconnect_postgres():
    """Re-probe PostgreSQL when currently in offline read-only fallback.

    Returns True when PostgreSQL is reachable and active again.
    """
    url = current_database_url()
    if not url:
        return False
    if not db_read_only() and current_backend()["mode"] == "postgres":
        return True
    ok, _reason = core_pg.pg_backend_ready(url, timeout=PG_PROBE_TIMEOUT)
    if not ok:
        return False
    with _fallback_lock:
        return _init_postgres(url, backup=False)


def _init_postgres(url, backup=True):
    """PostgreSQL primary: ensure schema, bootstrap data, refresh mirror."""
    pg_conn = core_pg.open_pg_connection(url)
    try:
        core_pg.init_postgres_schema(pg_conn)
        bootstrapped = False
        if core_pg.pg_word_count(pg_conn) == 0:
            bootstrapped = _bootstrap_from_sqlite(pg_conn)
        pg_conn.commit()
        _set_backend(mode="postgres", url=url)
        try:
            _refresh_sqlite_mirror(pg_conn, force=bootstrapped)
        except Exception as exc:
            print("SQLite mirror refresh skipped (%s)" % exc)
    finally:
        pg_conn.close()
    if backup:
        backup_database_if_changed()
    return True


def _bootstrap_from_sqlite(pg_conn):
    """Fill an empty server database from the local file (first launch)."""
    db_path = current_db_file()
    if not os.path.exists(db_path):
        return False
    src = connect_db(db_path=db_path)
    try:
        words = src.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        if not words:
            return False
        print("PostgreSQL database is empty — importing %d word(s) from %s"
              % (words, db_path))
        core_pg.copy_sqlite_to_pg(src, pg_conn)
        print("Import complete (words, hanzi, word_chars row counts verified)")
        return True
    finally:
        src.close()


def _mirror_marker_file():
    return current_db_file() + ".pg-mirror.sha256"


def _refresh_sqlite_mirror(pg_conn, force=False):
    """Rewrite the local SQLite file from PostgreSQL (offline fallback copy).

    A mirror whose content changed since the last sync (external curation
    tools write straight to the file) is never overwritten: push or mirror
    explicitly instead, so un-pushed edits cannot be lost silently.
    """
    db_path = current_db_file()
    marker_file = _mirror_marker_file()
    had_local = os.path.isfile(db_path) and os.path.getsize(db_path) > 0
    # A fresh clone (or an earlier failed refresh) has no usable schema yet:
    # create/migrate it so the fingerprint query works and the copy can land.
    _init_sqlite(backup=False)
    conn = connect_db(db_path=db_path)
    try:
        stored = None
        if os.path.exists(marker_file):
            with open(marker_file, "r", encoding="utf-8") as handle:
                stored = handle.read().strip()
        local_empty = all(
            conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0] == 0
            for table in ("words", "hanzi", "word_chars"))
        # No marker + an empty/absent local file is a virgin mirror, not a
        # dirty one: overwrite it with the server copy and arm the marker.
        fresh_mirror = stored is None and (not had_local or local_empty)
        if not force and not fresh_mirror:
            current = _db_data_fingerprint(conn)
            if stored != current:
                print("Local SQLite file changed since the last sync — mirror "
                      "refresh skipped (run migrate_sqlite_to_postgres.py "
                      "--push or --mirror to reconcile)")
                return False
        core_pg.copy_pg_to_sqlite(pg_conn, conn)
        conn.commit()
        with open(marker_file, "w", encoding="utf-8") as handle:
            handle.write(_db_data_fingerprint(conn))
        print("SQLite fallback mirror refreshed from PostgreSQL")
        return True
    finally:
        conn.close()


def mirror_postgres_to_sqlite(url=None, force=False):
    """Rewrite the local fallback copy from the server (manual mirror).

    The dirty-mirror guard applies unless ``force``: a locally changed
    file is never overwritten silently.
    """
    url = url or current_database_url()
    if not url:
        raise DatabaseError("no VOCAPP_DATABASE_URL configured")
    pg_conn = core_pg.open_pg_connection(url)
    try:
        return _refresh_sqlite_mirror(pg_conn, force=force)
    finally:
        pg_conn.close()


def push_sqlite_mirror_to_postgres(url=None):
    """Push local SQLite edits up to the server, then re-arm the mirror.

    Use after running the offline curation/import scripts (they write the
    SQLite file directly) so their changes reach the primary database.
    """
    url = url or current_database_url()
    if not url:
        raise DatabaseError("no VOCAPP_DATABASE_URL configured")
    pg_conn = core_pg.open_pg_connection(url)
    try:
        db_path = current_db_file()
        src = connect_db(db_path=db_path)
        try:
            core_pg.copy_sqlite_to_pg(src, pg_conn)
        finally:
            src.close()
        pg_conn.commit()
        conn = connect_db(db_path=db_path)
        try:
            with open(_mirror_marker_file(), "w", encoding="utf-8") as handle:
                handle.write(_db_data_fingerprint(conn))
        finally:
            conn.close()
        print("Local data pushed to PostgreSQL")
        return True
    finally:
        pg_conn.close()
