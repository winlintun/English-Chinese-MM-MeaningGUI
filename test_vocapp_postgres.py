"""TDD tests for the home-server PostgreSQL backend + offline SQLite fallback.

Covers the approved plan (CEO decision):
  * VOCAPP_DATABASE_URL selects a PostgreSQL home server as the primary DB
  * when the server is unreachable the app falls back to the local SQLite
    file in READ-ONLY mode (no divergence risk)
  * both GUI and web keep working; writes are blocked while offline

No real PostgreSQL server is needed for the default test run: the wrapper is
exercised against a fake connection, and the fallback path against an
unreachable port. Set VOCAPP_TEST_PG_URL to a live server to also run the
end-to-end integration class.

Run with:
    QT_QPA_PLATFORM=offscreen .env/bin/python -m unittest discover -v
"""
import os
import sqlite3
import unittest
import urllib.parse
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import vocapp  # noqa: E402
from test_vocapp import _TempDbMixin, _qt_app  # noqa: E402

from vocapp_core import db as core_db  # noqa: E402
from vocapp_core import pg as core_pg  # noqa: E402


_UNREACHABLE_URL = "postgresql://vocapp:vocapp@127.0.0.1:1/vocapp"


class _FakeCursor:
    """Minimal psycopg-like cursor recording executed statements.

    The record list is shared with the owning connection so tests can read
    ``fake.cursor().executed`` no matter which cursor ran the statement.
    """

    def __init__(self, owner, error=None):
        self.owner = owner
        self.executed = owner.executed
        self._rows = owner.rows
        self._error = error if error is not None else owner.error
        self.rowcount = len(self._rows)

    def execute(self, sql, params=()):
        if self._error is not None:
            raise self._error
        self.executed.append((sql, tuple(params)))
        return self

    def executemany(self, sql, seq):
        if self._error is not None:
            raise self._error
        for params in seq:
            self.executed.append((sql, tuple(params)))
        return self

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)

    def close(self):
        pass


class _FakePgConn:
    """Minimal psycopg-like connection for wrapper unit tests.

    Mirrors psycopg3's surface: execute() lives on the connection,
    executemany() only on cursors.
    """

    def __init__(self, rows=None, error=None):
        self.rows = rows or []
        self.error = error
        self.executed = []
        self.committed = 0
        self.closed = 0

    def cursor(self):
        return _FakeCursor(self)

    def execute(self, sql, params=()):
        return self.cursor().execute(sql, params)

    def commit(self):
        self.committed += 1

    def close(self):
        self.closed += 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class TestPgSQLTranslation(unittest.TestCase):
    """PostgreSQL dialect translation of the app's raw SQL."""

    def test_placeholders_become_percent_s(self):
        self.assertEqual(
            core_pg.translate_sql("SELECT id FROM words WHERE english = ?"),
            "SELECT id FROM words WHERE english = %s",
        )
        self.assertEqual(
            core_pg.translate_sql(
                "UPDATE words SET chinese=? WHERE id=?"),
            "UPDATE words SET chinese=%s WHERE id=%s",
        )

    def test_instr_becomes_position(self):
        # vocapp.py _save_gloss / vocapp_web.py curate_gloss query
        sql = ("AND c.hanzi != ? AND instr(c.hanzi, ?) > 0")
        self.assertEqual(
            core_pg.translate_sql(sql),
            "AND c.hanzi != %s AND position(%s in c.hanzi) > 0",
        )

    def test_like_escape_and_literal_percent_survive(self):
        # search_clauses() SQL text must pass through unchanged apart from
        # its placeholders (the % wildcards live in the *params*).
        sql = ("(english LIKE ? ESCAPE '\\' OR myanmar LIKE ? ESCAPE '\\')")
        self.assertEqual(
            core_pg.translate_sql(sql),
            "(english LIKE %s ESCAPE '\\' OR myanmar LIKE %s ESCAPE '\\')",
        )

    def test_literal_percent_in_sql_text_is_doubled(self):
        # psycopg reserves % for placeholders; a literal % in the SQL text
        # (not in a parameter) must be doubled to reach the server intact.
        self.assertEqual(
            core_pg.translate_sql("SELECT id FROM w WHERE english LIKE '%50%%'"),
            "SELECT id FROM w WHERE english LIKE '%%50%%%%'")


