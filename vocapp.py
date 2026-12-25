import datetime
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time

from PySide6.QtCore import Qt, QEvent, QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QScrollArea,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

# MP3 playback needs QtMultimedia; sound downloads still work without it.
try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    MULTIMEDIA_OK = True
except ImportError:  # playback disabled — buttons show a hint instead
    QAudioOutput = QMediaPlayer = None
    MULTIMEDIA_OK = False

from vocapp_core.config import (
    BACKUP_FILE,
    BACKUP_HASH_FILE,
    BUNDLE_DIR,
    CATEGORIES,
    COLUMN_LABELS,
    DATA_DIR,
    DATABASE_URL,
    DB_FILE,
    DOWNLOAD_INTERVAL,
    DOWNLOAD_WORKERS,
    FONT_DIR,
    HTTP_HEADERS,
    LOOKUP_WORKERS,
    MDBG_URL,
    MYORDBOK_URL,
    ORNAGAI_DB,
    ORNAGAI_URL,
    SEARCH_PLACEHOLDER,
    SETTINGS_FILE,
    SOUND_API_URL,
    SOUND_REFERER,
)
from vocapp_core.db import (
    _db_data_fingerprint,
    _entry_rows,
    _harden_db_permissions,
    _hanzi_glosses,
    _migrate_chinese_chars,
    _migrate_chinese_text,
    _migrate_hanzi_sources,
    _migrate_myanmar_text,
    _migrate_sound_column,
    _migrate_word_chars_maintenance,
    backup_database_if_changed,
    connect_db,
    current_backend,
    db_read_only,
    db_session,
    get_sound,
    init_db,
    insert_returning_id,
    load_word_breakdown,
    rebuild_word_chars,
    store_sound,
)
from vocapp_core.exporters import (
    EXPORT_FILTER,
    EXPORT_FORMATS,
    EXPORT_HEADERS,
    export_csv,
    export_excel,
    export_markdown,
    export_pdf,
)
from vocapp_core.lookup import (
    _DOWNLOAD_BUSY,
    _chinese_match_score,
    _http_get,
    _is_mp3,
    _lookup_myanmar_online,
    _myordbok_og_meanings,
    _pace_remote_request,
    _parallel_run,
    _sound_http,
    _sound_key,
    _sound_session,
    _sqlite_ro_uri,
    _strip_tags,
    _word_variants,
    fetch_sound,
    lookup_chinese,
    lookup_myanmar,
    lookup_myanmar_detailed,
    lookup_myanmar_local,
    myanmar_definition_fragments,
    search_ornagai,
)
from vocapp_core.text_utils import (
    _HANZI_RE,
    _S2T_RUN_RE,
    _ZAWGYI_RE,
    _contextual_pinyin,
    _generate_pinyin,
    _looks_like_pinyin,
    _normalize_single_chinese,
    _simplified_to_traditional,
    _split_pinyin_syllables,
    like_pattern,
    looks_like_zawgyi,
    normalize_chinese_entry,
    normalize_myanmar_text,
    search_clauses,
    split_chinese_entries,
)
from vocapp_core.theme import (
    CJK_FONT_CANDIDATES,
    DEFAULT_THEME,
    LATIN_FONT_CANDIDATES,
    MYANMAR_FONT_PRIORITY,
    STYLESHEET_TEMPLATE,
    THEMES,
    THEME_BLACK,
    THEME_LIGHT,
    _find_local_noto_font,
    _settings_store,
    apply_theme,
    build_palette,
    build_stylesheet,
    build_ui_font,
    load_theme_name,
    resolve_myanmar_font_family,
    save_theme_name,
)

__all__ = [
    "BACKUP_FILE", "BACKUP_HASH_FILE", "BUNDLE_DIR", "CATEGORIES", "CJK_FONT_CANDIDATES",
    "COLUMN_LABELS", "DATA_DIR", "DATABASE_URL", "DB_FILE", "DEFAULT_THEME",
    "DOWNLOAD_INTERVAL", "DOWNLOAD_WORKERS", "EXPORT_FILTER", "EXPORT_FORMATS",
    "EXPORT_HEADERS", "FONT_DIR", "HTTP_HEADERS", "LATIN_FONT_CANDIDATES", "LOOKUP_WORKERS",
    "MDBG_URL", "MULTIMEDIA_OK", "MYANMAR_FONT_PRIORITY", "MYORDBOK_URL", "ORNAGAI_DB",
    "ORNAGAI_URL", "SEARCH_PLACEHOLDER", "SETTINGS_FILE", "SOUND_API_URL", "SOUND_REFERER",
    "STYLESHEET_TEMPLATE", "THEMES", "THEME_BLACK", "THEME_LIGHT",
    "_DOWNLOAD_BUSY", "_HANZI_RE", "_S2T_RUN_RE", "_ZAWGYI_RE", "_chinese_match_score",
    "_contextual_pinyin", "_db_data_fingerprint", "_entry_rows", "_find_local_noto_font",
    "_generate_pinyin", "_hanzi_glosses", "_harden_db_permissions", "_http_get", "_is_mp3",
    "_looks_like_pinyin", "_lookup_myanmar_online", "_migrate_chinese_chars",
    "_migrate_chinese_text", "_migrate_hanzi_sources", "_migrate_myanmar_text",
    "_migrate_sound_column", "_migrate_word_chars_maintenance", "_myordbok_og_meanings",
    "_normalize_single_chinese", "_pace_remote_request", "_parallel_run", "_settings_store",
    "_simplified_to_traditional", "_sound_http", "_sound_key", "_sound_session",
    "_split_pinyin_syllables", "_sqlite_ro_uri", "_strip_tags", "_word_variants",
    "apply_theme", "backup_database_if_changed", "build_palette", "build_stylesheet",
    "build_ui_font", "connect_db", "db_session", "export_csv", "export_excel",
    "export_markdown", "export_pdf", "fetch_sound", "get_sound", "init_db", "like_pattern",
    "load_theme_name", "load_word_breakdown", "looks_like_zawgyi", "lookup_chinese",
    "lookup_myanmar", "lookup_myanmar_detailed", "lookup_myanmar_local", "main",
    "myanmar_definition_fragments", "normalize_chinese_entry", "normalize_myanmar_text",
    "rebuild_word_chars", "resolve_myanmar_font_family", "save_theme_name", "search_clauses",
    "search_ornagai", "split_chinese_entries", "store_sound",
    "ChineseBreakdownDialog", "VocabApp",
]


class _LookupSignals(QObject):
    finished = Signal(str, object, str, object)   # english, mm, mm source, cn


def _offline_notice():
    """Message shown instead of writing while the home server is offline.

    The offline fallback serves the local SQLite file read-only, so the
    server copy and the fallback copy can never diverge.
    """
    if not db_read_only():
        return None
    return ("Home server မချိတ်ဆက်နိုင်ပါ — လက်ရှိအခြေအနေတွင် ဒေတာ ဖတ်ရုံသက်သက်သာ "
            "အသုံးပြုနိုင်ပါသည်။ Server ပြန်လာပါက ထပ်မံ ပြင်ဆင်/ဖျက်နိုင်ပါမည်။")


class _SearchSignals(QObject):
    # category is object: PyQt would coerce None into "" for a str parameter.
    dictionary_ready = Signal(int, str, object, object)  # token, term, category, rows


class _SoundSignals(QObject):
    word_done = Signal(int, str, bool)      # word_id, english, success
    progress = Signal(int, int, int)        # done, total, failed
    play_ready = Signal(int, str, object)   # word_id, english, bytes


