"""Automated unit and offscreen GUI tests for VocApp.

Run with:
    QT_QPA_PLATFORM=offscreen .env/bin/python -m unittest discover -v
"""
import csv
import os
import sqlite3
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import vocapp  # noqa: E402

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
        self._orig_backup = getattr(vocapp, "BACKUP_DB_FILE", None)
        self._orig_data_dir = vocapp.DATA_DIR
        vocapp.DATA_DIR = self._tmpdir.name
        vocapp.DB_FILE = os.path.join(self._tmpdir.name, "test_vocab.db")
        if self._orig_backup is not None:
            vocapp.BACKUP_DB_FILE = os.path.join(self._tmpdir.name, "test_backup.db")
        vocapp.init_db(backup=False)

    def tearDown(self):
        vocapp.DB_FILE = self._orig_db
        vocapp.DATA_DIR = self._orig_data_dir
        if self._orig_backup is not None:
            vocapp.BACKUP_DB_FILE = self._orig_backup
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
        conn = sqlite3.connect(vocapp.DB_FILE)
        fp1 = vocapp._db_data_fingerprint(conn)
        conn.execute("UPDATE words SET breakdown_mode='whole' WHERE id=1")
        fp2 = vocapp._db_data_fingerprint(conn)
        conn.execute("UPDATE hanzi SET myanmar='ပြီးစီးသော' WHERE hanzi='成'")
        fp3 = vocapp._db_data_fingerprint(conn)
        conn.close()
        self.assertNotEqual(fp1, fp2)
        self.assertNotEqual(fp2, fp3)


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


if __name__ == "__main__":
    unittest.main()