class TestBackendProvisioning(unittest.TestCase):
    """The server is up but the database is missing (first real run hit this)."""

    def test_missing_database_name_is_parsed(self):
        message = ('connection to server at "127.0.0.1", port 5432 failed: '
                   'FATAL:  database "vocapp" does not exist')
        self.assertEqual(core_pg.missing_database_name(message), "vocapp")
        self.assertIsNone(core_pg.missing_database_name("connection refused"))
        self.assertIsNone(core_pg.missing_database_name(None))

    def test_probe_reason_is_actionable_for_missing_database(self):
        error = core_pg.psycopg.OperationalError(
            'connection to server at "127.0.0.1", port 5432 failed: '
            'FATAL:  database "vocapp" does not exist')
        with mock.patch.object(core_pg.psycopg, "connect", side_effect=error):
            ok, reason = core_pg.pg_backend_ready(
                "postgresql://vocapp:vocapp@127.0.0.1:5432/vocapp")
        self.assertFalse(ok)
        # The reason must say what to do, not just dump libpq internals.
        self.assertIn('database "vocapp" does not exist', reason)
        self.assertIn("createdb vocapp", reason)

    def test_ensure_database_without_name_or_driver(self):
        self.assertEqual(
            core_pg.ensure_database("postgresql://user:pw@127.0.0.1:5432/"),
            (False, "no database name in the URL"))
        with mock.patch.object(core_pg, "psycopg", None):
            self.assertEqual(
                core_pg.ensure_database(
                    "postgresql://user:pw@127.0.0.1:5432/vocapp"),
                (False, "psycopg is not installed"))


class TestPgConnectionWrapper(unittest.TestCase):
    """The wrapper makes psycopg look like the app's SQLite connections."""

    def test_execute_translates_and_returns_cursor(self):
        fake = _FakePgConn(rows=[(5,)])
        conn = core_pg.PgConnection(fake)
        cur = conn.execute("SELECT id FROM words WHERE id=?", (5,))
        sql, params = fake.cursor().executed[-1]
        self.assertEqual(sql, "SELECT id FROM words WHERE id=%s")
        self.assertEqual(params, (5,))
        self.assertEqual(cur.fetchone()[0], 5)

    def test_fetch_converts_memoryview_to_bytes(self):
        # psycopg returns BYTEA (words.sound) as memoryview; the app expects
        # bytes (len(), file writes, sqlite mirror inserts).
        fake = _FakePgConn(rows=[(1, memoryview(b"ID3-fake"))])
        conn = core_pg.PgConnection(fake)
        row = conn.execute("SELECT id, sound FROM words").fetchone()
        self.assertIsInstance(row[1], bytes)
        self.assertEqual(row[1], b"ID3-fake")

    def test_cursor_is_iterable_and_converts_memoryview(self):
        # App code iterates `for row in conn.execute(...)` (sqlite3 style).
        fake = _FakePgConn(rows=[("TOEIC", memoryview(b"ok")), ("TextBook", None)])
        conn = core_pg.PgConnection(fake)
        rows = list(conn.execute("SELECT category, sound FROM words"))
        self.assertEqual(rows, [("TOEIC", b"ok"), ("TextBook", None)])

    def test_pg_errors_surface_as_sqlite_error_subclass(self):
        # GUI/web code catches sqlite3.Error everywhere; PostgreSQL failures
        # must flow through the same handlers.
        error = core_pg.psycopg.OperationalError("server closed the connection")
        conn = core_pg.PgConnection(_FakePgConn(error=error))
        with self.assertRaises(sqlite3.Error):
            conn.execute("SELECT 1")

    def test_commit_and_rollback_errors_surface_as_database_error(self):
        error = core_pg.psycopg.OperationalError("lost connection during commit")
        fake = _FakePgConn()
        fake.commit = mock.Mock(side_effect=error)
        fake.rollback = mock.Mock(side_effect=error)
        conn = core_pg.PgConnection(fake)
        with self.assertRaises(core_pg.DatabaseError):
            conn.commit()
        with self.assertRaises(core_pg.DatabaseError):
            conn.rollback()

    def test_search_clauses_uses_lower_for_pg_case_insensitivity(self):
        clause, _params = vocapp.search_clauses("Apple")
        self.assertIn("LOWER(english) LIKE LOWER(?)", clause)
        self.assertIn("LOWER(category) LIKE LOWER(?)", clause)

    def test_commit_close_cursor_passthrough(self):
        fake = _FakePgConn()
        conn = core_pg.PgConnection(fake)
        conn.cursor().execute("SELECT 1")
        conn.commit()
        conn.close()
        self.assertEqual(fake.committed, 1)
        self.assertEqual(fake.closed, 1)

    def test_executemany_translates_each_row(self):
        fake = _FakePgConn()
        conn = core_pg.PgConnection(fake)
        conn.executemany(
            "INSERT INTO hanzi (hanzi, myanmar) VALUES (?,?)",
            [("成", "ပြည့်စုံသော"), ("績", "အောင်မြင်မှု")])
        sqls = {sql for sql, _params in fake.executed}
        self.assertEqual(
            sqls, {"INSERT INTO hanzi (hanzi, myanmar) VALUES (%s,%s)"})
        self.assertEqual(len(fake.executed), 2)

    def test_dialect_attribute(self):
        conn = core_pg.PgConnection(_FakePgConn())
        self.assertEqual(getattr(conn, "dialect", None), "postgres")


