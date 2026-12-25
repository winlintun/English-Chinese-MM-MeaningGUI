"""Automated unit and offscreen GUI tests for VocApp.

Run with:
    QT_QPA_PLATFORM=offscreen .env/bin/python -m unittest discover -v
"""
import csv
import io
import os
import sqlite3
import tempfile
import unittest
import urllib.error
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox  # noqa: E402

import vocapp  # noqa: E402
from vocapp_core import config as core_config  # noqa: E402
from vocapp_core import db as core_db  # noqa: E402
from vocapp_core import exporters as core_exporters  # noqa: E402
from vocapp_core import lookup as core_lookup  # noqa: E402
from vocapp_core import text_utils as core_text  # noqa: E402
from vocapp_core import theme as core_theme  # noqa: E402

_APP = None


def _qt_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class _TempDbMixin:
    """Redirect vocapp's DB/backup/settings paths into an isolated temp dir."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db = vocapp.DB_FILE
        self._orig_backup = vocapp.BACKUP_FILE
        self._orig_backup_hash = vocapp.BACKUP_HASH_FILE
        self._orig_settings = vocapp.SETTINGS_FILE
        self._orig_ornagai = vocapp.ORNAGAI_DB
        self._orig_data_dir = vocapp.DATA_DIR
        self._orig_db_url = getattr(vocapp, "DATABASE_URL", None)
        vocapp.DATA_DIR = self._tmpdir.name
        vocapp.DB_FILE = os.path.join(self._tmpdir.name, "test_vocab.db")
        vocapp.BACKUP_FILE = os.path.join(self._tmpdir.name, "test_vocab_backup.db")
        vocapp.BACKUP_HASH_FILE = vocapp.BACKUP_FILE + ".sha256"
        vocapp.SETTINGS_FILE = os.path.join(self._tmpdir.name, "test_vocapp.ini")
        vocapp.ORNAGAI_DB = os.path.join(self._tmpdir.name, "missing_ornagai.db")
        # Never let a stray VOCAPP_DATABASE_URL point a test at a real
        # PostgreSQL server: every test runs in plain SQLite mode unless
        # it overrides this attribute itself.
        vocapp.DATABASE_URL = None
        vocapp.init_db(backup=False)

    def tearDown(self):
        vocapp.DB_FILE = self._orig_db
        vocapp.BACKUP_FILE = self._orig_backup
        vocapp.BACKUP_HASH_FILE = self._orig_backup_hash
        vocapp.SETTINGS_FILE = self._orig_settings
        vocapp.ORNAGAI_DB = self._orig_ornagai
        vocapp.DATA_DIR = self._orig_data_dir
        vocapp.DATABASE_URL = self._orig_db_url
        self._tmpdir.cleanup()


class TestTextAndSearch(unittest.TestCase):
    def test_normalize_myanmar_text(self):
        raw = "  \u200bအောင်\u200cမြင်\u200dမှု  "
        self.assertEqual(vocapp.normalize_myanmar_text(raw), "အောင်မြင်မှု")
        self.assertEqual(vocapp.normalize_myanmar_text(""), "")

    def test_looks_like_zawgyi_accepts_unicode(self):
        unicode_samples = [
            "အောင်မြင်မှု",
            "ပြည့်စုံသော",
            "ပုံသေ",
            "နေ့",
            "နေကောင်းလား",
            "မေမေ",
            "ကေ",
            "စစ်တုရင်ကစားနည်း",
            "",
        ]
        for text in unicode_samples:
            with self.subTest(text=text):
                self.assertFalse(vocapp.looks_like_zawgyi(text))

    def test_looks_like_zawgyi_detects_zawgyi(self):
        zawgyi_samples = [
            "\u1031\u1000\u102c\u1004\u1039\u1038",  # ေကာင္း (leading E + virama-asat)
            "\u1031\u1019\u1031\u1019",              # ေမေမ (leading E vowel)
            "\u107e\u1019\u1014\u1039\u1019\u102c",  # Zawgyi medial ra (U+107E)
            "\u1015\u1031\u103b\u102c\u103a",        # E vowel before medial
            "\u1000\u1039",                          # trailing virama used as asat
        ]
        for text in zawgyi_samples:
            with self.subTest(text=text):
                self.assertTrue(vocapp.looks_like_zawgyi(text))

    def test_normalize_chinese_entry(self):
        self.assertEqual(
            vocapp.normalize_chinese_entry("成績 (chéngjì)"),
            "成績 (chéngjì)",
        )
        # Simplified -> Traditional with pinyin when optional deps are installed
        normalized = vocapp.normalize_chinese_entry("成绩")
        self.assertIn("成績", normalized)
        self.assertIn("(", normalized)

    def test_like_pattern_escapes_wildcards(self):
        self.assertEqual(vocapp.like_pattern("50%"), r"%50\%%")
        self.assertEqual(vocapp.like_pattern("a_b"), r"%a\_b%")
        self.assertEqual(vocapp.like_pattern(r"a\b"), r"%a\\b%")

    def test_split_chinese_entries(self):
        entries = vocapp.split_chinese_entries("貼紙 (tiēzhǐ), 表情包 (biǎoqíngbāo)")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["core"], "貼紙")
        self.assertEqual(entries[0]["pinyin"], "tiēzhǐ")
        self.assertEqual(entries[1]["core"], "表情包")
        self.assertEqual(entries[1]["pinyin"], "biǎoqíngbāo")
        self.assertEqual(vocapp.split_chinese_entries(""), [])


class TestDatabaseAndBreakdown(_TempDbMixin, unittest.TestCase):
    def _seed_sample_words(self):
        conn = sqlite3.connect(vocapp.DB_FILE)
        conn.executemany(
            "INSERT INTO hanzi (hanzi, simplified, pinyin, english, myanmar, reading_note, source) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                ("成", "", "chéng", "completed / finished", "ပြည့်စုံသော", "", "curated"),
                ("績", "绩", "jì", "achievement", "အောင်မြင်မှု", "", "curated"),
                ("兒", "儿", "ér", "child", "", "erhua", "tombstone"),
            ],
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category, breakdown_mode) "
            "VALUES (?,?,?,?,?)",
            ("achievement", "成績 (chéngjì)", "အောင်မြင်မှု", "TOEIC", "auto"),
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category, breakdown_mode) "
            "VALUES (?,?,?,?,?)",
            ("50% off", "半價 (bànjià)", "တစ်ဝက်လျှော့", "TOEIC", "auto"),
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category, breakdown_mode) "
            "VALUES (?,?,?,?,?)",
            ("Wolverine", "金剛狼 (Jīngāngláng)", "ဝူဗာရင်း", "TextBook", "whole"),
        )
        vocapp.rebuild_word_chars(conn)
        conn.commit()
        conn.close()

    def test_schema_version_and_tables(self):
        conn = sqlite3.connect(vocapp.DB_FILE)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        conn.close()
        self.assertEqual(version, 6)
        self.assertTrue({"words", "hanzi", "word_chars"}.issubset(tables))

    def test_breakdown_split_vs_whole_and_unknown(self):
        self._seed_sample_words()
        # Word 1 (成績): both characters in hanzi -> split into 2 rows
        _, _, mode, entries, rows = vocapp.load_word_breakdown(1)
        self.assertEqual(mode, "auto")
        self.assertEqual(len(entries), 1)
        self.assertEqual([r[2] for r in rows], ["成", "績"])
        self.assertEqual([r[5] for r in rows], ["ပြည့်စုံသော", "အောင်မြင်မှု"])

        # Word 2 (半價): characters missing from hanzi -> kept whole (1 row)
        _, _, _, _, rows2 = vocapp.load_word_breakdown(2)
        self.assertEqual(len(rows2), 1)
        self.assertEqual(rows2[0][2], "半價")

        # Word 3 (金剛狼): breakdown_mode='whole' -> 1 row
        _, _, mode3, _, rows3 = vocapp.load_word_breakdown(3)
        self.assertEqual(mode3, "whole")
        self.assertEqual(len(rows3), 1)
        self.assertEqual(rows3[0][2], "金剛狼")

    def test_search_clauses_literal_percent_and_char_gloss(self):
        self._seed_sample_words()
        conn = sqlite3.connect(vocapp.DB_FILE)
        # Literal '%' matches only "50% off"
        clause, params = vocapp.search_clauses("50%")
        hits = conn.execute(f"SELECT english FROM words WHERE {clause}", params).fetchall()
        self.assertEqual(hits, [("50% off",)])

        # Per-character Myanmar gloss ("ပြည့်စုံသော" on 成) finds "achievement"
        clause2, params2 = vocapp.search_clauses("ပြည့်စုံသော")
        hits2 = conn.execute(f"SELECT english FROM words WHERE {clause2}", params2).fetchall()
        self.assertEqual(hits2, [("achievement",)])
        conn.close()

    def test_fingerprint_changes_on_breakdown_edit(self):
        self._seed_sample_words()
        with vocapp.db_session() as conn:
            fp1 = vocapp._db_data_fingerprint(conn)
            conn.execute("UPDATE words SET breakdown_mode='whole' WHERE id=1")
            fp2 = vocapp._db_data_fingerprint(conn)
            conn.execute("UPDATE hanzi SET myanmar='ပြီးစီးသော' WHERE hanzi='成'")
            fp3 = vocapp._db_data_fingerprint(conn)
        self.assertNotEqual(fp1, fp2)
        self.assertNotEqual(fp2, fp3)

    def test_fingerprint_changes_when_sound_bytes_replaced(self):
        self._seed_sample_words()
        with vocapp.db_session() as conn:
            conn.execute("UPDATE words SET sound=? WHERE id=1", (b"ID3-aaa",))
            conn.commit()
            fp1 = vocapp._db_data_fingerprint(conn)
            conn.execute("UPDATE words SET sound=? WHERE id=1", (b"ID3-bbb",))
            conn.commit()
            fp2 = vocapp._db_data_fingerprint(conn)
        self.assertNotEqual(fp1, fp2)

    def test_hanzi_glosses_can_be_limited_to_needed_chars(self):
        self._seed_sample_words()
        with vocapp.db_session() as conn:
            glosses = vocapp._hanzi_glosses(conn, {"成"})
        self.assertEqual(set(glosses), {"成"})

    def test_db_session_rolls_back_uncommitted_work_on_error(self):
        self._seed_sample_words()
        with self.assertRaises(RuntimeError):
            with vocapp.db_session() as conn:
                conn.execute(
                    "INSERT INTO words (english, myanmar, category) VALUES (?,?,?)",
                    ("ghost", "မရှိ", "TOEIC"))
                raise RuntimeError("boom")
        with vocapp.db_session() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM words WHERE english='ghost'"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_db_session_enables_foreign_keys_and_cascades_delete(self):
        self._seed_sample_words()
        with vocapp.db_session() as conn:
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            self.assertEqual(fk, 1)
            before = conn.execute(
                "SELECT COUNT(*) FROM word_chars WHERE word_id=1"
            ).fetchone()[0]
            self.assertEqual(before, 2)
            # Deleting only from words must cascade to word_chars automatically.
            conn.execute("DELETE FROM words WHERE id=1")
            conn.commit()
            after = conn.execute(
                "SELECT COUNT(*) FROM word_chars WHERE word_id=1"
            ).fetchone()[0]
            self.assertEqual(after, 0)

    def test_rolling_backup_refreshes_only_when_changed(self):
        self._seed_sample_words()
        self.assertTrue(vocapp.backup_database_if_changed())
        self.assertTrue(os.path.isfile(vocapp.BACKUP_FILE))
        self.assertFalse(vocapp.backup_database_if_changed())
        with vocapp.db_session() as conn:
            conn.execute("UPDATE words SET myanmar='အောင်မြင်မှုအသစ်' WHERE id=1")
            conn.commit()
        self.assertTrue(vocapp.backup_database_if_changed())

    def test_export_csv_neutralizes_formula_injection(self):
        path = os.path.join(self._tmpdir.name, "formula.csv")
        vocapp.export_csv(path, [(1, "=CMD()", "", "TOEIC", "+1+1")])
        with open(path, encoding="utf-8-sig") as handle:
            text = handle.read()
        self.assertIn("'=CMD()", text)
        self.assertIn("'+1+1", text)


class TestLookupAndNetwork(_TempDbMixin, unittest.TestCase):
    def _create_fake_ornagai(self):
        path = os.path.join(self._tmpdir.name, "ornagai.db")
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE entries (id INTEGER PRIMARY KEY, headword TEXT, headword_lc TEXT)"
        )
        conn.execute(
            "CREATE TABLE senses (entry_id INTEGER, sense_no INTEGER, pos TEXT, definition_my TEXT)"
        )
        conn.executemany(
            "INSERT INTO entries VALUES (?,?,?)",
            [
                (1, "study", "study"),
                (2, "student", "student"),
                (3, "apple", "apple"),
            ],
        )
        conn.executemany(
            "INSERT INTO senses VALUES (?,?,?,?)",
            [
                (1, 1, "v", "လေ့လာသည် ၊ စာကျက်သည်။"),
                (2, 1, "n", "ကျောင်းသား။"),
                (3, 1, "n", "ပန်းသီး။"),
            ],
        )
        conn.commit()
        conn.close()
        vocapp.ORNAGAI_DB = path

    def test_ornagai_local_lookup_and_inflection_folding(self):
        self._create_fake_ornagai()
        self.assertEqual(vocapp.lookup_myanmar_local("study"), "လေ့လာသည် ၊ စာကျက်သည်")
        # Inflection folding: studies -> study
        self.assertEqual(vocapp.lookup_myanmar_local("studies"), "လေ့လာသည် ၊ စာကျက်သည်")
        definition, source = vocapp.lookup_myanmar_detailed("apple")
        self.assertEqual(definition, "ပန်းသီး")
        self.assertEqual(source, "offline")

    def test_search_ornagai_exact_prefix_and_substring(self):
        self._create_fake_ornagai()
        exact = vocapp.search_ornagai("apple")
        self.assertEqual(exact, [("apple", "ပန်းသီး")])
        prefix = vocapp.search_ornagai("stud")
        self.assertEqual([hw for hw, _ in prefix], ["student", "study"])
        sub = vocapp.search_ornagai("ppl")
        self.assertEqual(sub, [("apple", "ပန်းသီး")])

    def test_http_get_retries_5xx_and_rejects_bad_scheme(self):
        with self.assertRaises(ValueError):
            vocapp._http_get("file:///etc/passwd")

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        calls = []

        def flaky_urlopen(req, timeout=10):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 503, "Service Unavailable", {}, None
                )
            return _FakeResp(b"ok-body")

        with mock.patch("urllib.request.urlopen", side_effect=flaky_urlopen), \
             mock.patch("time.sleep"):
            body = vocapp._http_get("https://example.com/test", attempts=3)
        self.assertEqual(body, "ok-body")
        self.assertEqual(len(calls), 2)

        def not_found_urlopen(req, timeout=10):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

        with mock.patch("urllib.request.urlopen", side_effect=not_found_urlopen) as m_open, \
             mock.patch("time.sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                vocapp._http_get("https://example.com/missing", attempts=3)
            self.assertEqual(m_open.call_count, 1)


class TestModulesAndTheme(_TempDbMixin, unittest.TestCase):
    def test_core_modules_and_reexports(self):
        self.assertIs(vocapp.normalize_myanmar_text, core_text.normalize_myanmar_text)
        self.assertIs(vocapp.connect_db, core_db.connect_db)
        self.assertIs(vocapp.lookup_myanmar_local, core_lookup.lookup_myanmar_local)
        self.assertIs(vocapp.export_csv, core_exporters.export_csv)
        self.assertIs(vocapp.apply_theme, core_theme.apply_theme)
        self.assertEqual(vocapp.CATEGORIES, core_config.CATEGORIES)

    def test_theme_persistence_roundtrip_and_fallback(self):
        self.assertEqual(vocapp.load_theme_name(), vocapp.DEFAULT_THEME)
        vocapp.save_theme_name("light")
        self.assertEqual(vocapp.load_theme_name(), "light")
        vocapp.save_theme_name("invalid-theme")  # ignored
        self.assertEqual(vocapp.load_theme_name(), "light")


class TestExports(unittest.TestCase):
    def setUp(self):
        _qt_app()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.rows = [
            (1, "50% off\n<deal>", "成績 (chéngjì)", "TOEIC", "အောင်မြင်မှု | စမ်းသပ်"),
            (2, "glass", "玻璃杯 (bōlíbēi)", "TextBook", "ဖန်ခွက်"),
        ]

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_export_csv(self):
        path = os.path.join(self._tmpdir.name, "out.csv")
        vocapp.export_csv(path, self.rows)
        with open(path, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM
        with open(path, encoding="utf-8-sig", newline="") as f:
            parsed = list(csv.reader(f))
        self.assertEqual(len(parsed), 3)
        self.assertIn("အောင်မြင်မှု", parsed[1][4])

    def test_export_markdown(self):
        path = os.path.join(self._tmpdir.name, "out.md")
        vocapp.export_markdown(path, self.rows)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn(r"\|", text)
        self.assertIn("成績 (chéngjì)", text)

    def test_export_excel(self):
        path = os.path.join(self._tmpdir.name, "out.xlsx")
        vocapp.export_excel(path, self.rows)
        self.assertTrue(os.path.isfile(path))
        self.assertGreater(os.path.getsize(path), 0)

    def test_export_pdf(self):
        path = os.path.join(self._tmpdir.name, "out.pdf")
        vocapp.export_pdf(path, self.rows)
        with open(path, "rb") as f:
            header = f.read(5)
        self.assertEqual(header, b"%PDF-")
        self.assertGreater(os.path.getsize(path), 500)


class TestGuiOffscreen(_TempDbMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        _qt_app()

    def test_vocab_app_smoke_and_breakdown_dialog(self):
        conn = sqlite3.connect(vocapp.DB_FILE)
        conn.executemany(
            "INSERT INTO hanzi (hanzi, simplified, pinyin, english, myanmar, source) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("成", "", "chéng", "completed", "ပြည့်စုံသော", "curated"),
                ("績", "绩", "jì", "achievement", "အောင်မြင်မှု", "curated"),
            ],
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category, sound) "
            "VALUES (?,?,?,?,?)",
            ("achievement", "成績 (chéngjì)", "အောင်မြင်မှု", "TOEIC", b"fake-mp3"),
        )
        vocapp.rebuild_word_chars(conn)
        conn.commit()
        conn.close()

        win = vocapp.VocabApp()
        try:
            self.assertEqual(win.tree.topLevelItemCount(), 1)
            data = vocapp.load_word_breakdown(1)
            dlg = vocapp.ChineseBreakdownDialog(win, *data, word_id=1)
            try:
                # Simplified label ("簡 绩") appears for 績, not for 成
                simp_labels = [
                    lbl.text() for lbl in dlg.findChildren(QLabel, "charSimplified")
                ]
                self.assertEqual(simp_labels, ["簡 绩"])

                # Curating a gloss updates hanzi and word_chars
                dlg._save_gloss("成", "ပြီးစီးသော")
                conn = sqlite3.connect(vocapp.DB_FILE)
                new_mm = conn.execute(
                    "SELECT myanmar FROM word_chars WHERE word_id=1 AND hanzi='成'"
                ).fetchone()[0]
                conn.close()
                self.assertEqual(new_mm, "ပြီးစီးသော")

                # Toggling whole mode persists breakdown_mode='whole'
                dlg._set_mode(True)
                conn = sqlite3.connect(vocapp.DB_FILE)
                mode = conn.execute(
                    "SELECT breakdown_mode FROM words WHERE id=1"
                ).fetchone()[0]
                conn.close()
                self.assertEqual(mode, "whole")
            finally:
                dlg.close()
        finally:
            win.close()

    def test_gui_crud_zawgyi_theme_dictionary_and_quiz(self):
        with vocapp.db_session() as conn:
            conn.executemany(
                "INSERT INTO hanzi (hanzi, simplified, pinyin, english, myanmar, source) "
                "VALUES (?,?,?,?,?,?)",
                [
                    ("成", "", "chéng", "completed", "ပြည့်စုံသော", "curated"),
                    ("績", "绩", "jì", "achievement", "အောင်မြင်မှု", "curated"),
                ],
            )
            conn.commit()

        win = vocapp.VocabApp()
        try:
            # 1. Theme toggle persists and flips black <-> light
            initial_theme = win.theme_name
            win.toggle_theme()
            self.assertNotEqual(win.theme_name, initial_theme)
            self.assertEqual(vocapp.load_theme_name(), win.theme_name)

            # 2. Zawgyi Myanmar input is rejected before DB insert
            win.ent_eng.setText("badword")
            win.ent_mm.setText("\u1031\u1000\u102c\u1004\u1039\u1038")
            with mock.patch.object(QMessageBox, "warning") as m_warn:
                win.save_word()
                self.assertEqual(m_warn.call_count, 1)
            self.assertEqual(win._total_count(), 0)

            # 3. Save a valid word (suppress background sound download thread)
            win.ent_eng.setText("achievement")
            win.ent_cn.setText("成績 (chéngjì)")
            win.ent_mm.setText("အောင်မြင်မှု")
            with mock.patch.object(win, "_queue_sound_download"):
                win.save_word()
            self.assertEqual(win.tree.topLevelItemCount(), 1)

            # 4. Edit & update the selected word
            win.tree.topLevelItem(0).setSelected(True)
            win.edit_word()
            self.assertIsNotNone(win.editing_id)
            win.ent_mm.setText("အောင်မြင်မှုကြီး")
            with mock.patch.object(win, "_queue_sound_download"):
                win.update_word()
            self.assertIsNone(win.editing_id)
            self.assertEqual(win.tree.topLevelItem(0).text(4), "အောင်မြင်မှုကြီး")

            # 5. Dictionary fallback rows render in the tree when search misses
            win.ent_search.setText("nonexistent")
            win.load_words()
            win._on_dictionary_ready(
                win._dict_search_token, "nonexistent", None, [("nonexistent", "မရှိသော")]
            )
            self.assertEqual(win.tree.topLevelItemCount(), 1)
            self.assertEqual(win.tree.topLevelItem(0).text(3), "အဘိဓာန်")
            win.reset_search()

            # 6. Quiz dialog builds cleanly with saved rows
            with mock.patch.object(QDialog, "exec", return_value=0) as m_exec:
                win.open_quiz()
                self.assertEqual(m_exec.call_count, 1)

            # 7. Delete selected word cascades word_chars cleanup via foreign keys
            win.tree.topLevelItem(0).setSelected(True)
            with mock.patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ):
                win.delete_word()
            self.assertEqual(win._total_count(), 0)
            with vocapp.db_session() as conn:
                remaining_chars = conn.execute(
                    "SELECT COUNT(*) FROM word_chars"
                ).fetchone()[0]
            self.assertEqual(remaining_chars, 0)
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