class ChineseBreakdownDialog(QDialog):
    """Character-by-character view of a Chinese entry (feature-do.md §7.2).

    Shows the whole-word meaning first, then one card per character with the
    contextual pinyin, English glosses and Myanmar glosses. Characters can be
    tapped to curate their Myanmar gloss; "Show as one word" persists
    breakdown_mode for words that should not be split."""

    def __init__(self, parent, chinese, word_myanmar, mode, entries, rows, word_id=None):
        super().__init__(parent)
        self.setWindowTitle("VocApp | စာလုံးလိုက် အဓိပ္ပာယ်")
        self.setModal(True)
        self._chinese = chinese
        self._word_myanmar = word_myanmar
        self._word_id = word_id
        self._mode = mode or "auto"
        self._entries = entries
        self._rows = rows
        self._sources, self._simplified = self._load_hanzi_meta()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)

        header = QLabel(chinese, objectName="breakdownHeader")
        header.setWordWrap(True)
        layout.addWidget(header)
        if word_myanmar:
            meaning = QLabel("စာလုံးတစ်ခုလုံး — %s" % word_myanmar, objectName="wordMeaning")
            meaning.setWordWrap(True)
            layout.addWidget(meaning)

        toggle_row = QHBoxLayout()
        toggle_row.setSpacing(8)
        if word_id:
            self.whole_toggle = QCheckBox("တစ်လုံးတည်း ပြမည် (မခွဲဘဲ)")
            self.whole_toggle.setChecked(self._mode == "whole")
            self.whole_toggle.toggled.connect(self._set_mode)
            toggle_row.addWidget(self.whole_toggle)
            rebuild_btn = QPushButton("ပြန်တည်ဆောက်မည်", objectName="softButton")
            rebuild_btn.clicked.connect(self._rebuild)
            toggle_row.addWidget(rebuild_btn)
        toggle_row.addStretch(1)
        layout.addLayout(toggle_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.cards_host = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_host)
        self.cards_layout.setContentsMargins(0, 4, 4, 4)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.cards_host)
        layout.addWidget(self.scroll, 1)

        self._populate()

        # Fill the available space (mobile-friendly), never larger than a
        # sane desktop size.
        if parent is not None:
            self.resize(min(parent.width() - 40, 720), min(parent.height() - 40, 680))
        else:
            self.resize(720, 680)

    # -- data -----------------------------------------------------------

    def _load_hanzi_meta(self):
        """hanzi char -> (source, simplified) maps for breakdown cards."""
        sources = {}
        simplified = {}
        if not self._rows:
            return sources, simplified
        needed = set()
        for row in self._rows:
            raw = row[2] or ""
            if raw:
                needed.add(raw)
                needed.update(_HANZI_RE.findall(raw))
        if not needed:
            return sources, simplified
        wanted = sorted(needed)
        with db_session() as conn:
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                for hanzi, source, simp in conn.execute(
                        "SELECT hanzi, source, simplified FROM hanzi "
                        "WHERE hanzi IN (%s)" % ",".join("?" * len(chunk)),
                        chunk):
                    sources[hanzi] = source or ""
                    if simp and simp != hanzi:
                        simplified[hanzi] = simp
        return sources, simplified

    def _reload(self):
        if not self._word_id:
            return
        data = load_word_breakdown(self._word_id)
        if not data:
            return
        (self._chinese, self._word_myanmar, self._mode,
         self._entries, self._rows) = data
        self._sources, self._simplified = self._load_hanzi_meta()
        self._populate()

    # -- persistence ----------------------------------------------------

    def _set_mode(self, whole):
        """Persist the split/whole choice so exceptions are curated once."""
        if not self._word_id:
            return
        notice = _offline_notice()
        if notice:
            # Read-only fallback: keep the checkbox truthful.
            self.whole_toggle.blockSignals(True)
            self.whole_toggle.setChecked(self._mode == "whole")
            self.whole_toggle.blockSignals(False)
            QMessageBox.information(self, "Server offline", notice)
            return
        mode = "whole" if whole else "auto"
        try:
            with db_session() as conn:
                conn.execute("UPDATE words SET breakdown_mode=? WHERE id=?",
                             (mode, self._word_id))
                rebuild_word_chars(conn, [self._word_id])
                conn.commit()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "သိမ်းမရပါ", f"ပုံစံ မပြောင်းနိုင်ပါ —\n{exc}")
            return
        self._mode = mode
        self._reload()

    def _rebuild(self):
        if not self._word_id:
            return
        notice = _offline_notice()
        if notice:
            QMessageBox.information(self, "Server offline", notice)
            return
        try:
            with db_session() as conn:
                rebuild_word_chars(conn, [self._word_id])
                conn.commit()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "သိမ်းမရပါ", f"ပြန်လည်တွက်ချက်မရပါ —\n{exc}")
            return
        self._reload()

    def _save_gloss(self, char, myanmar):
        """Curate the Myanmar gloss of one character.

        A gloss becomes source='curated'; an empty or "-" save means
        "explicitly no gloss" and writes source='tombstone' (blocks
        auto-suggestion, shows a "no gloss" chip). A tombstone for a
        character missing from the dictionary persists nothing and shows
        an info message instead."""
        notice = _offline_notice()
        if notice:
            QMessageBox.information(self, "Server offline", notice)
            return
        myanmar = normalize_myanmar_text(myanmar)
        if myanmar == "-":
            myanmar = ""
        if myanmar and looks_like_zawgyi(myanmar):
            QMessageBox.warning(
                self, "Zawgyi မထောက်ပံ့ပါ",
                "မြန်မာစာသည် Zawgyi ပုံစံဖြင့် ရေးထားနေနိုင်သည် — Unicode "
                "စာလုံးများသာ သိမ်းဆည်းနိုင်ပါသည်။")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        busy = True
        try:
            with db_session() as conn:
                now = datetime.datetime.now().isoformat(timespec="seconds")
                # An empty save is the dialog's tombstone: "no gloss".
                gloss_source = "curated" if myanmar else "tombstone"
                exists = conn.execute(
                    "SELECT 1 FROM hanzi WHERE hanzi=?", (char,)).fetchone()
                if not exists and gloss_source == "tombstone":
                    # A tombstone for a character unknown to the dictionary
                    # has nothing to block (auto-suggestion only targets
                    # existing rows), and inserting a row would wrongly make
                    # the unknown character count as "known" for word
                    # splitting — persist nothing.
                    persist = False
                elif exists:
                    persist = True
                    conn.execute(
                        "UPDATE hanzi SET myanmar=?, source=?, updated_at=? WHERE hanzi=?",
                        (myanmar, gloss_source, now, char))
                else:
                    persist = True
                    conn.execute(
                        "INSERT INTO hanzi (hanzi, myanmar, source, updated_at) "
                        "VALUES (?,?,?,?)", (char, myanmar, gloss_source, now))
                if persist:
                    # Propagate the curated gloss. Fast path: word_chars
                    # snapshots only copy myanmar, so patch existing
                    # per-character rows directly (index-backed). Catch-up:
                    # auto-mode words that still have a multi-character
                    # snapshot row containing this character — an entry
                    # stored whole because the character was unknown. Split
                    # words are already covered by the UPDATE; words with
                    # no snapshot rows at all are computed on demand when
                    # first shown. instr() instead of LIKE so non-CJK
                    # characters ("A", "_", "%") match literally.
                    conn.execute(
                        "UPDATE word_chars SET myanmar=? WHERE hanzi=?", (myanmar, char))
                    ids = [row[0] for row in conn.execute(
                        "SELECT id FROM words w WHERE w.breakdown_mode='auto' "
                        "AND EXISTS (SELECT 1 FROM word_chars c WHERE c.word_id=w.id "
                        "AND c.hanzi != ? AND instr(c.hanzi, ?) > 0)",
                        (char, char))]
                    if self._word_id and self._word_id not in ids:
                        ids.append(self._word_id)
                    if ids:
                        rebuild_word_chars(conn, ids)
                conn.commit()
        except sqlite3.Error as exc:
            QApplication.restoreOverrideCursor()
            busy = False
            QMessageBox.critical(
                self, "သိမ်းမရပါ", f"အဓိပ္ပာယ် မသိမ်းနိုင်ပါ —\n{exc}")
            return
        finally:
            if busy:  # skip when the except branch already restored it
                QApplication.restoreOverrideCursor()
        if not persist:
            # Nothing was written (see above) — say so instead of
            # silently dropping the user's "no gloss" action.
            QMessageBox.information(
                self, "ပြောင်းလဲရန် မရှိ",
                "%s သည် စာလုံးအဘိဓာန်တွင် မရှိ — ပိတ်ရန် အဓိပ္ပာယ်လည်း မရှိ၍ "
                "မည်သည့်ပြောင်းလဲမှုမှ မသိမ်းဆည်းပါ။" % char)
            return
        self._sources[char] = gloss_source
        self._reload()

    # -- UI -------------------------------------------------------------

    def _populate(self):
        while self.cards_layout.count() > 1:  # keep the trailing stretch
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        if not self._rows:
            empty = QLabel("—\nဤစကားလုံးအတွက် စာလုံးလိုက် အဓိပ္ပာယ် မရှိပါ။", objectName="mutedValue")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.cards_layout.insertWidget(0, empty)
            return
        insert_at = 0
        grouped = {}
        for row in self._rows:
            grouped.setdefault(row[0], []).append(row[1:])
        for entry in self._entries:
            group = grouped.get(entry["entry_index"])
            if not group:
                continue
            label = QLabel("%s" % entry["display"], objectName="entryLabel")
            label.setWordWrap(True)
            self.cards_layout.insertWidget(insert_at, label)
            insert_at += 1
            for position, hanzi, pinyin, english, myanmar, note in group:
                self.cards_layout.insertWidget(insert_at, self._build_card(
                    entry["entry_index"], position, hanzi, pinyin, english, myanmar, note))
                insert_at += 1

    def _build_card(self, entry_index, position, hanzi, pinyin, english, myanmar, note):
        card = QFrame(objectName="charCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(14, 10, 14, 12)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)

        hanzi_label = QLabel(hanzi, objectName="charHanzi")
        grid.addWidget(hanzi_label, 0, 0, 2, 1)

        pinyin_label = QLabel(pinyin or "—", objectName="charPinyin")
        grid.addWidget(pinyin_label, 0, 1)
        simplified = self._simplified.get(hanzi, "")
        if simplified:
            simp_label = QLabel("簡 %s" % simplified, objectName="charSimplified")
            simp_label.setToolTip("Simplified Chinese (အတိုကောက် တရုတ်စာ)")
            grid.addWidget(simp_label, 1, 1)
        english_label = QLabel(english or "—",
                               objectName="charEnglish" if english else "mutedValue")
        english_label.setWordWrap(True)
        grid.addWidget(english_label, 0, 2)
        myanmar_label = QLabel(myanmar or "—",
                               objectName="charMyanmar" if myanmar else "mutedValue")
        myanmar_label.setWordWrap(True)
        grid.addWidget(myanmar_label, 1, 2)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        editable = len(hanzi) <= 1  # whole-mode cards repeat words.myanmar
        if note:
            note_label = QLabel(note, objectName="charNote")
            note_label.setWordWrap(True)
            chips.addWidget(note_label)
        source = self._sources.get(hanzi, "")
        if editable:
            if source == "curated":
                chip = QLabel("စိစစ်ပြီး", objectName="curatedChip")
            elif source == "tombstone":
                chip = QLabel("အဓိပ္ပာယ်မရှိ", objectName="blankChip")
                chip.setToolTip("ရည်ရွယ်ချက်ဖြင့် ချန်ထားခြင်း — ပြန်ဖြည့်လိုပါက "
                                "အဓိပ္ပာယ်ရိုက်၍ Enter နှိပ်ပါ။")
            elif source == "note" and not myanmar:
                chip = QLabel("မှတ်ချက်", objectName="blankChip")
                chip.setToolTip("မှတ်ချက်ချည်းသာ — အလိုအလျောက် အကြံပြုမှု "
                                "ဆက်ရရှိနိုင်သည်။")
            else:
                chip = QLabel("အလိုအလျောက်", objectName="autoChip")
            chips.addWidget(chip)
        chips.addStretch(1)
        if editable:
            edit_btn = QPushButton("✎", objectName="softButton")
            edit_btn.setFixedWidth(40)
            edit_btn.setToolTip("ဤစာလုံး၏ မြန်မာအဓိပ္ပာယ် ပြင်ဆင်ရန်")
            edit_btn.clicked.connect(
                lambda _=False, ch=hanzi, current=myanmar: self._open_editor(card, ch, current))
            chips.addWidget(edit_btn)
        grid.addLayout(chips, 2, 0, 1, 3)
        card._editor = None
        return card

    def _open_editor(self, card, char, current):
        """Inline editor for the Myanmar gloss of one character."""
        if getattr(card, "_editor", None) is not None:
            card._editor.setVisible(not card._editor.isVisible())
            return
        editor = QWidget()
        row = QHBoxLayout(editor)
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(6)
        field = QLineEdit(current)
        field.setPlaceholderText("မြန်မာ အဓိပ္ပာယ် ရေးပါ…")
        save_btn = QPushButton("သိမ်းမည်", objectName="accentButton")
        cancel_btn = QPushButton("ပယ်ဖျက်", objectName="softButton")
        row.addWidget(field, 1)
        row.addWidget(save_btn)
        row.addWidget(cancel_btn)

        def commit():
            raw = normalize_myanmar_text(field.text())
            if raw == "-":
                self._save_gloss(char, "")  # explicit tombstone gesture
                return
            if raw == (current or "") and not raw:
                # Unchanged EMPTY save — never writes an accidental
                # tombstone on a gloss-less character.
                discard()
                return
            # An unchanged non-empty save still lands here on purpose:
            # it promotes an auto-suggested gloss to curated ("accept").
            self._save_gloss(char, raw)

        def discard():
            editor.setVisible(False)

        save_btn.clicked.connect(commit)
        cancel_btn.clicked.connect(discard)
        field.returnPressed.connect(commit)
        card._editor = editor
        card.layout().addWidget(editor, 3, 0, 1, 3)
        field.setFocus()


class VocabApp(QMainWindow):
    tree_columns = ("id", "english", "chinese", "category", "myanmar", "sound")

    def __init__(self):
        super().__init__()
        self.editing_id = None
        self.theme_name = load_theme_name()
        self._colors = THEMES[self.theme_name]
        # main() applies the theme before building the window; this keeps any
        # other entry point (and the headless smoke test) styled too.
        app = QApplication.instance()
        if app is not None:
            self.theme_name = apply_theme(app, self.theme_name)
        self.sort_col = 0
        self.sort_desc = False
        self.known_categories = list(CATEGORIES)
        self._lookup_inflight = set()
        self.lookup_signals = _LookupSignals()
        self.lookup_signals.finished.connect(self._apply_lookup)
        self.search_signals = _SearchSignals()
        self.search_signals.dictionary_ready.connect(self._on_dictionary_ready)
        self._dict_search_token = 0
        self._dict_search_inflight = None
        self._dict_search_latest = None
        self._lookup_timer = QTimer(self)
        self._lookup_timer.setSingleShot(True)
        self._lookup_timer.setInterval(800)
        self._lookup_timer.timeout.connect(self._start_lookup)

        self.sound_signals = _SoundSignals()
        self.sound_signals.word_done.connect(self._on_sound_saved)
        self.sound_signals.progress.connect(self._on_sound_progress)
        self.sound_signals.play_ready.connect(self._on_play_ready)
        self._sound_downloading = set()
        self._sound_lock = threading.Lock()
        self._sound_temp_files = {}
        self._backfill_running = False
        self._media_player = None
        self._audio_output = None
        if MULTIMEDIA_OK:
            self._media_player = QMediaPlayer(self)
            self._audio_output = QAudioOutput(self)
            self._media_player.setAudioOutput(self._audio_output)

        self.setWindowTitle("VocApp | စကားလုံး စုစည်းမှု")
        self.resize(1060, 700)
        self.setMinimumSize(700, 480)

        self.word_count_label = QLabel("စကားလုံး 0 လုံး")
        self.word_count_label.setObjectName("chipLabel")

        self.status_label = QLabel("အဆင်သင့် — စာလုံးလိုက် အဓိပ္ပာယ်ကြည့်ရန် တရုတ်ကော်လံကို နှိပ်ပါ")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())
        root.addWidget(self._build_editor())
        library = self._build_library()
        root.addWidget(library, 1)
        root.addWidget(self._build_statusbar())

        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.focus_search)
        QShortcut(QKeySequence("Escape"), self, activated=self.escape_search)
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self.play_selected_sound)
        QShortcut(QKeySequence("Ctrl+T"), self, activated=self.toggle_theme)

        self.reset_search(refresh=False)
        self._refresh_filter_options()
        self.load_words()
        self._apply_backend_state()
        # Backfill pronunciation audio for existing words once the window
        # is up; words already having audio are skipped, so this resumes
        # where the last run left off.
        QTimer.singleShot(2000, self.start_sound_backfill)

    def _apply_backend_state(self):
        """Reflect the active database backend in the window.

        PostgreSQL primary: everything works as usual (a short note that
        the data lives on the home server). Offline fallback: reads keep
        working but every write control is disabled, because the local
        SQLite file is then a read-only mirror of the server data.
        """
        if db_read_only():
            for button in (self.save_button, self.cancel_button, self.edit_btn,
                           self.delete_btn, self.add_cn_btn, self.cn_breakdown_btn):
                button.setEnabled(False)
            self.eng_sound_btn.setEnabled(False)
            self.status_label.setText(
                "Home server မချိတ်ဆက်နိုင် — ဖတ်ရုံသက်သက် (server ပြန်လာမှ "
                "ထည့်/ပြင်/ဖျက် နိုင်မည်)")
            return
        if current_backend()["mode"] == "postgres":
            self.status_label.setText(
                "Home server PostgreSQL နှင့် ချိတ်ဆက်ပြီး — ဒေတာအားလုံး server ပေါ်တွင် သိမ်းဆည်းနေသည်")

    def _build_header(self):
        header = QFrame(objectName="header")
        layout = QVBoxLayout(header)
        layout.setContentsMargins(28, 20, 28, 20)
        layout.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(18)
        title_row.addWidget(QLabel("VocApp", objectName="titleLabel"))
        title_row.addWidget(self.word_count_label)
        title_row.addStretch(1)
        self.theme_button = QPushButton(objectName="softButton")
        self.theme_button.setToolTip("အမှောင်နှင့် အလင်း အသွင်အပြင် ပြောင်းရန် (Ctrl+T)")
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_button.clicked.connect(self.toggle_theme)
        title_row.addWidget(self.theme_button)
        layout.addLayout(title_row)

        subtitle = QLabel("စကားလုံးတစ်လုံးချင်း စုဆောင်းပါ", objectName="subtitleLabel")
        layout.addWidget(subtitle)
        self._sync_theme_button()
        return header

    def _sync_theme_button(self):
        """Label the toggle with the theme it switches TO."""
        self.theme_button.setText(
            "☀ အလင်းအသွင်အပြင်" if self.theme_name == "black" else "☾ အမှောင်အသွင်အပြင်")

    def toggle_theme(self):
        self.set_theme("light" if self.theme_name == "black" else "black")

    def set_theme(self, name):
        if name not in THEMES:
            return
        self.theme_name = name
        self._colors = THEMES[name]
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, name)
        save_theme_name(name)
        self._sync_theme_button()
        # Inline hint colours were captured from the previous palette.
        for hint in (self.mm_hint, self.cn_hint):
            self._style_hint(hint)

    def _build_editor(self):
        card = QFrame(objectName="card")
        card.setContentsMargins(2, 2, 2, 2)
        outer = QVBoxLayout(card)
        outer.setContentsMargins(20, 14, 20, 16)

        inner = QHBoxLayout()
        inner.setSpacing(18)
        outer.addLayout(inner)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        inner.addLayout(form, 3)

        for col, text in enumerate(("အင်္ဂလိပ်", "မြန်မာ", "တရုတ် (ရွေးချယ်)", "အမျိုးအစား")):
            label = QLabel(text, objectName="sectionLabel")
            form.addWidget(label, 0, col)

        self.ent_eng = QLineEdit()
        self.ent_mm = QLineEdit()
        self.ent_cn = QLineEdit()
        self.combo_cat = QComboBox()
        self.combo_cat.addItems(CATEGORIES)
        # The English field gets a 🔊 button to preview its pronunciation
        # (plays the stored MP3 when available, fetches online otherwise).
        self.eng_sound_btn = QPushButton("🔊", objectName="softButton")
        self.eng_sound_btn.setFixedWidth(44)
        self.eng_sound_btn.setToolTip("ဤစကားလုံး၏ အသံထွက် နားထောင်ရန် (Ctrl+P)")
        self.eng_sound_btn.setEnabled(False)
        self.eng_sound_btn.clicked.connect(self.play_editor_sound)
        eng_holder = QWidget()
        eng_row = QHBoxLayout(eng_holder)
        eng_row.setContentsMargins(0, 0, 0, 0)
        eng_row.setSpacing(6)
        eng_row.addWidget(self.ent_eng, 1)
        eng_row.addWidget(self.eng_sound_btn)
        form.addWidget(eng_holder, 1, 0)
        # The Chinese field gets a 字 button that previews the per-character
        # breakdown before the word is even saved.
        self.cn_breakdown_btn = QPushButton("字", objectName="softButton")
        self.cn_breakdown_btn.setFixedWidth(44)
        self.cn_breakdown_btn.setToolTip("စာလုံးလိုက် အဓိပ္ပာယ် ကြိုကြည့်ရန်")
        self.cn_breakdown_btn.clicked.connect(self.preview_cn_breakdown)
        cn_holder = QWidget()
        cn_row = QHBoxLayout(cn_holder)
        cn_row.setContentsMargins(0, 0, 0, 0)
        cn_row.setSpacing(6)
        cn_row.addWidget(self.ent_cn, 1)
        cn_row.addWidget(self.cn_breakdown_btn)
        form.addWidget(cn_holder, 1, 2)
        for col, widget in ((1, self.ent_mm), (3, self.combo_cat)):
            form.addWidget(widget, 1, col)
        form.setColumnStretch(0, 3)
        form.setColumnStretch(1, 3)
        form.setColumnStretch(2, 3)
        form.setColumnStretch(3, 2)

        self.mm_hint = QLabel("", objectName="hintLabel")
        self.cn_hint = QLabel("", objectName="hintLabel")
        form.addWidget(self.mm_hint, 2, 1)
        form.addWidget(self.cn_hint, 2, 2)

        actions = QVBoxLayout()
        actions.setSpacing(7)
        inner.addLayout(actions, 0)

        self.save_button = QPushButton("သိမ်းဆည်းမည်", objectName="accentButton")
        self.save_button.clicked.connect(self.submit_word)
        self.cancel_button = QPushButton("ပြင်ဆင်မှု ပယ်ဖျက်မည်", objectName="softButton")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_edit)
        self.hint_label = QLabel("Enter = သိမ်း\nစာကြောင်းနှစ်ချက်နှိပ်လျှင် ပြင်ဆင်နိုင်", objectName="hintLabel")
        actions.addWidget(self.save_button)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.hint_label)
        actions.addStretch(1)

        self.ent_eng.returnPressed.connect(self.submit_word)
        self.ent_mm.returnPressed.connect(self.submit_word)
        self.ent_cn.returnPressed.connect(self.submit_word)
        self.ent_eng.installEventFilter(self)
        self.ent_eng.textChanged.connect(self._english_changed)
        self.ent_mm.textChanged.connect(self._mm_typed)
        self.ent_cn.textChanged.connect(self._cn_typed)

        return card

    def eventFilter(self, watched, event):
        if watched is self.ent_eng and event.type() == QEvent.FocusOut:
            self.auto_lookup()
        return super().eventFilter(watched, event)

    def _build_library(self):
        library = QWidget()
        layout = QVBoxLayout(library)
        layout.setContentsMargins(24, 14, 24, 16)
        layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(QLabel("သင်၏ စကားလုံးများ", objectName="cardTitle"))
        toolbar.addStretch(1)
        filter_label = QLabel("စစ်ထုတ်", objectName="mutedLabel")
        toolbar.addWidget(filter_label)
        self.filter_box = QComboBox()
        self.filter_box.addItem("အမျိုးအစား အားလုံး", None)
        for cat in CATEGORIES:
            self.filter_box.addItem(cat, cat)
        self.filter_box.currentIndexChanged.connect(self.load_words)
        toolbar.addWidget(self.filter_box)
        search_label = QLabel("ရှာဖွေ", objectName="mutedLabel")
        toolbar.addWidget(search_label)
        self.ent_search = QLineEdit()
        self.ent_search.setPlaceholderText(SEARCH_PLACEHOLDER)
        self.ent_search.setFixedWidth(280)
        # Debounce typing so the dictionary fallback does not run per keystroke.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.load_words)
        self.ent_search.textChanged.connect(self._on_search_text)
        toolbar.addWidget(self.ent_search)
        clear_btn = QPushButton("ရှင်းမည်", objectName="softButton")
        clear_btn.clicked.connect(self.reset_search)
        toolbar.addWidget(clear_btn)
        refresh_btn = QPushButton("အသစ်ယူမည်", objectName="softButton")
        refresh_btn.clicked.connect(self.load_words)
        toolbar.addWidget(refresh_btn)
        export_btn = QPushButton("ထုတ်ယူမည်…", objectName="softButton")
        export_btn.clicked.connect(self.export_words)
        toolbar.addWidget(export_btn)
        layout.addLayout(toolbar)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.tree_columns))
        self.tree.setHeaderLabels([COLUMN_LABELS.get(c, c.capitalize()) for c in self.tree_columns])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setSortingEnabled(False)
        header = self.tree.header()
        header.setStretchLastSection(True)
        header.sortIndicatorChanged.connect(self.on_sort_indicator)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        header.setSectionsMovable(False)
        for i, width in enumerate((48, 240, 200, 110, 270, 64)):
            self.tree.setColumnWidth(i, width)
        self.tree.setFrameShape(QFrame.StyledPanel)
        layout.addWidget(self.tree, 1)

        self.tree.itemDoubleClicked.connect(lambda *_: self.edit_word())
        self.tree.itemSelectionChanged.connect(self._update_sound_buttons)
        self.tree.itemClicked.connect(self._on_item_clicked)
        for key, slot in ((QKeySequence.Delete, self.delete_word),
                          (QKeySequence("Return"), self.edit_word)):
            shortcut = QShortcut(key, self.tree, activated=slot)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.edit_btn = QPushButton("ရွေးထားသည်ကို ပြင်ဆင် (Enter)", objectName="softButton")
        self.edit_btn.clicked.connect(self.edit_word)
        self.play_sound_btn = QPushButton("🔊 အသံနားထောင်", objectName="softButton")
        self.play_sound_btn.setToolTip("ရွေးထားသော စကားလုံး၏ အသံ နားထောင်ရန် (Ctrl+P)")
        self.play_sound_btn.setEnabled(False)
        self.play_sound_btn.clicked.connect(self.play_selected_sound)
        self.delete_btn = QPushButton("ရွေးထားသည်ကို ဖျက်မည်", objectName="dangerButton")
        self.delete_btn.clicked.connect(self.delete_word)
        self.add_cn_btn = QPushButton("ရွေးထားသည်သို့ တရုတ်စာ ထည့်မည်", objectName="softButton")
        self.add_cn_btn.clicked.connect(self.add_chinese)
        quiz_btn = QPushButton("ပုစ္ဆာ ဖွင့်မည်", objectName="accentButton")
        quiz_btn.clicked.connect(self.open_quiz)
        actions.addWidget(self.edit_btn)
        actions.addWidget(self.play_sound_btn)
        actions.addWidget(self.delete_btn)
        actions.addWidget(self.add_cn_btn)
        actions.addStretch(1)
        actions.addWidget(quiz_btn)
        layout.addLayout(actions)

        return library

    def _build_statusbar(self):
        status_frame = QFrame(objectName="statusFrame")
        layout = QHBoxLayout(status_frame)
        layout.setContentsMargins(24, 0, 24, 0)
        layout.setSpacing(0)
        self.status_label.setObjectName("statusLabel")
        layout.addWidget(self.status_label)
        layout.addStretch(1)
        status_frame.setFixedHeight(34)
        return status_frame

    def focus_search(self):
        self.ent_search.setFocus()

    def escape_search(self):
        if self.ent_search.hasFocus():
            self.reset_search()
            self.setFocus()

    def reset_search(self, *_args, refresh=True):
        self.filter_box.blockSignals(True)
        self.filter_box.setCurrentIndex(0)
        self.filter_box.blockSignals(False)
        self.ent_search.clear()
        self._search_timer.stop()  # clear() already scheduled a reload
        if refresh:
            self.load_words()

    def current_category_filter(self):
        return self.filter_box.currentData()

    def _on_search_text(self, *_args):
        self._search_timer.start()

    def on_sort_indicator(self, col, order):
        self.sort_col = col
        self.sort_desc = order == Qt.SortOrder.DescendingOrder
        self.load_words()

    def _item_word_id(self, item):
        """Return the real database id stored on a tree item (or None)."""
        word_id = item.data(0, Qt.ItemDataRole.UserRole)
        if word_id is None:
            try:
                word_id = int(item.text(0))
            except ValueError:
                return None
        return word_id

    def selected_word(self):
        items = self.tree.selectedItems()
        if not items:
            QMessageBox.information(self, "မှတ်ချက်", "ပထမ ဇယားထဲတွင် စကားလုံး ရွေးချယ်ပါ။")
            return None
        word_id = self._item_word_id(items[0])
        if word_id is None:
            if items[0].text(3) == "အဘိဓာန်":
                QMessageBox.information(
                    self, "အဘိဓာန် ရလဒ်",
                    "ဤစာကြောင်းသည် အဘိဓာန်မှ ရလဒ်ဖြစ်ပြီး သိမ်းဆည်းထားသော "
                    "စကားလုံး မဟုတ်ပါ — ပထမ သင်၏စုစည်းမှုထဲ ထည့်ပါ။")
            return None
        texts = [items[0].text(i) for i in range(5)]
        return word_id, texts

    def normalize_category(self, value):
        value = (value or "").strip()
        for cat in self.known_categories:
            if value.lower() == cat.lower():
                return cat
        return CATEGORIES[0]

    def _refresh_filter_options(self):
        """Add any category found in the database to the filter and editor combos."""
        with db_session() as conn:
            cats = [row[0] for row in conn.execute(
                "SELECT category FROM words "
                "WHERE category IS NOT NULL AND category != '' "
                "GROUP BY category ORDER BY LOWER(category)"
            ).fetchall()]
        for cat in cats:
            if cat not in self.known_categories:
                self.known_categories.append(cat)
                if self.combo_cat.findText(cat) == -1:
                    self.combo_cat.addItem(cat)
                if self.filter_box.findText(cat) == -1:
                    self.filter_box.addItem(cat, cat)

    def _set_hint(self, label, text, role=""):
        """Set a form hint; ``role`` is a palette key so a theme switch can
        recolour hints that are already showing."""
        label.setText(text)
        label.setProperty("hintRole", role or "")
        self._style_hint(label)

    def _style_hint(self, label):
        role = label.property("hintRole") or ""
        color = self._colors.get(role, "")
        label.setStyleSheet("color: %s;" % color if label.text() and color else "")

    def _english_changed(self, text):
        self._set_hint(self.mm_hint, "", "")
        self._set_hint(self.cn_hint, "", "")
        self.eng_sound_btn.setEnabled(MULTIMEDIA_OK and bool(normalize_myanmar_text(text)))
        if normalize_myanmar_text(text):
            self._lookup_timer.start()
        else:
            self._lookup_timer.stop()

    def _mm_typed(self):
        # Zawgyi renders as boxes with the bundled Unicode fonts — warn
        # while the text can still be fixed.
        if looks_like_zawgyi(self.ent_mm.text()):
            self._set_hint(self.mm_hint, "Zawgyi ဖြစ်နေနိုင် — Unicode စာလုံးသာ သုံးပါ", "danger_text")
        else:
            self._set_hint(self.mm_hint, "", "")

    def _cn_typed(self):
        self._set_hint(self.cn_hint, "", "")

    def auto_lookup(self):
        self._lookup_timer.stop()
        self._start_lookup()

    def _start_lookup(self):
        eng = normalize_myanmar_text(self.ent_eng.text())
        if not eng:
            return
        needs_mm = not self.ent_mm.text().strip()
        needs_cn = not self.ent_cn.text().strip()
        if not needs_mm and not needs_cn:
            return
        if eng in self._lookup_inflight:
            return
        self._lookup_inflight.add(eng)
        if needs_mm:
            local = os.path.isfile(ORNAGAI_DB)
            self._set_hint(self.mm_hint, "အဘိဓာန် ရှာနေ…" if local
                           else "အွန်လိုင်း ရှာနေ…", "muted")
        if needs_cn:
            self._set_hint(self.cn_hint, "အွန်လိုင်း ရှာနေ…", "muted")
        self.status_label.setText(f"“{eng}” ကို ရှာဖွေနေသည်…")
        threading.Thread(target=self._lookup_worker, args=(eng, needs_mm, needs_cn),
                         daemon=True).start()

    def _lookup_worker(self, eng, needs_mm, needs_cn):
        mm, mm_source, cn = None, "", None
        try:
            if needs_mm:
                mm, mm_source = lookup_myanmar_detailed(eng)
                mm_source = mm_source or ""
            if needs_cn:
                cn = lookup_chinese(eng)
        except Exception:
            pass
        finally:
            # always emit, otherwise the word stays in _lookup_inflight
            self.lookup_signals.finished.emit(eng, mm, mm_source, cn)

    def _apply_lookup(self, eng, mm, mm_source, cn):
        self._lookup_inflight.discard(eng)
        if normalize_myanmar_text(self.ent_eng.text()) != eng:
            return
        filled = []
        if mm and not self.ent_mm.text().strip():
            self.ent_mm.setText(normalize_myanmar_text(mm))
            self._set_hint(self.mm_hint,
                           "Found offline ✓" if mm_source == "offline"
                           else "အွန်လိုင်းမှ တွေ့ရှိ ✓", "accent_text")
            filled.append("Myanmar")
        elif self.mm_hint.property("hintRole") == "muted":
            self._set_hint(self.mm_hint, "မတွေ့ — ကိုယ်တိုင် ဖြည့်ပါ", "danger_text")
        if cn and not self.ent_cn.text().strip():
            self.ent_cn.setText(normalize_chinese_entry(cn))
            self._set_hint(self.cn_hint, "အွန်လိုင်းမှ တွေ့ရှိ ✓", "accent_text")
            filled.append("Chinese")
        elif self.cn_hint.property("hintRole") == "muted":
            self._set_hint(self.cn_hint, "မတွေ့ — ကိုယ်တိုင် ဖြည့်ပါ", "danger_text")
        if filled:
            self.status_label.setText(f"“{eng}” — {' & '.join(filled)} ဖြည့်ပြီး")
        else:
            self.status_label.setText(f"“{eng}” အတွက် ရလဒ်မတွေ့ — ကိုယ်တိုင် ဖြည့်သွင်းပါ")

    # ------------------------------------------------------------------ #
    # Pronunciation sounds: downloads store MP3 bytes in the words.sound
    # column; playback runs off the stored bytes (offline afterwards).
    # ------------------------------------------------------------------ #

    def _queue_sound_download(self, word_id, eng):
        """Download and store the MP3 for one word in the background."""
        if not eng or not word_id:
            return
        key = _sound_key(eng)
        with self._sound_lock:
            if key in self._sound_downloading:
                return
            self._sound_downloading.add(key)
        self.status_label.setText(f"“{eng}” အသံကို ဒေါင်းလုဒ်…")
        threading.Thread(target=self._sound_download_worker, args=(word_id, eng),
                         daemon=True).start()

    def _sound_download_worker(self, word_id, eng):
        ok = False
        try:
            data = fetch_sound(eng)
            if data:
                store_sound(word_id, data)
                ok = True
        except Exception:
            ok = False
        finally:
            with self._sound_lock:
                self._sound_downloading.discard(_sound_key(eng))
        self.sound_signals.word_done.emit(word_id, eng, ok)

    def start_sound_backfill(self):
        """Download audio for every existing word that has none (startup job)."""
        if db_read_only():
            # Offline fallback: downloads cannot be stored, so nothing to do.
            return
        if self._backfill_running:
            return
        with db_session() as conn:
            rows = conn.execute(
                "SELECT id, english FROM words "
                "WHERE sound IS NULL AND TRIM(english) != '' ORDER BY id"
            ).fetchall()
        # Group by normalized English term: duplicate rows share one
        # download, and case variants ("Apple"/"apple") must not compete for
        # the same in-flight key.
        groups = {}
        for word_id, eng in rows:
            key = _sound_key(eng)
            if not key:
                continue
            group = groups.setdefault(key, [eng.strip(), []])
            group[1].append(word_id)
        pending = [(eng, ids) for eng, ids in groups.values() if eng]
        if not pending:
            return
        self._backfill_running = True
        self.sound_signals.progress.emit(0, len(pending), 0)
        threading.Thread(target=self._backfill_worker, args=(pending,), daemon=True).start()

    def _download_sound_group(self, eng, word_ids):
        """Worker-thread body. Returns True when audio was stored, False when
        the word has no audio, _DOWNLOAD_BUSY when another download owns it."""
        key = _sound_key(eng)
        with self._sound_lock:
            owner = key not in self._sound_downloading
            if owner:
                self._sound_downloading.add(key)
        if not owner:
            return _DOWNLOAD_BUSY
        try:
            data = fetch_sound(eng)
            if not data:
                return False
            for word_id in word_ids:
                store_sound(word_id, data)
            return True
        finally:
            with self._sound_lock:
                self._sound_downloading.discard(key)

    @staticmethod
    def _group_has_no_sound(word_ids):
        placeholders = ",".join("?" * len(word_ids))
        try:
            with db_session(timeout=30) as conn:
                row = conn.execute(
                    "SELECT COUNT(*) FROM words WHERE id IN (%s) AND sound IS NULL"
                    % placeholders, word_ids).fetchone()
        except sqlite3.Error:
            return True
        return bool(row and row[0])

    def _backfill_worker(self, pending):
        total = len(pending)
        done = failed = 0
        try:
            workers = min(DOWNLOAD_WORKERS, total)
            for (eng, word_ids), ok in _parallel_run(
                    lambda item: self._download_sound_group(*item),
                    pending, workers):
                done += 1
                if ok is _DOWNLOAD_BUSY:
                    # A manual download owns this term; it may or may not
                    # have filled these rows, so check before reporting.
                    if self._group_has_no_sound(word_ids):
                        failed += 1
                else:
                    if ok is not True:
                        failed += 1
                    # Results (and progress) are emitted from this one thread
                    # so the status bar sees a monotonic done count.
                    self.sound_signals.word_done.emit(
                        word_ids[0], eng, bool(ok))
                self.sound_signals.progress.emit(done, total, failed)
        finally:
            if done < total:
                # Never leave the UI stuck on "Downloading sounds…" if a
                # worker dies mid-run; the rest will retry next start.
                self.sound_signals.progress.emit(
                    total, total, failed + (total - done))

    def _on_sound_saved(self, word_id, eng, ok):
        self._set_item_sound_icon(word_id, ok)
        if self._backfill_running:
            # The progress line is already covering the status bar.
            return
        if ok:
            self.status_label.setText(f"“{eng}” အသံ သိမ်းဆည်းပြီး")
        else:
            self.status_label.setText(f"“{eng}” အသံ အွန်လိုင်းတွင် မရ — နောက်အကြိမ် ပြန်စမ်းမည်")
        self._update_sound_buttons()

    def _on_sound_progress(self, done, total, failed):
        self._sound_progress_state = (done, total, failed)
        if total and done < total:
            # A recently played sound keeps its status line for a moment.
            if time.time() - getattr(self, "_sound_last_play", 0) < 5:
                return
            detail = f"အသံများ ဒေါင်းလုဒ်နေ… {done}/{total}"
            if failed:
                detail += f" ({failed} လုံး မရ)"
            self.status_label.setText(detail)
            return
        self._backfill_running = False
        message = f"အသံ ဒေါင်းလုဒ် ပြီး — {total} လုံးအနက် {total - failed} လုံး ရရှိ"
        if failed:
            message += f"။ {failed} လုံးကို နောက်အကြိမ် ပြန်စမ်းမည်"
        self.status_label.setText(message)
        self._update_sound_buttons()

    def _set_item_sound_icon(self, word_id, has_sound):
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if self._item_word_id(item) == word_id:
                item.setText(5, "🔊" if has_sound else "")
                return

    def _update_sound_buttons(self):
        items = self.tree.selectedItems()
        has_audio = bool(items) and bool(items[0].text(5))
        self.play_sound_btn.setEnabled(MULTIMEDIA_OK and has_audio)
        if not MULTIMEDIA_OK:
            self.play_sound_btn.setToolTip("ဖွင့်၍မရ — PySide6.QtMultimedia မရှိပါ")

    def _on_item_clicked(self, item, column):
        """Column 5 (Sound) plays the pronunciation; column 2 (Chinese) opens
        the per-character breakdown dialog."""
        if item is None or self._item_word_id(item) is None:
            return
        if column == 5:
            self.tree.clearSelection()
            item.setSelected(True)
            self.play_selected_sound()
        elif column == 2:
            # A double-click on the same cell opens the editor; ignore the
            # second click of that gesture so the dialog does not reopen.
            now = time.monotonic()
            if now - getattr(self, "_breakdown_opened_at", 0.0) < 0.6:
                return
            self._breakdown_opened_at = now
            self.tree.clearSelection()
            item.setSelected(True)
            self.show_chinese_breakdown(self._item_word_id(item))

    def show_chinese_breakdown(self, word_id):
        """Open the character-by-character view for one library word."""
        data = load_word_breakdown(word_id)
        if not data:
            self.status_label.setText("ဤစကားလုံးတွင် ခွဲပြရန် တရုတ်စာ မရှိပါ")
            return
        chinese, myanmar, mode, entries, rows = data
        ChineseBreakdownDialog(self, chinese, myanmar, mode, entries, rows,
                               word_id=word_id).exec()

    def preview_cn_breakdown(self):
        """Preview the breakdown of the Chinese entry being typed (no save).

        Uses the in-memory parser + shared hanzi dictionary; nothing is
        written to the database."""
        cn = normalize_chinese_entry(normalize_myanmar_text(self.ent_cn.text()))
        if not cn or not _HANZI_RE.search(cn):
            self.status_label.setText("ကြိုပြသရန် တရုတ်စာလုံး ရိုက်ထည့်ပါ")
            return
        entries = split_chinese_entries(cn)
        needed = set()
        for entry in entries:
            chars = _HANZI_RE.findall(entry["core"])
            needed.update(chars)
            needed.add(entry["core"])
            needed.add("".join(chars))
        with db_session() as conn:
            glosses = _hanzi_glosses(conn, needed)
        rows = []
        for entry in entries:
            chars = _HANZI_RE.findall(entry["core"])
            whole = len(chars) > 1 and any(ch not in glosses for ch in chars)
            for row in _entry_rows(entry, glosses, whole):
                rows.append((entry["entry_index"],) + row)
        ChineseBreakdownDialog(self, cn, "", "auto", entries, rows, word_id=None).exec()

    def play_selected_sound(self):
        """Play the stored MP3 for the selected list row (Ctrl+P)."""
        items = self.tree.selectedItems()
        if not items:
            self.status_label.setText("အသံနားထောင်ရန် ပထမ စကားလုံး ရွေးပါ")
            return
        word_id = self._item_word_id(items[0])
        eng = items[0].text(1)
        data = get_sound(word_id) if word_id else None
        if data:
            self._play_sound_bytes(eng, data)
            self.status_label.setText(f"“{eng}” အသံ ဖွင့်နေသည်")
            return
        if not MULTIMEDIA_OK:
            self.status_label.setText("ဖွင့်၍မရ — PySide6.QtMultimedia မရှိပါ")
            return
        key = _sound_key(eng)
        with self._sound_lock:
            if key in self._sound_downloading:
                return
            self._sound_downloading.add(key)
        self.status_label.setText(f"“{eng}” အသံ မသိမ်းရသေး — အွန်လိုင်းမှ ယူနေ…")
        threading.Thread(target=self._play_online_worker, args=(word_id, eng),
                         daemon=True).start()

    def play_editor_sound(self):
        """Play the pronunciation of the word being typed in the editor."""
        eng = normalize_myanmar_text(self.ent_eng.text()).strip()
        if not eng:
            self.status_label.setText("အသံအတွက် ပထမ အင်္ဂလိပ်စာလုံး ရိုက်ပါ")
            return
        with db_session() as conn:
            row = conn.execute(
                "SELECT sound FROM words "
                "WHERE LOWER(english) = LOWER(?) AND sound IS NOT NULL LIMIT 1",
                (eng,),
            ).fetchone()
        if row and row[0]:
            self._play_sound_bytes(eng, row[0])
            self.status_label.setText(f"“{eng}” အသံ ဖွင့်နေသည်")
            return
        if not MULTIMEDIA_OK:
            self.status_label.setText("ဖွင့်၍မရ — PySide6.QtMultimedia မရှိပါ")
            return
        key = _sound_key(eng)
        with self._sound_lock:
            if key in self._sound_downloading:
                return
            self._sound_downloading.add(key)
        self.status_label.setText(f"“{eng}” အသံကို အွန်လိုင်းမှ ယူနေ…")
        threading.Thread(target=self._play_online_worker, args=(None, eng), daemon=True).start()

    def _play_online_worker(self, word_id, eng):
        data = None
        try:
            data = fetch_sound(eng)
        except Exception:
            data = None
        if data and word_id:
            try:
                store_sound(word_id, data)
            except sqlite3.Error:
                # Read-only fallback (or a busy file): play without storing;
                # the download repeats after the server is back.
                pass
        with self._sound_lock:
            self._sound_downloading.discard(_sound_key(eng))
        self.sound_signals.play_ready.emit(word_id or 0, eng, data)

    def _on_play_ready(self, word_id, eng, data):
        if data:
            if word_id:
                self._set_item_sound_icon(word_id, True)
                self._update_sound_buttons()
            self._play_sound_bytes(eng, data)
            self.status_label.setText(f"“{eng}” အသံ ဖွင့်နေသည်")
        else:
            self.status_label.setText(f"“{eng}” အသံ အွန်လိုင်းတွင် မတွေ့")

    def _play_sound_bytes(self, term, data):
        if not MULTIMEDIA_OK:
            self.status_label.setText("ဖွင့်၍မရ — PySide6.QtMultimedia မရှိပါ")
            return
        try:
            self._sound_last_play = time.time()
            path = self._sound_temp_files.get(term)
            if path is None or not os.path.exists(path) or os.path.getsize(path) != len(data):
                handle, path = tempfile.mkstemp(prefix="vocapp_", suffix=".mp3")
                with os.fdopen(handle, "wb") as out:
                    out.write(data)
                self._sound_temp_files[term] = path
            self._media_player.stop()
            self._media_player.setSource(QUrl.fromLocalFile(path))
            self._media_player.play()
        except Exception as exc:
            self.status_label.setText(f"အသံ မဖွင့်နိုင် — {exc}")

    def submit_word(self):
        if self.editing_id is None:
            self.save_word()
        else:
            self.update_word()

    def _read_form(self):
        eng = normalize_myanmar_text(self.ent_eng.text())
        mm = normalize_myanmar_text(self.ent_mm.text())
        cn_raw = normalize_myanmar_text(self.ent_cn.text())
        cn = normalize_chinese_entry(cn_raw)
        if cn_raw and cn != cn_raw:
            # Show the converted text in the field (signals blocked so the hint survives).
            self.ent_cn.blockSignals(True)
            self.ent_cn.setText(cn)
            self.ent_cn.blockSignals(False)
            self._set_hint(self.cn_hint, "Traditional + pinyin အဖြစ် အလိုအလျောက် ပြောင်းပြီး ✓", "accent_text")
        cat = self.normalize_category(self.combo_cat.currentText())
        if not eng or not mm:
            QMessageBox.warning(self, "သတိပေးချက်", "အင်္ဂလိပ်နှင့် မြန်မာစာလုံး လိုအပ်ပါသည်!")
            (self.ent_eng if not eng else self.ent_mm).setFocus()
            return None
        if looks_like_zawgyi(mm):
            QMessageBox.warning(
                self, "Zawgyi မထောက်ပံ့ပါ",
                "မြန်မာစာသည် Zawgyi ပုံစံဖြင့် ရေးထားနေနိုင်သည် — Unicode "
                "စာလုံးများသာ သိမ်းဆည်းနိုင်ပါသည်။ Zawgyi→Unicode ပြောင်းပြီးမှ "
                "ပြန်ကြိုးစားပါ။")
            self.ent_mm.setFocus()
            return None
        return eng, cn, mm, cat

    def save_word(self):
        values = self._read_form()
        if not values:
            return
        notice = _offline_notice()
        if notice:
            QMessageBox.information(self, "Server offline", notice)
            return
        eng, cn, mm, cat = values
        try:
            with db_session() as conn:
                word_id = insert_returning_id(
                    conn,
                    "INSERT INTO words (english, chinese, myanmar, category) VALUES (?,?,?,?)",
                    (eng, cn, mm, cat),
                )
                rebuild_word_chars(conn, [word_id])
                conn.commit()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "သိမ်းမရပါ", f"စကားလုံး မသိမ်းနိုင်ပါ —\n{exc}")
            return
        self.clear_form()
        self._clear_filter()
        self._refresh_filter_options()
        self.load_words()
        self._reveal_word(word_id)
        self._queue_sound_download(word_id, eng)
        self.status_label.setText(f"“{eng}” ကို {cat} အဖြစ် သိမ်းပြီး")
        self.ent_eng.setFocus()

    def add_chinese(self):
        notice = _offline_notice()
        if notice:
            QMessageBox.information(self, "Server offline", notice)
            return
        found = self.selected_word()
        if not found:
            return
        word_id, _values = found
        cn = normalize_chinese_entry(normalize_myanmar_text(self.ent_cn.text()))
        if not cn:
            QMessageBox.warning(self, "သတိပေးချက်", "ပထမ တရုတ်အဓိပ္ပာယ် ရိုက်ထည့်ပါ။")
            return
        try:
            with db_session() as conn:
                conn.execute("UPDATE words SET chinese=? WHERE id=?", (cn, word_id))
                rebuild_word_chars(conn, [word_id])
                conn.commit()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "သိမ်းမရပါ", f"တရုတ်စာ မသိမ်းနိုင်ပါ —\n{exc}")
            return
        self.ent_cn.clear()
        self.load_words()
        self.status_label.setText(f"#{word_id} စကားလုံးသို့ တရုတ်စာ ထည့်ပြီး")

    def edit_word(self):
        found = self.selected_word()
        if not found:
            return
        word_id, values = found
        self.ent_eng.setText(values[1])
        self.ent_cn.setText(values[2])
        self.ent_mm.setText(values[4])
        self.combo_cat.setCurrentText(self.normalize_category(values[3]))
        self.editing_id = word_id
        self._editing_english = values[1]
        self.save_button.setText("ပြင်ဆင်သိမ်းမည်")
        self.cancel_button.setEnabled(True)
        self.ent_eng.setFocus()
        self.status_label.setText(f"#{word_id} ကို ပြင်ဆင်နေ — ပြင်ဆင်သိမ်းမည် နှိပ်ပါ")

    def update_word(self):
        values = self._read_form()
        if not values:
            return
        notice = _offline_notice()
        if notice:
            QMessageBox.information(self, "Server offline", notice)
            return
        eng, cn, mm, cat = values
        word_id = self.editing_id
        previous_english = getattr(self, "_editing_english", None)
        english_changed = eng.strip().lower() != (previous_english or "").strip().lower()
        try:
            with db_session() as conn:
                if english_changed:
                    conn.execute(
                        "UPDATE words SET english=?, chinese=?, myanmar=?, category=?, "
                        "sound=NULL WHERE id=?",
                        (eng, cn, mm, cat, word_id),
                    )
                else:
                    conn.execute(
                        "UPDATE words SET english=?, chinese=?, myanmar=?, category=? WHERE id=?",
                        (eng, cn, mm, cat, word_id),
                    )
                rebuild_word_chars(conn, [word_id])
                conn.commit()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "သိမ်းမရပါ", f"စကားလုံး မပြင်နိုင်ပါ —\n{exc}")
            return
        self.cancel_edit()
        self._clear_filter()
        self._refresh_filter_options()
        self.load_words()
        self._reveal_word(word_id)
        # Re-download when the English word changed or no audio exists yet.
        if english_changed or get_sound(word_id) is None:
            self._queue_sound_download(word_id, eng)
        self.status_label.setText(f"#{word_id} စကားလုံး ပြင်ပြီး")
        self.ent_eng.setFocus()

    def cancel_edit(self):
        self.editing_id = None
        self._editing_english = None
        self.save_button.setText("သိမ်းဆည်းမည်")
        self.cancel_button.setEnabled(False)
        self.combo_cat.setCurrentText(CATEGORIES[0])
        self.clear_form()

    def _clear_filter(self):
        if self.ent_search.text():
            self.ent_search.blockSignals(True)
            self.ent_search.clear()
            self.ent_search.blockSignals(False)
        if self.filter_box.currentIndex() != 0:
            self.filter_box.blockSignals(True)
            self.filter_box.setCurrentIndex(0)
            self.filter_box.blockSignals(False)

    def _reveal_word(self, word_id):
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if self._item_word_id(item) == word_id:
                self.tree.clearSelection()
                item.setSelected(True)
                self.tree.scrollToItem(item)
                break

    def clear_form(self):
        self.ent_eng.clear()
        self.ent_mm.clear()
        self.ent_cn.clear()
        self._set_hint(self.mm_hint, "", "")
        self._set_hint(self.cn_hint, "", "")
        self._lookup_timer.stop()

    def delete_word(self):
        notice = _offline_notice()
        if notice:
            QMessageBox.information(self, "Server offline", notice)
            return
        items = self.tree.selectedItems()
        if not items:
            return
        ids = []
        for item in items:
            word_id = self._item_word_id(item)
            if word_id is None:
                if item.text(3) == "အဘိဓာန်":
                    QMessageBox.information(
                        self, "အဘိဓာန် ရလဒ်",
                        "အဘိဓာန် ရလဒ်များသည် သိမ်းဆည်းထားသော စကားလုံးများ မဟုတ် — ဖျက်စရာ မရှိပါ။")
                return
            ids.append(word_id)
        answer = QMessageBox.question(
            self, "အတည်ပြုချက်", f"ရွေးထားသော စကားလုံး {len(ids)} လုံး ဖျက်မလား?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            with db_session() as conn:
                # PRAGMA foreign_keys = ON ensures ON DELETE CASCADE removes word_chars rows.
                conn.executemany("DELETE FROM words WHERE id=?",
                                 [(word_id,) for word_id in ids])
                conn.commit()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "ဖျက်မရပါ", f"စကားလုံး မဖျက်နိုင်ပါ —\n{exc}")
            return
        self._refresh_filter_options()
        self.load_words()
        self.status_label.setText(f"စကားလုံး {len(ids)} လုံး ဖျက်ပြီး")

    def _current_rows(self):
        """Run the query matching the current filter, search and sort state."""
        term = normalize_myanmar_text(self.ent_search.text())

        category = self.current_category_filter()
        order = "DESC" if self.sort_desc else "ASC"
        if not 0 <= self.sort_col < len(self.tree_columns):
            self.sort_col = 0
        col = self.tree_columns[self.sort_col]
        if col == "id":
            sql_order = f"words.id {order}"
        elif col == "sound":
            # Words that already have audio group together.
            sql_order = f"(words.sound IS NULL) {order}, words.id DESC"
        else:
            # LOWER() sorts case-insensitively on both SQLite and PostgreSQL.
            sql_order = f"LOWER({col}) {order}, words.id DESC"
        clauses = []
        params = []
        if category:
            clauses.append("(LOWER(category) = LOWER(?))")
            params.append(category)
        if term:
            # Word fields + per-character Myanmar glosses (search_clauses);
            # keeps the % / _ literal-escaping contract of like_pattern().
            clause, search_params = search_clauses(term)
            clauses.append(clause)
            params.extend(search_params)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        # Only the presence of audio is needed for the list's 🔊 column —
        # never pull the MP3 BLOBs (14+ MB across the table) into memory.
        select_cols = [
            "(words.sound IS NOT NULL)" if column == "sound" else column
            for column in self.tree_columns
        ]
        with db_session() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(select_cols)} FROM words {where} ORDER BY {sql_order}",
                params,
            ).fetchall()
        return rows

    def load_words(self, *_args):
        rows = self._current_rows()
        term = normalize_myanmar_text(self.ent_search.text())
        category = self.current_category_filter()
        self._dict_search_token += 1
        token = self._dict_search_token

        self.tree.clear()
        for row_number, row in enumerate(rows, start=1):
            # Query order is (id, english, chinese, category, myanmar, sound).
            word_id, english, chinese, row_category, myanmar, sound = (
                row[0], row[1], row[2],
                row[3] if len(row) > 4 and row[3] else CATEGORIES[0],
                row[4] if len(row) > 4 else "",
                row[5] if len(row) > 5 else None,
            )
            # Show a sequential number 1..N for the current view; keep the
            # real database id in the item's UserRole data for edit/delete.
            item = QTreeWidgetItem((
                str(row_number), english or "", chinese or "", row_category,
                myanmar or "", "🔊" if sound else "",
            ))
            item.setData(0, Qt.ItemDataRole.UserRole, word_id)
            item.setTextAlignment(5, Qt.AlignmentFlag.AlignCenter)
            item.setToolTip(
                5,
                "နှိပ်၍ အသံနားထောင်"
                if sound else "နှိပ်၍ ဒေါင်းလုဒ် + နားထောင်",
            )
            self.tree.addTopLevelItem(item)

        searching = bool(not rows and term and re.search(r"[A-Za-z]", term))
        if searching:
            # The dictionary fallback may scan the whole Ornagai table; keep
            # it off the UI thread. _on_dictionary_ready fills the rows.
            self._start_dictionary_search(token, term, category)
        elif not rows:
            self._add_empty_message(term, category)

        self.tree.header().setSortIndicator(
            self.sort_col,
            Qt.SortOrder.DescendingOrder if self.sort_desc else Qt.SortOrder.AscendingOrder,
        )
        total = self._total_count()
        self.word_count_label.setText(f"စကားလုံး {total} လုံး")
        parts = []
        if category:
            parts.append(f"အမျိုးအစား — {category}")
        if term:
            parts.append(f"စစ်ထုတ် — \u201c{term}\u201d")
        if searching:
            parts.insert(0, "အဘိဓာန် ရှာဖွေနေ…")
        message = f"ပြသနေ — {len(rows)} လုံး"
        if parts:
            message += " • " + " • ".join(parts)
        self.status_label.setText(self._with_download_status(message))

    def _start_dictionary_search(self, token, term, category):
        """Single-flight the fallback: typing pauses must not pile up scans
        of the 56 MB dictionary on stale terms."""
        self._dict_search_latest = (token, term, category)
        if self._dict_search_inflight == (term, category):
            return
        self._dict_search_inflight = (term, category)
        threading.Thread(
            target=self._dictionary_search_worker,
            args=(token, term, category), daemon=True).start()

    def _dictionary_search_worker(self, token, term, category):
        rows = []
        try:
            rows = search_ornagai(term)
        except Exception:
            rows = []
        finally:
            if self._dict_search_inflight == (term, category):
                self._dict_search_inflight = None
            latest = self._dict_search_latest
            if latest and latest[1:] == (term, category):
                token = latest[0]  # a refresh reused this running search
            self.search_signals.dictionary_ready.emit(token, term, category, rows)

    def _on_dictionary_ready(self, token, term, category, dict_rows):
        current_term = normalize_myanmar_text(self.ent_search.text())
        if (token != self._dict_search_token or term != current_term
                or category != self.current_category_filter()):
            return
        dict_scope = ("ဤအမျိုးအစားတွင် မရှိ" if category
                      else "သင်၏ စုစည်းမှုတွင် မရှိ")
        if dict_rows:
            self._add_dictionary_rows(dict_rows, dict_scope)
            parts = [f"အဘိဓာန် ရလဒ် {len(dict_rows)} ခု — {dict_scope}"]
        else:
            self._add_empty_message(term, category)
            parts = ["ရလဒ် မရှိပါ။"]
        if category:
            parts.append(f"အမျိုးအစား — {category}")
        if term:
            parts.append(f"စစ်ထုတ် — \u201c{term}\u201d")
        self.status_label.setText(self._with_download_status(" • ".join(parts)))

    def _add_dictionary_rows(self, dict_rows, dict_scope):
        for headword, definition in dict_rows:
            item = QTreeWidgetItem(("—", headword, "", "အဘိဓာန်", definition, ""))
            item.setTextAlignment(0, Qt.AlignmentFlag.AlignCenter)
            headword_font = item.font(1)
            headword_font.setItalic(True)
            item.setFont(1, headword_font)
            item.setToolTip(
                3, "Ornagai အဘိဓာန်မှ ရလဒ် — %s" % dict_scope)
            self.tree.addTopLevelItem(item)

    def _add_empty_message(self, term, category):
        if term:
            message = "“%s” နှင့် ကိုက်ညီသော စကားလုံး မရှိ — အခြားရှာကြည့်ပါ" % term
        elif category:
            message = "%s အမျိုးအစား စကားလုံး မရှိသေး — အထက်တွင် ထည့်ပါ" % category
        else:
            message = "သင်၏ စုစည်းမှု ဗလာဖြစ်နေသည် — ပထမ စကားလုံးကို အထက်တွင် ထည့်ပါ"
        item = QTreeWidgetItem(("", message, "", "", "", ""))
        item.setForeground(1, self.palette().color(self.palette().ColorRole.Mid))
        self.tree.addTopLevelItem(item)

    def _with_download_status(self, text):
        """Keep the sound-download progress visible after list refreshes."""
        if db_read_only():
            text += " • Server offline — ဖတ်ရုံသက်သက်"
        if not self._backfill_running:
            return text
        done, total, failed = getattr(self, "_sound_progress_state", (0, 0, 0))
        detail = f" • အသံများ ဒေါင်းလုဒ်… {done}/{total}"
        if failed:
            detail += f" ({failed} လုံး မရ)"
        return text + detail

    def _total_count(self):
        with db_session() as conn:
            return conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]

    def export_words(self):
        rows = self._current_rows()
        if not rows:
            QMessageBox.information(
                self, "ထုတ်ယူခြင်း", "လက်ရှိစစ်ထုတ်မှုတွင် ထုတ်ယူရန် စကားလုံး မရှိပါ။"
            )
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self, "စကားလုံးများ ထုတ်ယူမည်", "vocabulary.csv", EXPORT_FILTER
        )
        if not path:
            return
        extension = os.path.splitext(path)[1].lower()
        if extension not in EXPORT_FORMATS:
            # Fall back to the format the user picked in the file-type dropdown.
            for extension, (_exporter, filter_label) in EXPORT_FORMATS.items():
                if filter_label == selected_filter:
                    break
            path += extension
        if extension not in EXPORT_FORMATS:
            QMessageBox.warning(self, "ထုတ်ယူမှု မအောင်မြင်", "မထောက်ပံ့သော ဖိုင်အမျိုးအစား — %s" % extension)
            return
        exporter, _filter_label = EXPORT_FORMATS[extension]
        export_rows = [row[:len(EXPORT_HEADERS)] for row in rows]
        try:
            exporter(path, export_rows)
        except Exception as exc:
            QMessageBox.critical(self, "ထုတ်ယူမှု မအောင်မြင်", "%s ကို ရေး၍မရပါ —\n%s" % (path, exc))
            return
        word_count = len(rows)
        format_name = extension.lstrip(".").upper()
        self.status_label.setText(f"စကားလုံး {word_count} လုံးကို {format_name} အဖြစ် ထုတ်ယူပြီး — {path}")

    def open_quiz(self):
        category = self.current_category_filter()
        quiz = QDialog(self)
        quiz.setWindowTitle(
            "VocApp | အမြန်ပုစ္ဆာ — %s" % category if category
            else "VocApp | အမြန်ပုစ္ဆာ")
        quiz.resize(1040, 680)
        quiz.setMinimumSize(860, 520)

        layout = QVBoxLayout(quiz)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame(objectName="header")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(24, 16, 24, 16)
        header_layout.setSpacing(3)
        title = QLabel("အမြန်ပုစ္ဆာ", objectName="titleLabel")
        title.setStyleSheet("font-size: 16pt;")
        header_layout.addWidget(title)
        subtitle = QLabel(
            "သင်၏ စုစည်းမှုမှ ကျပန်း စကားလုံး ၁၀ လုံး" if not category
            else "%s အမျိုးအစားမှ ကျပန်း စကားလုံး ၁၀ လုံး" % category,
            objectName="subtitleLabel")
        subtitle.setTextFormat(Qt.TextFormat.PlainText)
        header_layout.addWidget(subtitle)
        layout.addWidget(header)

        body = QWidget(objectName="quizBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(20, 20, 20, 20)
        body_layout.setSpacing(12)

        quiz_tree = QTreeWidget()
        quiz_tree.setObjectName("quizTree")
        cols = ("#", "အင်္ဂလိပ်", "အမျိုးအစား", "မြန်မာ", "တရုတ်")
        quiz_tree.setColumnCount(len(cols))
        quiz_tree.setHeaderLabels(cols)
        quiz_tree.setRootIsDecorated(False)
        quiz_tree.setAlternatingRowColors(True)
        quiz_tree.setSortingEnabled(False)
        # Taller rows so Myanmar script and Chinese text stay readable.
        quiz_tree.setStyleSheet("QTreeWidget::item { height: 42px; }")
        header_view = quiz_tree.header()
        header_view.setStretchLastSection(True)
        header_view.setSectionsMovable(False)
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for column, (width, mode) in enumerate((
                (44, QHeaderView.ResizeMode.Fixed),
                (200, QHeaderView.ResizeMode.Stretch),
                (170, QHeaderView.ResizeMode.Fixed),
                (300, QHeaderView.ResizeMode.Fixed),
                (260, QHeaderView.ResizeMode.Fixed))):
            header_view.setSectionResizeMode(column, mode)
            quiz_tree.setColumnWidth(column, width)
        body_layout.addWidget(quiz_tree, 1)

        quiz_status = QLabel("", objectName="hintLabel")
        quiz_status.setTextFormat(Qt.TextFormat.PlainText)
        quiz_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_layout.addWidget(quiz_status)

        refresh_btn = QPushButton("ပုစ္ဆာအသစ် ယူမည် (F5)", objectName="accentButton")
        refresh_btn.setMinimumWidth(220)
        refresh_shortcut = QShortcut(QKeySequence("F5"), quiz)
        refresh_shortcut.activated.connect(lambda: refresh_btn.click())

        base_font = QApplication.font()

        def refresh_quiz():
            quiz_tree.clear()
            where = ""
            params = ()
            if category:
                where = " WHERE LOWER(category) = LOWER(?)"
                params = (category,)
            with db_session() as conn:
                rows = conn.execute(
                    "SELECT english, category, myanmar, chinese FROM words%s "
                    "ORDER BY RANDOM() LIMIT 10" % where,
                    params,
                ).fetchall()
                total = conn.execute(
                    "SELECT COUNT(*) FROM words%s" % where, params
                ).fetchone()[0]
            if not rows:
                rows = [("စကားလုံး ထည့်ပါ…", "—", "", "")] if not category else []
            for number, row in enumerate(rows, start=1):
                row = list(row)
                if not row[1]:
                    row[1] = CATEGORIES[0]
                item = QTreeWidgetItem(
                    (str(number),) + tuple(str(x or "") for x in row))
                # Centre the number column and size Myanmar/Chinese text up.
                item.setTextAlignment(0, Qt.AlignmentFlag.AlignCenter)
                item.setFont(0, QFont(base_font.family(), 11, QFont.Weight.Bold))
                item.setFont(3, QFont(base_font.family(), 12))
                item.setFont(4, QFont(base_font.family(), 12))
                quiz_tree.addTopLevelItem(item)
            if total:
                scope = "%s " % category if category else ""
                quiz_status.setText(
                    f"{total} လုံးအနက် {scope}ကျပန်း {len(rows)} လုံး ပြသနေ — "
                    "အသစ်အတွက် F5 နှိပ်ပါ")
            elif category:
                quiz_status.setText(f"{category} တွင် စကားလုံး မရှိသေး — ထည့်သွင်းပါ")
            else:
                quiz_status.setText("သင်၏ စုစည်းမှု ဗလာဖြစ်နေသည် — စကားလုံး ထည့်သွင်းပါ")

        refresh_btn.clicked.connect(refresh_quiz)
        body_layout.addWidget(refresh_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        layout.addWidget(body, 1)
        refresh_quiz()
        quiz.setWindowModality(Qt.WindowModality.WindowModal)
        quiz.exec()

    def closeEvent(self, event):
        """Remove temporary MP3 playback files created during this session."""
        if self._media_player is not None:
            try:
                self._media_player.stop()
            except Exception:
                pass
        for path in list(self._sound_temp_files.values()):
            try:
                if path and os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
        self._sound_temp_files.clear()
        super().closeEvent(event)


def main():
    init_db()
    app = QApplication(sys.argv)
    app.setApplicationName("VocApp")
    app.setDesktopFileName("vocapp")
    icon_path = os.path.join(BUNDLE_DIR, "assets", "icon.png")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    font_family = resolve_myanmar_font_family()
    app.setFont(build_ui_font(font_family))
    # VocabApp applies the saved theme (palette + stylesheet) before it builds
    # any widget, so the window is themed from its first paint.
    window = VocabApp()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