class TestInsertReturningId(_TempDbMixin, unittest.TestCase):
    def test_sqlite_path_uses_lastrowid(self):
        with vocapp.db_session() as conn:
            word_id = core_db.insert_returning_id(
                conn,
                "INSERT INTO words (english, chinese, myanmar, category) "
                "VALUES (?,?,?,?)",
                ("hello", "", "မင်္ဂလာပါ", "TOEIC"),
            )
        self.assertIsInstance(word_id, int)
        self.assertGreaterEqual(word_id, 1)

    def test_pg_path_appends_returning_id(self):
        fake = _FakePgConn(rows=[(42,)])
        conn = core_pg.PgConnection(fake)
        word_id = core_db.insert_returning_id(
            conn,
            "INSERT INTO words (english, chinese, myanmar, category) "
            "VALUES (?,?,?,?)",
            ("hello", "", "မင်္ဂလာပါ", "TOEIC"),
        )
        sql, _params = fake.cursor().executed[-1]
        self.assertIn("RETURNING id", sql)
        self.assertEqual(word_id, 42)


class TestBackendFallback(_TempDbMixin, unittest.TestCase):
    """URL set but server unreachable -> read-only SQLite fallback."""

    def test_no_url_keeps_normal_sqlite_backend(self):
        vocapp.init_db(backup=False)
        backend = core_db.current_backend()
        self.assertEqual(backend["mode"], "sqlite")
        self.assertFalse(backend["read_only"])
        # Writes are allowed in the plain SQLite mode.
        with vocapp.db_session() as conn:
            conn.execute(
                "INSERT INTO words (english, chinese, myanmar, category) "
                "VALUES (?,?,?,?)", ("hello", "", "မင်္ဂလာပါ", "TOEIC"))
            conn.commit()

    def test_unreachable_url_enters_read_only_fallback(self):
        vocapp.DATABASE_URL = _UNREACHABLE_URL
        vocapp.init_db(backup=False)
        backend = core_db.current_backend()
        self.assertEqual(backend["mode"], "sqlite")
        self.assertTrue(backend["read_only"])
        # Reads work…
        with vocapp.db_session() as conn:
            count = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        self.assertEqual(count, 0)
        # …writes are blocked with the error type the app already handles.
        with vocapp.db_session() as conn:
            with self.assertRaises(sqlite3.Error):
                conn.execute(
                    "INSERT INTO words (english, chinese, myanmar, category) "
                    "VALUES (?,?,?,?)", ("hello", "", "မင်္ဂလာပါ", "TOEIC"))

    def test_missing_driver_enters_fallback_too(self):
        vocapp.DATABASE_URL = _UNREACHABLE_URL
        with mock.patch.object(core_pg, "psycopg", None):
            vocapp.init_db(backup=False)
        backend = core_db.current_backend()
        self.assertEqual(backend["mode"], "sqlite")
        self.assertTrue(backend["read_only"])

    def test_bad_scheme_is_ignored_safely(self):
        vocapp.DATABASE_URL = "mysql://not-supported"
        vocapp.init_db(backup=False)
        backend = core_db.current_backend()
        self.assertEqual(backend["mode"], "sqlite")
        self.assertTrue(backend["read_only"])

    def test_fresh_clone_mirror_refresh_copies_and_arms_marker(self):
        # Simulate a fresh clone: no local SQLite file, no mirror marker.
        for path in (vocapp.DB_FILE, vocapp.DB_FILE + ".pg-mirror.sha256"):
            if os.path.exists(path):
                os.remove(path)

        def fake_copy(_pg_conn, sqlite_conn):
            sqlite_conn.execute(
                "INSERT INTO hanzi (hanzi, source) VALUES (?, ?)",
                ("成", "curated"))

        with mock.patch.object(
                core_pg, "copy_pg_to_sqlite", side_effect=fake_copy):
            self.assertTrue(core_db._refresh_sqlite_mirror(object()))
        self.assertTrue(os.path.exists(vocapp.DB_FILE))
        self.assertTrue(os.path.exists(vocapp.DB_FILE + ".pg-mirror.sha256"))
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            self.assertEqual(
                conn.execute("SELECT hanzi FROM hanzi").fetchall(), [("成",)])
        finally:
            conn.close()
        # A genuinely dirty local mirror is still protected by the guard.
        conn = sqlite3.connect(vocapp.DB_FILE)
        conn.execute("INSERT INTO hanzi (hanzi, source) VALUES ('貓', 'curated')")
        conn.commit()
        conn.close()
        with mock.patch.object(core_pg, "copy_pg_to_sqlite") as copy:
            self.assertFalse(core_db._refresh_sqlite_mirror(object()))
        self.assertEqual(copy.call_count, 0)

    def test_backup_not_touched_in_fallback(self):
        # The rolling backup writes files; in read-only mode it must be
        # skipped so the fallback copy stays exactly as it is.
        vocapp.DATABASE_URL = _UNREACHABLE_URL
        with mock.patch.object(core_db, "backup_database_if_changed") as m:
            vocapp.init_db(backup=True)
        self.assertEqual(m.call_count, 0)


