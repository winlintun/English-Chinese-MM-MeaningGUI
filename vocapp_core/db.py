"""SQLite connection helper (with foreign keys), migrations, backups, and breakdown DB ops."""
import contextlib
import hashlib
import os
import sqlite3

from vocapp_core.config import BACKUP_FILE, BACKUP_HASH_FILE, DB_FILE, resolve_setting
from vocapp_core.text_utils import (
    _HANZI_RE,
    _contextual_pinyin,
    _split_pinyin_syllables,
    normalize_chinese_entry,
    normalize_myanmar_text,
    split_chinese_entries,
)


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


def connect_db(db_path=None, timeout=30.0):
    """Open a SQLite connection to VocApp's DB with PRAGMA foreign_keys = ON."""
    path = db_path or current_db_file()
    conn = sqlite3.connect(path, timeout=timeout)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextlib.contextmanager
def db_session(db_path=None, timeout=30.0):
    """Context manager yielding a foreign-key-enabled SQLite connection."""
    conn = connect_db(db_path=db_path, timeout=timeout)
    try:
        yield conn
    finally:
        conn.close()


def _hanzi_glosses(conn):
    """Load the shared per-character dictionary: hanzi char -> info dict."""
    glosses = {}
    for row in conn.execute(
        "SELECT hanzi, simplified, pinyin, english, myanmar, reading_note, source FROM hanzi"
    ):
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
    glosses = _hanzi_glosses(conn)
    if word_ids is None:
        words = conn.execute(
            "SELECT id, chinese, breakdown_mode FROM words "
            "WHERE chinese IS NOT NULL AND chinese != ''"
        ).fetchall()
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


def load_word_breakdown(word_id):
    """Everything the breakdown dialog needs for one word."""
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
            rebuild_word_chars(conn, [word_id])
            conn.commit()
            rows = conn.execute(
                "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
                "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
                (word_id,),
            ).fetchall()
        return chinese, myanmar, mode, split_chinese_entries(chinese), rows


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
    try:
        os.chmod(current_db_file(), 0o600)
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
    """On startup: refresh vocabulary_backup.db only when the data changed."""
    backup_file, backup_hash_file = current_backup_files()
    try:
        with db_session() as conn:
            fingerprint = _db_data_fingerprint(conn)
            if os.path.exists(backup_hash_file):
                with open(backup_hash_file, "r", encoding="utf-8") as handle:
                    stored = handle.read().strip()
                if stored == fingerprint:
                    print("Database unchanged — backup is up to date")
                    return False
            destination = sqlite3.connect(backup_file)
            try:
                conn.backup(destination)
            finally:
                destination.close()
            with open(backup_hash_file, "w", encoding="utf-8") as handle:
                handle.write(fingerprint)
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
    """Create/migrate the database."""
    _harden_db_permissions()
    with db_session() as conn:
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
    if backup:
        backup_database_if_changed()