class TestDialectNeutralQueries(unittest.TestCase):
    """The few SQLite-only collation tricks are replaced by LOWER(), which
    works in both dialects."""

    def test_web_sort_sql_uses_lower(self):
        import vocapp_web
        self.assertEqual(
            vocapp_web._sort_sql("english", "ASC"),
            "LOWER(english) ASC, words.id DESC",
        )
        self.assertEqual(
            vocapp_web._sort_sql("id", "DESC"), "words.id DESC")

    def test_no_collate_nocase_left_in_app_sources(self):
        for name in ("vocapp.py", "vocapp_web.py"):
            with open(os.path.join(os.path.dirname(__file__), name)) as fh:
                self.assertNotIn("COLLATE NOCASE", fh.read(),
                                 "%s still uses SQLite-only COLLATE" % name)

    def test_case_insensitive_match_still_works_on_sqlite(self):
        # The rewritten play_editor_sound lookup must behave like before.
        with sqlite3.connect(":memory:") as conn:
            conn.execute(
                "CREATE TABLE words (id INTEGER PRIMARY KEY, english TEXT, "
                "sound BLOB)")
            conn.execute("INSERT INTO words (english) VALUES ('Apple')")
            row = conn.execute(
                "SELECT sound FROM words "
                "WHERE LOWER(english) = LOWER(?) AND sound IS NOT NULL "
                "LIMIT 1", ("apple",)).fetchone()
            self.assertIsNone(row)  # matches the row, but sound is NULL
            found = conn.execute(
                "SELECT COUNT(*) FROM words WHERE LOWER(english) = LOWER(?)",
                ("APPLE",)).fetchone()[0]
            self.assertEqual(found, 1)


class TestGuiOfflineFallback(_TempDbMixin, unittest.TestCase):
    """The desktop GUI in read-only fallback mode."""

    def setUp(self):
        super().setUp()
        _qt_app()
        self._win = None

    def tearDown(self):
        if self._win is not None:
            self._win.close()
        super().tearDown()

    def _enter_fallback(self):
        vocapp.DATABASE_URL = _UNREACHABLE_URL
        vocapp.init_db(backup=False)
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            conn.execute(
                "INSERT INTO words (english, chinese, myanmar, category) "
                "VALUES (?,?,?,?)",
                ("achievement", "成績 (chéngjì)", "အောင်မြင်မှု", "TOEIC"))
            conn.commit()
        finally:
            conn.close()

    def test_write_buttons_disabled_and_saves_blocked(self):
        self._enter_fallback()
        from PySide6.QtWidgets import QMessageBox
        win = self._win = vocapp.VocabApp()
        self.assertFalse(win.save_button.isEnabled())
        self.assertFalse(win.delete_btn.isEnabled())
        self.assertFalse(win.edit_btn.isEnabled())
        self.assertFalse(win.add_cn_btn.isEnabled())
        self.assertEqual(win._total_count(), 1)
        win.ent_eng.setText("newword")
        win.ent_mm.setText("စာလုံးအသစ်")
        with mock.patch.object(QMessageBox, "information") as m_info:
            win.save_word()
            self.assertEqual(m_info.call_count, 1)
        self.assertEqual(win._total_count(), 1)  # nothing written

    def test_breakdown_dialog_writes_are_blocked(self):
        self._enter_fallback()
        from PySide6.QtWidgets import QMessageBox
        win = self._win = vocapp.VocabApp()
        data = vocapp.load_word_breakdown(1)
        dlg = vocapp.ChineseBreakdownDialog(win, *data, word_id=1)
        try:
            with mock.patch.object(QMessageBox, "information") as m_info:
                dlg._set_mode(True)
                self.assertEqual(m_info.call_count, 1)
            with mock.patch.object(QMessageBox, "information") as m_info:
                dlg._rebuild()
                self.assertEqual(m_info.call_count, 1)
        finally:
            dlg.close()

    def test_breakdown_view_is_still_readable(self):
        # Viewing a word whose word_chars rows are missing must not raise in
        # read-only mode; the breakdown is computed in memory instead.
        self._enter_fallback()
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            conn.execute("DELETE FROM word_chars")
            conn.commit()
        finally:
            conn.close()
        data = vocapp.load_word_breakdown(1)
        self.assertIsNotNone(data)
        _cn, _mm, mode, _entries, rows = data
        # No hanzi dictionary rows are seeded, so the split rule keeps the
        # entry whole — the breakdown must still be computed in memory.
        self.assertEqual(mode, "auto")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], "成績")

    def test_sound_backfill_skipped_and_online_play_survives(self):
        self._enter_fallback()
        win = self._win = vocapp.VocabApp()
        captured = {}

        def _capture(word_id, eng, data):
            captured["data"] = data

        win.sound_signals.play_ready.connect(_capture)
        win.start_sound_backfill()
        self.assertFalse(win._backfill_running)
        with mock.patch.object(vocapp, "fetch_sound", return_value=b"ID3xyz"):
            win._play_online_worker(1, "achievement")
        # The sound was fetched and played even though storing failed.
        self.assertEqual(captured["data"], b"ID3xyz")


@unittest.skipUnless(
    os.environ.get("VOCAPP_TEST_PG_URL"), "set VOCAPP_TEST_PG_URL to a live PostgreSQL")
class TestPostgresIntegration(_TempDbMixin, unittest.TestCase):
    """End-to-end against a real PostgreSQL server (Docker or home LAN).

        docker run --rm -d --name vocapp-pg-test -p 5544:5432 \
            -e POSTGRES_PASSWORD=vocapp -e POSTGRES_USER=vocapp \
            -e POSTGRES_DB=vocapp postgres:17
        VOCAPP_TEST_PG_URL=postgresql://vocapp:vocapp@127.0.0.1:5544/vocapp \
            .env/bin/python -m unittest test_vocapp_postgres -v
    """

    def _url(self):
        return os.environ["VOCAPP_TEST_PG_URL"]

    def setUp(self):
        super().setUp()
        # Keep the URL unique per test run so reruns start from an empty DB.
        parsed = urllib.parse.urlparse(self._url())
        self._base = "%s://%s" % (parsed.scheme, parsed.netloc)
        vocapp.DATABASE_URL = "%s/vocapp_test" % self._base
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            conn.executemany(
                "INSERT INTO hanzi (hanzi, simplified, pinyin, english, "
                "myanmar, source) VALUES (?,?,?,?,?,?)",
                [("成", "", "chéng", "completed", "ပြည့်စုံသော", "curated"),
                 ("績", "绩", "jì", "achievement", "အောင်မြင်မှု", "curated")])
            conn.execute(
                "INSERT INTO words (english, chinese, myanmar, category, "
                "sound) VALUES (?,?,?,?,?)",
                ("achievement", "成績 (chéngjì)", "အောင်မြင်မှု", "TOEIC",
                 b"ID3-fake-mp3"))
            conn.commit()
        finally:
            conn.close()
        # Build the word_chars snapshot exactly like the app does on save.
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            vocapp.rebuild_word_chars(conn)
            conn.commit()
        finally:
            conn.close()

    def _fresh_pg_db(self):
        """DROP the test database and recreate it (cheap isolation)."""
        import psycopg
        with psycopg.connect(self._base + "/postgres", autocommit=True) as conn:
            conn.execute("DROP DATABASE IF EXISTS vocapp_test")
            conn.execute("CREATE DATABASE vocapp_test")

    def test_ensure_database_creates_missing_database(self):
        url = "%s/ensure_test_db" % self._base
        import psycopg
        with psycopg.connect(self._base + "/postgres", autocommit=True) as conn:
            conn.execute("DROP DATABASE IF EXISTS ensure_test_db")
        created, note = core_pg.ensure_database(url)
        self.assertTrue(created)
        self.assertEqual(note, "")
        ok, reason = core_pg.pg_backend_ready(url)
        self.assertTrue(ok)
        # Idempotent: an existing database is left alone.
        created, note = core_pg.ensure_database(url)
        self.assertFalse(created)
        self.assertEqual(note, "")
        with psycopg.connect(self._base + "/postgres", autocommit=True) as conn:
            conn.execute("DROP DATABASE IF EXISTS ensure_test_db")

    def test_bootstrap_copy_crud_and_mirror_roundtrip(self):
        self._fresh_pg_db()
        # 1. First init with a reachable server: schema + data bootstrap.
        vocapp.init_db(backup=False)
        backend = core_db.current_backend()
        self.assertEqual(backend["mode"], "postgres")
        self.assertFalse(backend["read_only"])

        # 2. The SQLite data was copied up (words incl. sound, word_chars,
        #    hanzi were rebuilt from the shared dictionary).
        with vocapp.db_session() as conn:
            row = conn.execute(
                "SELECT english, sound FROM words WHERE id=1").fetchone()
            self.assertEqual(row[0], "achievement")
            self.assertEqual(bytes(row[1]), b"ID3-fake-mp3")
            chars = conn.execute(
                "SELECT hanzi FROM word_chars WHERE word_id=1 "
                "ORDER BY position").fetchall()
            self.assertEqual([c[0] for c in chars], ["成", "績"])

        # 3. CRUD through the PG backend: insert with RETURNING id.
        with vocapp.db_session() as conn:
            word_id = core_db.insert_returning_id(
                conn,
                "INSERT INTO words (english, chinese, myanmar, category) "
                "VALUES (?,?,?,?)",
                ("hello", "", "မင်္ဂလာပါ", "TOEIC"))
            conn.commit()
        self.assertGreater(word_id, 1)

        # 4. LIKE search with % wildcards (params, not SQL text) works.
        with vocapp.db_session() as conn:
            hits = conn.execute(
                "SELECT english FROM words WHERE english LIKE ? "
                "ESCAPE '\\'", ("%ach%",)).fetchall()
        self.assertEqual([h[0] for h in hits], ["achievement"])

        # 5. Mirror refresh: the PG content lands back in the SQLite file.
        vocapp.init_db(backup=False)
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            count = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
            sound = conn.execute(
                "SELECT sound FROM words WHERE id=1").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 2)
        self.assertEqual(bytes(sound), b"ID3-fake-mp3")

        # 6. A dirty local mirror is NOT silently overwritten: simulate an
        #    external curation edit, then require a push before refresh.
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            conn.execute(
                "INSERT INTO words (english, chinese, myanmar, category) "
                "VALUES (?,?,?,?)",
                ("local-edit", "", "မူ_local", "TOEIC"))
            conn.commit()
        finally:
            conn.close()
        vocapp.init_db(backup=False)
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            ids = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(ids, 3)  # refresh skipped, local edit preserved

        # 7. Push reconciles: local edits travel up to the server.
        core_db.push_sqlite_mirror_to_postgres()
        with vocapp.db_session() as conn:
            total = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        self.assertEqual(total, 3)
        # …and the mirror may now be refreshed safely again.
        vocapp.init_db(backup=False)
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            total = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(total, 3)

        # 8. Server gone -> read-only fallback on next init.
        vocapp.DATABASE_URL = _UNREACHABLE_URL
        vocapp.init_db(backup=False)
        backend = core_db.current_backend()
        self.assertEqual(backend["mode"], "sqlite")
        self.assertTrue(backend["read_only"])


if __name__ == "__main__":
    unittest.main()
