import csv
import datetime
import hashlib
import html
import http.cookiejar
import json
import os
import pathlib
import queue
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from PySide6.QtCore import QMarginsF, QSettings, QSizeF, Qt, QEvent, QObject, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QIcon, QKeySequence, QPageLayout, QPageSize, QPalette,
    QPdfWriter, QShortcut, QTextDocument,
)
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

# In a PyInstaller onefile build, bundled data (fonts) lives in the temp
# _MEIPASS folder, but the database must stay next to the executable so it
# survives restarts.
BUNDLE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
# Frozen builds keep the DB beside the executable, not in the _MEIPASS temp dir.
_APP_HOME = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else BUNDLE_DIR
DATA_DIR = os.environ.get("VOCAPP_DATA_DIR") or _APP_HOME
# Fonts ship in the bundle next to the executable; VOCAPP_DATA_DIR may point
# at a separate data dir, so check both.
_font_dirs = [os.path.join(BUNDLE_DIR, "fonts"), os.path.join(DATA_DIR, "fonts")]
FONT_DIR = next((p for p in _font_dirs if os.path.isdir(p)), _font_dirs[0])
DB_FILE = os.path.join(DATA_DIR, "vocabulary.db")
SEARCH_PLACEHOLDER = "စာလုံးရှာဖွေရန်…"
CATEGORIES = ("TOEIC", "TextBook")
# Tree column headers in Myanmar (data values stay English).
COLUMN_LABELS = {"id": "ID", "english": "အင်္ဂလိပ်", "chinese": "တရုတ်",
                 "category": "အမျိုးအစား", "myanmar": "မြန်မာ", "sound": "အသံ"}

MYORDBOK_URL = "https://myordbok.com/definition?q="
# Pronunciation audio: the endpoint rejects requests without this Referer
# (HTTP 403 "Access denied"), so every fetch must send it.
SOUND_API_URL = "https://myordbok.com/api/pronunciation"
SOUND_REFERER = "https://myordbok.com/definition"
# Background downloads run in a small pool; the pacer below spaces their
# request starts so the site is not hammered by the parallel workers.
try:
    DOWNLOAD_WORKERS = max(1, min(8, int(os.environ.get("VOCAPP_SOUND_WORKERS", "4"))))
except ValueError:
    DOWNLOAD_WORKERS = 4
try:
    DOWNLOAD_INTERVAL = max(0.0, float(os.environ.get("VOCAPP_SOUND_INTERVAL", "0.5")))
except ValueError:
    DOWNLOAD_INTERVAL = 0.5
try:
    LOOKUP_WORKERS = max(1, min(8, int(os.environ.get("VOCAPP_LOOKUP_WORKERS", "2"))))
except ValueError:
    LOOKUP_WORKERS = 2
ORNAGAI_URL = "https://www.ornagai.com/index.php/api/word/?q="
# Offline English→Myanmar dictionary (optional Ornagai export). When present
# it answers lookups instantly and without network; the online services stay
# as fallback. Override the location with VOCAPP_ORNAGAI_DB. Like the fonts,
# it may live next to vocapp.py while VOCAPP_DATA_DIR points elsewhere.
_or_ornagai_paths = [os.path.join(p, "ornagai.db") for p in (DATA_DIR, BUNDLE_DIR)]
ORNAGAI_DB = os.environ.get("VOCAPP_ORNAGAI_DB") or next(
    (p for p in _or_ornagai_paths if os.path.isfile(p)), _or_ornagai_paths[0])
MDBG_URL = "https://www.mdbg.net/chinese/dictionary?client=opensearch-wdb-v1&wdqb="
HTTP_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Two complete colour sets. Every key must exist in both palettes: the
# stylesheet template, the runtime QPalette and the inline hint colours all
# look colours up by key, so a missing key shows up as a literal "%(key)s".
THEME_LIGHT = {
    "bg": "#f3f6fa",
    "header": "#13293d",
    "header_text": "#ffffff",
    "header_muted": "#b9c9d8",
    "accent": "#2a9d8f",
    "accent_hover": "#0b5f59",
    "accent_text": "#0b5f59",
    "on_accent": "#ffffff",
    "card": "#ffffff",
    "border": "#d7e0e8",
    "text": "#22313f",
    "muted": "#64798e",
    "stripe": "#f7fafc",
    "heading_text": "#13293d",
    "soft": "#e8eef3",
    "soft_hover": "#d6e1e9",
    "selected": "#d8eeeb",
    "selected_text": "#13293d",
    "danger": "#fbe9e7",
    "danger_text": "#a33a2b",
    "danger_hover": "#f4d5d0",
    "danger_disabled": "#c9b3ae",
    "scroll": "#e8eef3",
    "scroll_handle": "#c2d0db",
    "scroll_handle_hover": "#a9bccb",
    "tooltip_bg": "#13293d",
    "tooltip_text": "#ffffff",
}

# The black theme: near-black chrome, elevated grey cards, and the same teal
# accent brightened so it stays legible on dark surfaces.
THEME_BLACK = {
    "bg": "#0b0b0c",
    "header": "#000000",
    "header_text": "#ffffff",
    "header_muted": "#9aa3ab",
    "accent": "#2a9d8f",
    "accent_hover": "#34b8a7",
    "accent_text": "#6fd8cb",
    "on_accent": "#04110f",
    "card": "#151517",
    "border": "#2a2c30",
    "text": "#e6e8ea",
    "muted": "#9aa3ab",
    "stripe": "#1a1b1e",
    "heading_text": "#f2f4f6",
    "soft": "#232529",
    "soft_hover": "#2e3136",
    "selected": "#1f3d39",
    "selected_text": "#eafaf7",
    "danger": "#3a1c18",
    "danger_text": "#ff9d8c",
    "danger_hover": "#4a2320",
    "danger_disabled": "#7a5a54",
    "scroll": "#1b1d20",
    "scroll_handle": "#3a3e44",
    "scroll_handle_hover": "#4d525a",
    "tooltip_bg": "#202226",
    "tooltip_text": "#f0f2f4",
}

THEMES = {"black": THEME_BLACK, "light": THEME_LIGHT}
DEFAULT_THEME = "black"
# ui/theme is persisted here, beside the database, so the choice travels with
# the app data (and honours VOCAPP_DATA_DIR).
SETTINGS_FILE = os.path.join(DATA_DIR, "vocapp.ini")

MYANMAR_FONT_PRIORITY = (
    "Noto Sans Myanmar",
    "Noto Sans Myanmar UI",
    "Myanmar Text",
    "Padauk",
    "Myanmar3",
    "Pyidaungsu",
)


def _find_local_noto_font():
    """Return path to a bundled Noto Sans Myanmar Regular .ttf, searching recursively."""
    if not os.path.isdir(FONT_DIR):
        return None

    def static_ttfs():
        for dirpath, _dirnames, filenames in os.walk(FONT_DIR):
            for filename in sorted(filenames):
                lower = filename.lower()
                # variable fonts register under odd weights in some Qt
                # versions; the static Regular is the safe target
                if lower.endswith(".ttf") and "variablefont" not in lower:
                    yield os.path.join(dirpath, filename), lower

    for path, lower in static_ttfs():
        if "noto" in lower and (("sans" in lower and "regular" in lower) or "normal" in lower):
            return path
    for path, lower in static_ttfs():
        if "regular" in lower or "normal" in lower:
            return path
    for path, _lower in static_ttfs():
        return path
    return None


def resolve_myanmar_font_family():
    """Pick the best Myanmar-capable font family, registering a bundled font if needed."""
    installed = set(QFontDatabase.families())
    for family in MYANMAR_FONT_PRIORITY:
        if family in installed:
            return family
    font_file = _find_local_noto_font()
    if font_file:
        font_id = QFontDatabase.addApplicationFont(font_file)
        if font_id != -1:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                return families[0]
    return QFont().defaultFamily()


def normalize_myanmar_text(text):
    if text is None:
        return ""
    text = text.strip()
    text = text.replace("\u200b", "")
    text = text.replace("\u200c", "")
    text = text.replace("\u200d", "")
    return unicodedata.normalize("NFC", text)


_HANZI_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3007]")

_s2t_converter = None
_s2t_failed = False

_S2T_RUN_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3007]+")


def _simplified_to_traditional(text):
    """Convert Simplified characters to Traditional; no-op with opencc missing.

    Conversion is applied per hanzi run, and only when the run contains at
    least one genuinely Simplified character. Runs that are already fully
    Traditional are passed through untouched, which protects them from
    OpenCC's phrase dictionary (it would otherwise rewrite e.g. 合家庭
    to 閤家庭) and keeps the conversion idempotent."""
    global _s2t_converter, _s2t_failed
    if _s2t_failed or not text or not _HANZI_RE.search(text):
        return text
    if _s2t_converter is None:
        try:
            from opencc import OpenCC
        except ImportError:
            _s2t_failed = True
            print("opencc is not installed — Chinese stays as typed "
                  "(pip install opencc-python-reimplemented)")
            return text
        _s2t_converter = OpenCC("s2tw")
    rebuilt = ""
    position = 0
    for match in _S2T_RUN_RE.finditer(text):
        rebuilt += text[position:match.start()]
        run = match.group(0)
        if any(_s2t_converter.convert(ch) != ch for ch in run):
            rebuilt += _s2t_converter.convert(run)
        else:
            rebuilt += run  # already Traditional — leave exactly as-is
        position = match.end()
    rebuilt += text[position:]
    return rebuilt


_pinyin_failed = False


def _generate_pinyin(hanzi):
    """Build tone-marked pinyin for a hanzi phrase; "" with pypinyin missing."""
    global _pinyin_failed
    if _pinyin_failed:
        return ""
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError:
        _pinyin_failed = True
        print("pypinyin is not installed — pinyin left empty "
              "(pip install pypinyin)")
        return ""
    # Keep only letters, tone marks, "/", spaces and apostrophes in generated
    # pinyin — no punctuation that could break re-detection on the next run.
    raw = "".join(lazy_pinyin(hanzi, style=Style.TONE, errors=lambda chunk: chunk))
    raw = raw.replace("／", "/")
    return "".join(ch for ch in raw if ch in " '/" or unicodedata.category(ch) in ("Ll", "Lu", "Mn"))


def _looks_like_pinyin(value):
    """Heuristic: pinyin is latin letters with tone marks/separators, no hanzi."""
    value = value.strip()
    if not value or not re.search(r"[A-Za-z]", value):
        return False
    for ch in value:
        if ch in " '/" or ch.isdigit() or unicodedata.category(ch) in ("Ll", "Lu", "Mn"):
            continue
        return False
    return True


def _normalize_single_chinese(text):
    """One Chinese entry -> Traditional + optional (pinyin), keeping existing pinyin."""
    if not text or not _HANZI_RE.search(text):
        return text
    pinyin = None
    core = text
    match = re.match(r"^(.*\S)\s*[（(]\s*([^（）()]*)[）)]\s*$", text)
    if match:
        candidate = match.group(2).strip()
        if candidate and _looks_like_pinyin(candidate):
            pinyin = candidate
            core = match.group(1).strip()
    traditional = _simplified_to_traditional(core)
    if not pinyin:
        pinyin = _generate_pinyin(traditional)
    return "%s (%s)" % (traditional, pinyin) if pinyin else traditional


def normalize_chinese_entry(text):
    """Normalize a whole Chinese field: comma-separated entries are
    handled individually, non-Chinese text is returned unchanged."""
    text = (text or "").strip()
    if not text or not _HANZI_RE.search(text):
        return text
    parts = re.split(r"([,，])", text)  # keep the separator tokens
    out = []
    for index, part in enumerate(parts):
        if index % 2 or not part.strip():
            out.append(part)
            continue
        strip = part.lstrip()
        out.append(part[:len(part) - len(strip)] + _normalize_single_chinese(strip))
    return "".join(out)


def split_chinese_entries(text):
    """Parse a words.chinese value into its comma-separated entries.

    Returns a list of dicts with:
      entry_index  position of the entry within the original field
      core         hanzi part with any "(pinyin)" suffix removed
      pinyin       the stored pinyin ("" when absent)
      display      the entry exactly as stored (for the breakdown header)
    Entries without any hanzi are skipped."""
    entries = []
    for index, part in enumerate(re.split(r"[,，]", text or "")):
        part = part.strip()
        if not part or not _HANZI_RE.search(part):
            continue
        core = part
        pinyin = ""
        match = re.match(r"^(.*\S)\s*[（(]\s*([^（）()]*)[）)]\s*$", part)
        if match and _looks_like_pinyin(match.group(2).strip()):
            core = match.group(1).strip()
            pinyin = match.group(2).strip()
        entries.append({
            "entry_index": index,
            "core": core,
            "pinyin": pinyin,
            "display": part,
        })
    return entries


def _contextual_pinyin(chars):
    """Tone-marked pinyin for each hanzi in a run, read in word context so
    polyphones (行 xíng "to go" vs háng "row") resolve like the real word.
    Falls back to the per-character generator and to "" — never raises."""
    if not chars:
        return []
    try:
        from pypinyin import Style, pinyin as _pinyin
    except ImportError:
        return [_generate_pinyin(ch) for ch in chars]
    readings = _pinyin("".join(chars), style=Style.TONE)
    return [(item[0] if item else "") for item in readings]


_PINYIN_INITIALS = set("bpmfdtnlgkhjqxzcsyw")
_PINYIN_CODA = set("ngr")


def _split_pinyin_syllables(pinyin):
    """Split a run-on tone-marked pinyin string ("chéngjì") into syllables.

    Best effort, following standard pinyin spelling rules: syllables start at
    an initial consonant, n/ng/r close a syllable, and apostrophes separate
    syllables that start with a vowel. Neutral-tone syllables (no tone mark)
    are kept as-is."""
    text = (pinyin or "").strip()
    if not text:
        return []
    chars = list(text)
    syllables = []
    current = ""
    for index, ch in enumerate(chars):
        if ch in ("'", " ", "/"):
            if current:
                syllables.append(current)
                current = ""
            continue
        if ch not in _PINYIN_INITIALS:  # vowels and tone marks
            current += ch
            continue
        if not current:
            current = ch
            continue
        previous = chars[index - 1]
        if ch == "h" and previous in "csz":  # inside the sh/zh/ch clusters
            current += ch
            continue
        if ch == "n":
            nxt = chars[index + 1] if index + 1 < len(chars) else ""
            if nxt and nxt not in _PINYIN_INITIALS:  # a vowel follows -> initial
                syllables.append(current)
                current = ch
                continue
        if ch in _PINYIN_CODA:  # n/ng/r closing the syllable
            current += ch
            continue
        syllables.append(current)
        current = ch
    if current:
        syllables.append(current)
    return [syl[0].lower() + syl[1:] if syl else syl for syl in syllables]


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
    """Compute the word_chars rows for one comma-separated entry.

    Returns (position, hanzi, pinyin, english, myanmar, note) tuples.
    `whole` renders the entry as a single unit; otherwise one row is produced
    per hanzi code point (spaces/punctuation are dropped)."""
    core = entry["core"]
    hanzi_chars = _HANZI_RE.findall(core)
    if whole or len(hanzi_chars) <= 1:
        pinyin = entry["pinyin"] or "".join(_contextual_pinyin(hanzi_chars))
        info = glosses.get("".join(hanzi_chars)) or glosses.get(core) or {}
        return [(0, core, pinyin, info.get("english", ""), info.get("myanmar", ""),
                 info.get("note", ""))]
    readings = _contextual_pinyin(hanzi_chars)
    # The stored word pinyin comes from the dictionary and is read in this
    # word's context — prefer it per character when the syllable counts line
    # up (this keeps e.g. 績 = jì in 成績 instead of the bare-character jī).
    stored = _split_pinyin_syllables(entry["pinyin"]) if entry["pinyin"] else []
    if len(stored) == len(hanzi_chars):
        readings = stored
    rows = []
    for position, char in enumerate(hanzi_chars):
        info = glosses.get(char, {})
        rows.append((position, char, readings[position] if position < len(readings) else "",
                     info.get("english", ""), info.get("myanmar", ""), info.get("note", "")))
    return rows


def rebuild_word_chars(conn, word_ids=None):
    """(Re)compute word_chars rows from words.chinese + the hanzi dictionary.

    Split rules ("a wrong split is worse than no split"):
      - single-character entries always render as one row;
      - 'whole' mode renders each entry as one unit;
      - otherwise an entry is split per character only when every character
        is present in the shared hanzi dictionary (transliterations and bound
        morphemes whose characters are unknown stay whole).

    Idempotent: a word's rows are replaced only when they actually changed.
    word_ids=None rebuilds every word; an empty list rebuilds nothing.
    Returns the number of words whose rows were rewritten."""
    glosses = _hanzi_glosses(conn)
    if word_ids is None:
        words = conn.execute(
            "SELECT id, chinese, breakdown_mode FROM words "
            "WHERE chinese IS NOT NULL AND chinese != ''").fetchall()
    else:
        words = []
        # Chunk to stay under SQLITE_MAX_VARIABLE_NUMBER (999 on older builds).
        for start in range(0, len(word_ids), 500):
            chunk = word_ids[start:start + 500]
            words.extend(conn.execute(
                "SELECT id, chinese, breakdown_mode FROM words WHERE id IN (%s)"
                % ",".join("?" * len(chunk)), chunk).fetchall())
    changed = 0
    for word_id, chinese, mode in words:
        computed = []
        for entry in split_chinese_entries(chinese):
            chars = _HANZI_RE.findall(entry["core"])
            whole = (mode == "whole") or (
                len(chars) > 1 and any(ch not in glosses for ch in chars))
            for row in _entry_rows(entry, glosses, whole):
                computed.append((entry["entry_index"],) + row)
        existing = [
            tuple(v if v is not None else "" for v in row)
            for row in conn.execute(
                "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
                "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
                (word_id,))
        ]
        if existing != computed:
            conn.execute("DELETE FROM word_chars WHERE word_id=?", (word_id,))
            conn.executemany(
                "INSERT INTO word_chars (word_id, entry_index, position, hanzi, "
                "pinyin, english, myanmar, note) VALUES (?,?,?,?,?,?,?,?)",
                [(word_id,) + row for row in computed])
            changed += 1
    return changed


def load_word_breakdown(word_id):
    """Everything the breakdown dialog needs for one word.

    Returns (chinese, myanmar, mode, entries, rows) or None when the word has
    no Chinese text. Words saved before a breakdown rebuild get their rows
    computed on the fly."""
    conn = sqlite3.connect(DB_FILE)
    try:
        row = conn.execute(
            "SELECT chinese, myanmar, breakdown_mode FROM words WHERE id=?", (word_id,)
        ).fetchone()
        if not row or not (row[0] or "").strip():
            return None
        chinese, myanmar, mode = row[0], row[1] or "", row[2] or "auto"
        rows = conn.execute(
            "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
            "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
            (word_id,)).fetchall()
        if not rows:
            rebuild_word_chars(conn, [word_id])
            conn.commit()
            rows = conn.execute(
                "SELECT entry_index, position, hanzi, pinyin, english, myanmar, note "
                "FROM word_chars WHERE word_id=? ORDER BY entry_index, position",
                (word_id,)).fetchall()
        return chinese, myanmar, mode, split_chinese_entries(chinese), rows
    finally:
        conn.close()


def _http_get(url, timeout=10, attempts=3):
    """GET ``url`` with a small retry/backoff.

    One slow or flaky response no longer discards a whole lookup: network
    errors, timeouts and HTTP 5xx are retried with 0.5s/1s delays; 4xx is a
    real answer from the site and is raised immediately."""
    scheme = urllib.parse.urlparse(url).scheme
    if scheme not in ("http", "https"):
        raise ValueError("Only http/https URLs are allowed")
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    attempts = max(1, attempts)
    last_error = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                raise
            last_error = exc
        except urllib.error.URLError as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(min(0.5 * (2 ** attempt), 2.0))
    raise last_error


# Unambiguous Zawgyi indicators that never appear in valid Unicode Burmese:
#  - syllable-initial E vowel (U+1031) or medials (U+103B–U+103E), which
#    Zawgyi stores visually BEFORE the consonant instead of logically AFTER;
#  - E vowel (U+1031) followed by a medial (Unicode always puts medials first);
#  - Zawgyi-only codepoints (U+1060–U+1097: ra/kinzi/aukmyit/stacked forms);
#  - virama (U+1039) not followed by a consonant (Zawgyi uses U+1039 for asat).
_ZAWGYI_RE = re.compile(
    r"(?:^|[\s(\['\"/,၊။\-])[\u1031\u103b-\u103e]"
    r"|\u1031[\u103b-\u103e]"
    r"|[\u1060-\u1097]"
    r"|\u1039(?:$|[^\u1000-\u1021])"
)


def looks_like_zawgyi(text):
    """True when Myanmar ``text`` is probably Zawgyi-encoded.

    Detection only — converting stays a manual step (done by the user's
    keyboard/converter) because a half-converted gloss is worse than a
    blocked one."""
    return bool(_ZAWGYI_RE.search(text or ""))


def like_pattern(value):
    """LIKE pattern wrapping ``value``; % and _ are escaped as literals.

    A literal % in a word must not match everything, and a bare % must not
    match nothing."""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_clauses(term):
    """(sql, params) matching ``term`` across the word fields AND the
    per-character Myanmar glosses — searching "အောင်မြင်မှု" finds 成績
    via 績 (feature-do.md §12 Q4).

    Word level: english / myanmar / category / chinese. Character level:
    word_chars.myanmar (the snapshot shown in the dialog) and hanzi.myanmar
    (the shared dictionary). The library stores Traditional Chinese, so the
    Simplified spelling is always searched too."""
    chinese_variants = [term]
    converted = _simplified_to_traditional(term)
    if converted != term:
        chinese_variants.append(converted)
    chinese_alts = " OR ".join(["chinese LIKE ? ESCAPE '\\'"] * len(chinese_variants))
    clause = (
        "(english LIKE ? ESCAPE '\\' OR myanmar LIKE ? ESCAPE '\\' "
        "OR category LIKE ? ESCAPE '\\' OR %s "
        "OR words.id IN (SELECT word_id FROM word_chars "
        "WHERE myanmar LIKE ? ESCAPE '\\') "
        "OR words.id IN (SELECT c2.word_id FROM word_chars c2 "
        "JOIN hanzi h ON h.hanzi = c2.hanzi "
        "WHERE h.myanmar LIKE ? ESCAPE '\\'))"
    ) % chinese_alts
    params = [like_pattern(term)] * 3
    params.extend(like_pattern(variant) for variant in chinese_variants)
    params.extend([like_pattern(term)] * 2)
    return clause, params


def _strip_tags(fragment):
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _myordbok_og_meanings(page):
    """Definitions from the current MyOrdbok layout, where the page is
    rendered client-side and the meanings live in the og:description meta:
    '"gold" in Myanmar (noun, adjective): ရွှေ, ငွေ အမြောက်အမြား, …'."""
    og = re.search(r'<meta property="og:description" content="([^"]*)"', page or "")
    if not og:
        return []
    content = html.unescape(og.group(1))
    start = None
    for index, ch in enumerate(content):
        if "\u1000" <= ch <= "\u109f":  # first Myanmar glyph = start of meanings
            start = index
            break
    if start is None:
        return []
    return [p.strip() for p in re.split(r"[,၊]", content[start:]) if p.strip()]


_MYANMAR_CONNECTIVES = ("သို့မဟုတ်", "ထို့အပြင်", "ပြီးနောက်")


def _sqlite_ro_uri(path):
    """Read-only file: URI for SQLite, robust to %, ?, # in the path."""
    return pathlib.Path(path).resolve().as_uri() + "?mode=ro"


def myanmar_definition_fragments(definition, limit=2):
    """First distinct Myanmar meaning fragments of a dictionary definition.

    Ornagai separates synonyms with '၊' / ',' and ends a sense with '။';
    leading connectives ("or", "also") are dropped so a fragment starts
    with the meaning itself."""
    fragments = []
    for chunk in re.split(r"[၊,;、]|။", definition or ""):
        chunk = chunk.strip(" .…")
        for connective in _MYANMAR_CONNECTIVES:
            if chunk.startswith(connective + " "):
                chunk = chunk[len(connective):].strip()
        # a split inside a parenthetical leaves an unbalanced fragment
        # ("(အထူးသဖြင့် မုန့်") — keep only the part before the bracket
        if chunk.count("(") != chunk.count(")"):
            chunk = chunk.split("(")[0].strip(" .…")
        if chunk.count("[") != chunk.count("]"):
            chunk = chunk.split("[")[0].strip(" .…")
        if not chunk or not any("\u1000" <= ch <= "\u109f" for ch in chunk):
            continue
        if chunk not in fragments:
            fragments.append(chunk)
        if len(fragments) >= limit:
            break
    return fragments


# irregular short forms that generic -s/-es folding would mangle
_SHORT_FOLDS = {"does": "do", "goes": "go", "has": "have", "its": "it"}
# -ed words that are not past tenses: dropping the "d" would hit an
# unrelated word (seed→see, shed→she)
_NO_ED_FOLD = frozenset("""
    breed creed deed feed heed need reed seed speed steed weed
    shed sled
""".split())


def _word_variants(term):
    """Cheap inflection folding: notes→note, boxes→box, running→run.

    Order matters: the first variant that exists wins, so the likely form
    comes before the bare stem ("used" → "use" before "us"). Short words
    (is, us, as) are left alone — dropping the "s" would hit a letter."""
    variants = [term]
    if term in _SHORT_FOLDS:
        variants.append(_SHORT_FOLDS[term])
    if term.endswith("ies") and len(term) > 4:
        variants.append(term[:-3] + "y")     # studies→study
    if term.endswith("ied") and len(term) > 4:
        variants.append(term[:-3] + "y")     # tried→try
    if term.endswith("s") and not term.endswith("ss") and len(term) > 3:
        variants.append(term[:-1])          # notes→note
    if term.endswith("es") and len(term) > 3:
        variants.append(term[:-2])          # boxes→box
    if term.endswith("ing") and len(term) > 5:
        stem = term[:-3]
        variants.append(stem + "e")         # making→make
        variants.append(stem)
        if len(stem) > 2 and stem[-1] == stem[-2]:
            variants.append(stem[:-1])      # running→run
    if term.endswith("ed") and len(term) > 3 and term not in _NO_ED_FOLD:
        variants.append(term[:-1])          # used→use, hated→hate, tied→tie
        if len(term) > 4:
            stem = term[:-2]
            variants.append(stem)
            if len(stem) > 2 and stem[-1] == stem[-2]:
                variants.append(stem[:-1])  # stopped→stop
    seen = []
    for variant in variants:
        if variant and variant not in seen:
            seen.append(variant)
    return seen


def lookup_myanmar_local(term):
    """Offline English→Myanmar lookup in the optional Ornagai export.

    Returns up to two Myanmar meaning fragments joined with ' ၊ ', or None
    when the dictionary is absent or has no entry (callers then fall back
    to the online services)."""
    term = (term or "").strip().lower()
    if not term:
        return None
    path = ORNAGAI_DB
    if not os.path.isfile(path):
        return None
    uri = _sqlite_ro_uri(path)
    rows = []
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        for candidate in _word_variants(term):
            rows = conn.execute(
                "SELECT s.pos, s.definition_my FROM entries e "
                "JOIN senses s ON s.entry_id = e.id "
                "WHERE e.headword_lc = ? ORDER BY s.sense_no LIMIT 3",
                (candidate,)).fetchall()
            if rows:
                break
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    fragments = []
    for _pos, definition in rows:
        for piece in myanmar_definition_fragments(definition):
            if piece not in fragments:
                fragments.append(piece)
        if len(fragments) >= 2:
            break
    return " ၊ ".join(fragments[:2]) or None


def search_ornagai(term, limit=8):
    """Dictionary matches for a search term: [(headword, definition), ...].

    Exact headwords win, then index-friendly prefix matches, then a substring
    scan. Used by the GUI when the library search finds nothing."""
    term = (term or "").strip().lower()
    if not term or not os.path.isfile(ORNAGAI_DB):
        return []
    try:
        conn = sqlite3.connect(_sqlite_ro_uri(ORNAGAI_DB), uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        entries = []
        for candidate in _word_variants(term):
            entries = conn.execute(
                "SELECT id, headword FROM entries WHERE headword_lc = ? "
                "ORDER BY headword, id LIMIT ?",
                (candidate, limit)).fetchall()
            if entries:
                break
        if not entries:
            # Range predicate keeps using idx_entries_hw (LIKE ... ESCAPE does not).
            entries = conn.execute(
                "SELECT id, headword FROM entries "
                "WHERE headword_lc >= ? AND headword_lc < ? "
                "ORDER BY headword_lc, headword, id LIMIT ?",
                (term, term + "\U0010FFFF", limit)).fetchall()
        if not entries and len(term) >= 3:
            entries = conn.execute(
                "SELECT id, headword FROM entries WHERE instr(headword_lc, ?) > 0 "
                "ORDER BY LENGTH(headword), headword, id LIMIT ?",
                (term, limit)).fetchall()
        by_headword = {}
        for entry_id, headword in entries:
            display, fragments = by_headword.setdefault(
                headword.lower(), (headword, []))
            for (definition,) in conn.execute(
                    "SELECT definition_my FROM senses WHERE entry_id=? "
                    "ORDER BY sense_no LIMIT 3", (entry_id,)):
                for piece in myanmar_definition_fragments(definition):
                    if piece not in fragments and len(fragments) < 3:
                        fragments.append(piece)
        return [
            (display, normalize_myanmar_text(" ၊ ".join(fragments)))
            for display, fragments in by_headword.values() if fragments
        ]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def lookup_myanmar_detailed(term):
    """(definition, source) — source is 'offline', 'online', or None.

    The UI uses the source to say where the answer came from, so the
    local-dictionary path is tried first and reported honestly."""
    local = lookup_myanmar_local(term)
    if local:
        return local, "offline"
    online = _lookup_myanmar_online(term)
    return (online, "online") if online else (None, None)


def lookup_myanmar(term):
    return lookup_myanmar_detailed(term)[0]


def _lookup_myanmar_online(term):
    try:
        page = _http_get(MYORDBOK_URL + urllib.parse.quote_plus(term))
    except Exception:
        page = ""
    # Current layout (client-rendered): meanings are in the og:description meta.
    for candidate in _myordbok_og_meanings(page):
        return candidate
    meanings = re.findall(r'<div class="mean">\s*<p>(.*?)</p>', page, re.S)
    candidates = [_strip_tags(m) for m in meanings if _strip_tags(m)]
    for candidate in candidates:
        if any("\u1000" <= ch <= "\u109f" for ch in candidate):
            if candidate.startswith("~"):
                parts = [p for p in candidate[1:].split()
                         if any("\u1000" <= ch <= "\u109f" for ch in p)]
                if parts:
                    return " ".join(parts)
            return candidate
    if candidates:
        return candidates[0]
    try:
        _pace_remote_request()
        page = _http_get(ORNAGAI_URL + urllib.parse.quote_plus(term) + "&return=json")
        data = json.loads(page)
        if isinstance(data, list) and data and isinstance(data[0], dict):
            for key in ("definition", "myanmar", "meaning"):
                value = str(data[0].get(key) or "").strip()
                if value:
                    return value
    except Exception:
        pass
    return None


def _chinese_match_score(definition, lowered):
    segments = [s.strip().lower() for s in definition.split("/") if s.strip()]
    segments = [s for s in segments if not s.startswith("cl:")]
    best = 0
    for seg in segments:
        if seg == lowered:
            best = max(best, 5)
        elif seg == "to " + lowered:
            best = max(best, 4)
        elif re.match(r"%s\b" % re.escape(lowered), seg):
            best = max(best, 3)
    if best:
        return best
    if re.search(r"\b%s\b" % re.escape(lowered), definition.lower()):
        return 2
    if lowered in definition.lower():
        return 1
    return 0


def lookup_chinese(term):
    try:
        page = _http_get(MDBG_URL + urllib.parse.quote_plus(term))
    except Exception:
        return None
    rows = re.findall(r'<tr class="row">.*?</tr>', page, re.S)
    if not rows:
        return None
    lowered = term.strip().lower()
    candidates = []
    fallback = None
    for row in rows:
        head = re.search(r'<td class="head">(.*?)</td>', row, re.S)
        defs = re.search(r'<td class="details">\s*<div class="defs">(.*?)</div>', row, re.S)
        if not head:
            continue
        hanzi_m = re.search(r'<div class="hanzi"[^>]*>(.*?)</div>', head.group(1), re.S)
        pinyin_m = re.search(r'<div class="pinyin"[^>]*>(.*?)</div>', head.group(1), re.S)
        if not hanzi_m:
            continue
        hanzi = _strip_tags(hanzi_m.group(1)).replace(" ", "")
        pinyin = _strip_tags(pinyin_m.group(1)).replace(" ", "") if pinyin_m else ""
        definition = _strip_tags(defs.group(1)) if defs else ""
        tail = re.search(r'<td class="tail">(.*?)</td>', row, re.S)
        hsk_m = re.search(r'<div class="hsk">\s*HSK\s*([0-9]+)', tail.group(1)) if tail else None
        hsk = int(hsk_m.group(1)) if hsk_m else 99
        candidate = f"{hanzi} ({pinyin})" if pinyin else hanzi
        if fallback is None:
            fallback = candidate
        score = _chinese_match_score(definition, lowered) if lowered else 0
        if score:
            candidates.append((score, hsk, len(definition.split("/")), candidate))
    if candidates:
        candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
        return candidates[0][3]
    return fallback


_sound_local = threading.local()
_sound_pace_lock = threading.Lock()
_sound_next_request = 0.0
_DOWNLOAD_BUSY = object()  # another thread already owns this term


def _sound_key(term):
    """Normalized in-flight key so 'Apple' and 'apple ' share one download."""
    return (term or "").strip().casefold()


def _sound_session():
    """One opener per download thread: each worker keeps its own cookie jar
    warm instead of sharing a CookieJar across threads."""
    opener = getattr(_sound_local, "opener", None)
    if opener is None:
        cookies = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        opener = urllib.request.build_opener(cookies)
        _sound_local.opener = opener
    return opener


def _pace_remote_request():
    """Space request starts evenly across download threads."""
    global _sound_next_request
    with _sound_pace_lock:
        now = time.monotonic()
        slot = max(now, _sound_next_request)
        _sound_next_request = slot + DOWNLOAD_INTERVAL
    delay = slot - time.monotonic()
    if delay > 0:
        time.sleep(delay)


def _parallel_run(func, items, max_workers):
    """Yield (item, result) as daemon worker threads finish.

    Plain ThreadPoolExecutor workers are joined at interpreter exit, which
    would make the app wait out in-flight HTTP timeouts on quit; daemon
    threads are abandoned instead."""
    items = list(items)
    max_workers = min(max_workers, len(items))
    if not max_workers:
        return
    pending = queue.Queue()
    finished = queue.Queue()
    sentinel = object()
    for item in items:
        pending.put(item)
    for _ in range(max_workers):
        pending.put(sentinel)  # one sentinel per worker

    def work():
        while True:
            item = pending.get()
            if item is sentinel:
                return
            try:
                finished.put((item, func(item)))
            except BaseException:
                finished.put((item, None))

    for index in range(max_workers):
        threading.Thread(target=work, name="vocapp-download-%d" % index,
                         daemon=True).start()
    for _ in range(len(items)):
        yield finished.get()


def _sound_http(url, referer=None, timeout=20):
    scheme = urllib.parse.urlparse(url).scheme
    if scheme not in ("http", "https"):
        raise ValueError("Only http/https URLs are allowed")
    headers = dict(HTTP_HEADERS)
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with _sound_session().open(req, timeout=timeout) as resp:
        return resp.read()


def _is_mp3(data):
    """MP3 frames start with an ID3 tag or a synchronised frame header."""
    return bool(data) and (data[:3] == b"ID3" or (data[0] == 0xFF and data[1] & 0xE0 == 0xE0))


def fetch_sound(term):
    """Download the English pronunciation MP3 for a word from MyOrdbok.

    Returns the audio bytes, or None when the word has no sound (or the
    network fails — callers treat None as "try again later")."""
    term = (term or "").strip()
    if not term:
        return None
    url = SOUND_API_URL + "?" + urllib.parse.urlencode({"q": term, "tl": "en"})
    try:
        _pace_remote_request()
        data = _sound_http(url, referer=SOUND_REFERER)
    except Exception:
        return None
    return data if _is_mp3(data) else None


def get_sound(word_id):
    """Stored MP3 bytes for a word row (or None)."""
    conn = sqlite3.connect(DB_FILE, timeout=30)
    try:
        row = conn.execute("SELECT sound FROM words WHERE id=?", (word_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else None


def store_sound(word_id, data):
    conn = sqlite3.connect(DB_FILE, timeout=30)
    try:
        conn.execute("UPDATE words SET sound=? WHERE id=?", (data, word_id))
        conn.commit()
    finally:
        conn.close()


def init_db(backup=True):
    """Create/migrate the database.

    backup=False skips the rolling-backup refresh — the data generators
    call init_db() on scratch DBs and must not overwrite the real backup."""
    _harden_db_permissions()
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS words (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            english TEXT NOT NULL,
            chinese TEXT DEFAULT '',
            myanmar TEXT NOT NULL
        )
    """)
    cur.execute("PRAGMA table_info(words)")
    columns = {row[1] for row in cur.fetchall()}
    if "category" not in columns:
        cur.execute("ALTER TABLE words ADD COLUMN category TEXT DEFAULT 'TOEIC'")
        cur.execute("UPDATE words SET category='TOEIC' WHERE category IS NULL OR category=''")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_words_english ON words (english)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_words_category ON words (category)")
    # Speed up writes/reads and keep the database recoverable on crashes.
    cur.execute("PRAGMA journal_mode=WAL")
    # Erase deleted content from disk instead of leaving it in free pages.
    cur.execute("PRAGMA secure_delete=ON")
    _migrate_myanmar_text(conn)
    _migrate_chinese_text(conn)
    _migrate_sound_column(conn)
    _migrate_chinese_chars(conn)
    _migrate_word_chars_maintenance(conn)
    _migrate_hanzi_sources(conn)
    conn.commit()
    conn.close()
    if backup:
        backup_database_if_changed()


def _harden_db_permissions():
    """Restrict the database file to the current user only."""
    try:
        os.chmod(DB_FILE, 0o600)
    except OSError:
        pass  # e.g. permissions not supported on this filesystem


BACKUP_FILE = DB_FILE.replace(".db", "") + "_backup.db"
BACKUP_HASH_FILE = BACKUP_FILE + ".sha256"


def _db_data_fingerprint(conn):
    """SHA-256 over the whole words table (ordered by id) plus schema version.

    Only the content matters, so touching the file without changing data
    (indexes, WAL, metadata) does not count as a change."""
    hasher = hashlib.sha256()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    hasher.update(("user_version=%d" % version).encode("utf-8"))
    for row in conn.execute(
        "SELECT id, english, chinese, myanmar, category FROM words ORDER BY id"
    ):
        hasher.update(repr(row).encode("utf-8"))
    # Count rows that have pronunciation audio so a completed sound
    # backfill counts as a change and gets into the backup too.
    sound_count = conn.execute(
        "SELECT COUNT(*) FROM words WHERE sound IS NOT NULL"
    ).fetchone()[0]
    hasher.update(("sound=%d" % sound_count).encode("utf-8"))
    # The character-breakdown tables and per-word split mode are data too:
    # curating a gloss or toggling "show as one word" must trigger a backup.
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

    Compares a fingerprint of the words table with the one recorded at the
    last backup. If nothing changed, the backup is left untouched."""
    try:
        conn = sqlite3.connect(DB_FILE)
        try:
            fingerprint = _db_data_fingerprint(conn)
            if os.path.exists(BACKUP_HASH_FILE):
                with open(BACKUP_HASH_FILE, "r", encoding="utf-8") as handle:
                    stored = handle.read().strip()
                if stored == fingerprint:
                    print("Database unchanged — backup is up to date")
                    return False
            # SQLite's backup API copies a consistent snapshot (WAL-safe).
            destination = sqlite3.connect(BACKUP_FILE)
            try:
                conn.backup(destination)
            finally:
                destination.close()  # commit alone leaves -wal/-shm behind
            with open(BACKUP_HASH_FILE, "w", encoding="utf-8") as handle:
                handle.write(fingerprint)
            print("Database changed — backup updated")
            return True
        finally:
            conn.close()
    except Exception as exc:
        print("Backup skipped (%s)" % exc)
        return False


def _migrate_myanmar_text(conn):
    """Normalize stored Myanmar text to clean NFC Unicode so it renders
    correctly with Noto Sans Myanmar. Runs once (guarded by user_version)."""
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
    """Convert stored Chinese entries to Traditional characters with pinyin.
    Simplified characters become Traditional, entries missing pinyin get it
    added, and text that is already correct is left untouched. One-time,
    guarded by user_version."""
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
    """Add the pronunciation-audio column (MP3 bytes) for word sounds.
    One-time, guarded by user_version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 3:
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "sound" not in columns:
        conn.execute("ALTER TABLE words ADD COLUMN sound BLOB")
        print("Added sound column for word pronunciations")
    conn.execute("PRAGMA user_version=3")


def _migrate_chinese_chars(conn):
    """Create the per-character breakdown tables (feature-do.md).

    The breakdown data itself is precomputed on desktop by
    build_chinese_breakdown.py and shipped inside vocabulary.db; this
    migration only provides the schema so the app never crashes when the
    tables are missing. One-time, guarded by user_version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 4:
        return
    conn.execute("""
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
    """)
    conn.execute("""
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
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_word_chars_word ON word_chars(word_id)")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "breakdown_mode" not in columns:
        conn.execute("ALTER TABLE words ADD COLUMN breakdown_mode TEXT DEFAULT 'auto'")
    conn.execute("PRAGMA user_version=4")
    print("Added hanzi/word_chars tables and breakdown_mode column")


def _migrate_word_chars_maintenance(conn):
    """Version 5: one-time maintenance for the breakdown tables.

    Adds idx_word_chars_hanzi (used by _save_gloss's snapshot patch) and
    removes word_chars rows orphaned before delete_word learned to clean
    up (PRAGMA foreign_keys is off, so ON DELETE CASCADE never fired)."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    # Repair: a restored/partial DB may claim any version without the
    # tables (or words.breakdown_mode) actually present. Reset the version
    # so _migrate_chinese_chars reruns and recreates them — skipping
    # silently would leave the app broken forever ("no such table" in the
    # backup fingerprint and the breakdown dialog).
    missing = [name for name in ("hanzi", "word_chars") if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone()]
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
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_word_chars_hanzi ON word_chars(hanzi)")
    conn.execute(
        "DELETE FROM word_chars WHERE NOT EXISTS "
        "(SELECT 1 FROM words WHERE words.id=word_chars.word_id)")
    conn.execute("PRAGMA user_version=5")
    print("Added idx_word_chars_hanzi, cleaned orphan word_chars rows")


def _migrate_hanzi_sources(conn):
    """Version 6: normalize legacy hanzi source values.

    Rows left by the old _save_gloss/load_curated as source='curated'
    with an EMPTY gloss are ambiguous: the old dialog wrote one on a
    plain Enter, so they are not necessarily a deliberate "no gloss"
    decision. Re-classify them ALL as 'note' — never auto-suggest-
    skipped and still fillable by library seeding — so the heuristic is
    reversible: add a real gloss row or a "-" tombstone to finalize."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 6:
        return
    changed = conn.execute(
        "UPDATE hanzi SET source='note' "
        "WHERE source='curated' AND COALESCE(myanmar,'')=''").rowcount
    conn.execute("PRAGMA user_version=6")
    print("Re-classified %d curated-but-empty hanzi row(s) as 'note'" % changed)


STYLESHEET_TEMPLATE = """
QMainWindow, QDialog, #quizBody { background: %(bg)s; }
QLabel { color: %(text)s; }
QCheckBox { color: %(text)s; spacing: 6px; }

#header { background: %(header)s; }
/* Header labels default to the on-header colour so a new label can't end up
   dark-on-dark. The two ID rules below are less specific than this one, so
   they repeat the #header id to keep their own colours. */
#header QLabel { background: transparent; color: %(header_text)s; }

#header #titleLabel {
    color: %(header_text)s;
    font-size: 22pt;
    font-weight: bold;
}

#header #subtitleLabel { color: %(header_muted)s; font-size: 10pt; }

#chipLabel {
    background: %(accent)s;
    color: %(on_accent)s;
    font-weight: bold;
    font-size: 10pt;
    border-radius: 10px;
    padding: 4px 14px;
}
/* The header's blanket transparent-label rule would otherwise win on
   specificity and drop the pill background. */
#header #chipLabel { background: %(accent)s; color: %(on_accent)s; }

#card {
    background: %(card)s;
    border: 1px solid %(border)s;
    border-radius: 6px;
}

#cardTitle { color: %(heading_text)s; font-weight: bold; font-size: 10pt; }
#sectionLabel { color: %(muted)s; font-weight: bold; font-size: 9pt; }
#hintLabel { color: %(muted)s; font-size: 9pt; }
#mutedLabel { color: %(muted)s; font-size: 10pt; }

QLineEdit {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
    border-radius: 4px;
    padding: 7px 9px;
    font-size: 11pt;
}
QLineEdit:focus { border: 1px solid %(accent)s; }

QComboBox {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
    border-radius: 4px;
    padding: 5px 9px;
    font-size: 11pt;
}
QComboBox:focus { border: 1px solid %(accent)s; }
QComboBox QAbstractItemView {
    background: %(card)s;
    color: %(text)s;
    selection-background-color: %(selected)s;
    selection-color: %(selected_text)s;
}

#accentButton {
    background: %(accent)s;
    color: %(on_accent)s;
    border: none;
    border-radius: 4px;
    padding: 9px 16px;
    font-weight: bold;
    font-size: 10pt;
}
#accentButton:hover { background: %(accent_hover)s; }
#accentButton:pressed { background: %(accent_hover)s; }
#accentButton:disabled { background: %(soft)s; color: %(muted)s; }

#softButton {
    background: %(soft)s;
    color: %(heading_text)s;
    border: none;
    border-radius: 4px;
    padding: 9px 12px;
    font-size: 10pt;
}
#softButton:hover { background: %(soft_hover)s; }
#softButton:pressed { background: %(soft_hover)s; }

#dangerButton {
    background: %(danger)s;
    color: %(danger_text)s;
    border: none;
    border-radius: 4px;
    padding: 9px 12px;
    font-size: 10pt;
}
#dangerButton:hover { background: %(danger_hover)s; }
#dangerButton:pressed { background: %(danger_hover)s; }
#dangerButton:disabled { color: %(danger_disabled)s; }

QTreeWidget {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
    border-radius: 4px;
    alternate-background-color: %(stripe)s;
    font-size: 11pt;
}
QTreeWidget::item { height: 32px; }
QTreeWidget::item:selected {
    background: %(selected)s;
    color: %(selected_text)s;
}
QHeaderView::section {
    background: %(soft)s;
    color: %(heading_text)s;
    border: none;
    border-right: 1px solid %(border)s;
    padding: 7px 6px;
    font-weight: bold;
    font-size: 10pt;
}
QHeaderView::section:hover { background: %(soft_hover)s; }

#statusFrame { background: %(border)s; border: none; }
#statusLabel { background: %(border)s; color: %(muted)s; font-size: 9pt; padding: 6px 24px; }

#breakdownHeader { color: %(heading_text)s; font-size: 16pt; font-weight: bold; }
#wordMeaning { color: %(accent_text)s; font-size: 11pt; font-weight: bold; }
#entryLabel { color: %(muted)s; font-weight: bold; font-size: 10pt; }
#charCard {
    background: %(card)s;
    border: 1px solid %(border)s;
    border-radius: 6px;
}
#charHanzi { color: %(heading_text)s; font-size: 20pt; font-weight: bold; background: transparent; }
#charPinyin { color: %(accent_text)s; font-size: 11pt; background: transparent; }
#charSimplified { color: %(muted)s; font-size: 9pt; background: transparent; }
#charEnglish { color: %(text)s; font-size: 10pt; background: transparent; }
#charMyanmar { color: %(text)s; font-size: 11pt; font-weight: bold; background: transparent; }
#charNote { color: %(muted)s; font-size: 9pt; background: transparent; }
#mutedValue { color: %(muted)s; font-size: 10pt; background: transparent; }
#autoChip {
    background: %(soft)s;
    color: %(muted)s;
    border-radius: 8px;
    padding: 2px 10px;
    font-size: 8pt;
}
#curatedChip {
    background: %(selected)s;
    color: %(accent_text)s;
    border-radius: 8px;
    padding: 2px 10px;
    font-size: 8pt;
}
#blankChip {
    background: transparent;
    color: %(muted)s;
    border: 1px dashed %(border)s;
    border-radius: 8px;
    padding: 2px 10px;
    font-size: 8pt;
}
QScrollArea { background: %(bg)s; border: none; }

QScrollBar:vertical {
    background: %(scroll)s;
    width: 12px;
    margin: 0;
    border: none;
}
QScrollBar::handle:vertical {
    background: %(scroll_handle)s;
    min-height: 28px;
    border-radius: 6px;
}
QScrollBar::handle:vertical:hover { background: %(scroll_handle_hover)s; }
QScrollBar:horizontal {
    background: %(scroll)s;
    height: 12px;
    margin: 0;
    border: none;
}
QScrollBar::handle:horizontal {
    background: %(scroll_handle)s;
    min-width: 28px;
    border-radius: 6px;
}
QScrollBar::handle:horizontal:hover { background: %(scroll_handle_hover)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QToolTip {
    background: %(tooltip_bg)s;
    color: %(tooltip_text)s;
    border: 1px solid %(border)s;
    padding: 4px 6px;
}

QMenu {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
}
QMenu::item:selected { background: %(selected)s; color: %(selected_text)s; }
"""


def build_stylesheet(colors):
    """Render the widget stylesheet for one palette (see THEMES)."""
    return STYLESHEET_TEMPLATE % colors


def build_palette(colors):
    """Native-widget palette so unstyled Qt parts (tooltips, dialogs, the
    combo-box arrow, message boxes) follow the active theme too."""
    role = QPalette.ColorRole
    palette = QPalette()
    palette.setColor(role.Window, QColor(colors["bg"]))
    palette.setColor(role.WindowText, QColor(colors["text"]))
    palette.setColor(role.Base, QColor(colors["card"]))
    palette.setColor(role.AlternateBase, QColor(colors["stripe"]))
    palette.setColor(role.Text, QColor(colors["text"]))
    palette.setColor(role.Button, QColor(colors["soft"]))
    palette.setColor(role.ButtonText, QColor(colors["heading_text"]))
    palette.setColor(role.BrightText, QColor(colors["header_text"]))
    palette.setColor(role.Highlight, QColor(colors["accent"]))
    palette.setColor(role.HighlightedText, QColor(colors["on_accent"]))
    palette.setColor(role.ToolTipBase, QColor(colors["tooltip_bg"]))
    palette.setColor(role.ToolTipText, QColor(colors["tooltip_text"]))
    palette.setColor(role.PlaceholderText, QColor(colors["muted"]))
    palette.setColor(role.Link, QColor(colors["accent_text"]))
    for disabled_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, disabled_role, QColor(colors["muted"]))
    return palette


def apply_theme(app, name):
    """Apply a named theme to the whole application and return its name."""
    name = name if name in THEMES else DEFAULT_THEME
    colors = THEMES[name]
    app.setPalette(build_palette(colors))
    app.setStyleSheet(build_stylesheet(colors))
    return name


def _settings_store():
    return QSettings(SETTINGS_FILE, QSettings.Format.IniFormat)


def load_theme_name():
    """Read the saved theme, falling back to the default when unset/garbled."""
    try:
        name = _settings_store().value("ui/theme", DEFAULT_THEME)
        # A comma in the raw INI value makes QSettings return a list, which
        # would raise TypeError on the membership test.
        return name if isinstance(name, str) and name in THEMES else DEFAULT_THEME
    except Exception:
        return DEFAULT_THEME


def save_theme_name(name):
    """Persist the theme choice; a read-only data dir only loses the setting."""
    if name not in THEMES:
        return
    try:
        store = _settings_store()
        store.setValue("ui/theme", name)
        store.sync()
        # QSettings records write failures in its status instead of raising.
        if store.status() != QSettings.Status.NoError:
            print("Could not save the theme preference: %s" % store.status(), file=sys.stderr)
    except OSError as exc:
        print("Could not save the theme preference: %s" % exc, file=sys.stderr)


EXPORT_HEADERS = ("ID", "English", "Chinese", "Category", "Myanmar")


def export_csv(path, rows):
    """Export rows as UTF-8 CSV; the BOM lets Excel open Myanmar/Chinese correctly."""
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(EXPORT_HEADERS)
        writer.writerows(rows)


def export_markdown(path, rows):
    """Export rows as a Markdown table."""
    def md_cell(value):
        return str(value or "").replace("|", "\\|").replace("\n", " ")
    lines = [
        "# VocApp Vocabulary Export",
        "",
        "| " + " | ".join(EXPORT_HEADERS) + " |",
        "| " + " | ".join(["---"] * len(EXPORT_HEADERS)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(md_cell(v) for v in row) + " |")
    lines.append("")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def export_excel(path, rows):
    """Export rows as a formatted Excel workbook (requires openpyxl)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Vocabulary"
    sheet.append(EXPORT_HEADERS)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(fill_type="solid", start_color="13293D", end_color="13293D")
    thin_side = Side(style="thin", color="D7E0E8")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    for column, header in enumerate(EXPORT_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = cell_border
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        sheet.append(tuple(str(value or "") for value in row))
    for number, header in enumerate(EXPORT_HEADERS, start=1):
        width = max(len(header) + 4, 12)
        if header == "Myanmar" or header == "English":
            width = 40
        elif header == "Chinese":
            width = 30
        column_letter = sheet.cell(row=1, column=number).column_letter
        sheet.column_dimensions[column_letter].width = width
        for cell in sheet[chr(ord("A") + number - 1)][1:]:
            cell.border = cell_border
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = "A2"
    workbook.save(path)


def export_pdf(path, rows):
    """Export rows as a paginated PDF table using Qt's own PDF engine."""
    import html as _html
    font_family = resolve_myanmar_font_family()
    head_cells = "".join("<th>%s</th>" % _html.escape(h) for h in EXPORT_HEADERS)
    body_cells = "".join(
        "<tr>%s</tr>" % "".join(
            "<td>%s</td>" % ("<br />".join(_html.escape(line) for line in str(v or "").splitlines()) or "&nbsp;")
            for v in row)
        for row in rows
    )
    style = (
        "body{font-family:'%s';}" % font_family.replace("'", "")
        + "table{width:100%;border-collapse:collapse;font-size:9pt;}"
        # Qt sizes a fixed column from the widest cell on every page; the
        # ID column is narrow, so pin it instead of letting row "1000" push it
        "th:first-child,td:first-child{width:6%;white-space:nowrap;}"
        "th{background:#13293d;color:#ffffff;padding:5px 6px;border:1px solid #13293d;}"
        "td{border:1px solid #b9c9d8;padding:4px 6px;vertical-align:top;}"
    )
    captions = "<style>%s</style><h2>VocApp Vocabulary</h2><p>%d words &mdash; exported %s</p>" % (
        style, len(rows), html.escape(datetime.date.today().isoformat()),
    )
    doc_html = captions + "<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (
        head_cells, body_cells,
    )
    writer = QPdfWriter(path)
    writer.setResolution(150)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(15, 15, 15, 15), QPageLayout.Unit.Millimeter)
    document = QTextDocument()
    # the document's own default font decides fallbacks for glyphs the CSS
    # family lacks, so it must be the Myanmar-capable one, not Qt's default
    document.setDefaultFont(QFont(font_family, 10))
    document.setDocumentMargin(0)
    document.setHtml(doc_html)
    document.setPageSize(QSizeF(writer.width(), writer.height()))
    document.print_(writer)


EXPORT_FORMATS = {
    ".csv": (export_csv, "CSV files (*.csv)"),
    ".xlsx": (export_excel, "Excel workbooks (*.xlsx)"),
    ".md": (export_markdown, "Markdown files (*.md)"),
    ".pdf": (export_pdf, "PDF files (*.pdf)"),
}
EXPORT_FILTER = ";;".join(filter_label for _fn, filter_label in EXPORT_FORMATS.values())


class _LookupSignals(QObject):
    finished = Signal(str, object, str, object)   # english, mm, mm source, cn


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
        conn = sqlite3.connect(DB_FILE)
        try:
            for hanzi, source, simp in conn.execute(
                    "SELECT hanzi, source, simplified FROM hanzi"):
                sources[hanzi] = source or ""
                if simp and simp != hanzi:
                    simplified[hanzi] = simp
        finally:
            conn.close()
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
        mode = "whole" if whole else "auto"
        conn = sqlite3.connect(DB_FILE)
        try:
            conn.execute("UPDATE words SET breakdown_mode=? WHERE id=?", (mode, self._word_id))
            rebuild_word_chars(conn, [self._word_id])
            conn.commit()
        finally:
            conn.close()
        self._mode = mode
        self._reload()

    def _rebuild(self):
        if not self._word_id:
            return
        conn = sqlite3.connect(DB_FILE)
        try:
            rebuild_word_chars(conn, [self._word_id])
            conn.commit()
        finally:
            conn.close()
        self._reload()

    def _save_gloss(self, char, myanmar):
        """Curate the Myanmar gloss of one character.

        A gloss becomes source='curated'; an empty or "-" save means
        "explicitly no gloss" and writes source='tombstone' (blocks
        auto-suggestion, shows a "no gloss" chip). A tombstone for a
        character missing from the dictionary persists nothing and shows
        an info message instead."""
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
        conn = None
        try:
            conn = sqlite3.connect(DB_FILE)
            try:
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
            finally:
                conn.close()
                conn = None
        except sqlite3.Error as exc:
            QApplication.restoreOverrideCursor()
            busy = False
            QMessageBox.critical(
                self, "သိမ်းမရပါ", f"အဓိပ္ပာယ် မသိမ်းနိုင်ပါ —\n{exc}")
            return
        finally:
            if conn is not None:  # only if sqlite3.connect itself raised
                conn.close()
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
        # Backfill pronunciation audio for existing words once the window
        # is up; words already having audio are skipped, so this resumes
        # where the last run left off.
        QTimer.singleShot(2000, self.start_sound_backfill)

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
        edit_btn = QPushButton("ရွေးထားသည်ကို ပြင်ဆင် (Enter)", objectName="softButton")
        edit_btn.clicked.connect(self.edit_word)
        self.play_sound_btn = QPushButton("🔊 အသံနားထောင်", objectName="softButton")
        self.play_sound_btn.setToolTip("ရွေးထားသော စကားလုံး၏ အသံ နားထောင်ရန် (Ctrl+P)")
        self.play_sound_btn.setEnabled(False)
        self.play_sound_btn.clicked.connect(self.play_selected_sound)
        delete_btn = QPushButton("ရွေးထားသည်ကို ဖျက်မည်", objectName="dangerButton")
        delete_btn.clicked.connect(self.delete_word)
        add_cn_btn = QPushButton("ရွေးထားသည်သို့ တရုတ်စာ ထည့်မည်", objectName="softButton")
        add_cn_btn.clicked.connect(self.add_chinese)
        quiz_btn = QPushButton("ပုစ္ဆာ ဖွင့်မည်", objectName="accentButton")
        quiz_btn.clicked.connect(self.open_quiz)
        actions.addWidget(edit_btn)
        actions.addWidget(self.play_sound_btn)
        actions.addWidget(delete_btn)
        actions.addWidget(add_cn_btn)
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
        conn = sqlite3.connect(DB_FILE)
        cats = [row[0] for row in conn.execute(
            "SELECT DISTINCT category FROM words "
            "WHERE category IS NOT NULL AND category != '' "
            "ORDER BY LOWER(category)"
        ).fetchall()]
        conn.close()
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
        elif self.mm_hint.text().startswith("Searching "):
            self._set_hint(self.mm_hint, "မတွေ့ — ကိုယ်တိုင် ဖြည့်ပါ", "danger_text")
        if cn and not self.ent_cn.text().strip():
            self.ent_cn.setText(normalize_chinese_entry(cn))
            self._set_hint(self.cn_hint, "အွန်လိုင်းမှ တွေ့ရှိ ✓", "accent_text")
            filled.append("Chinese")
        elif self.cn_hint.text().startswith("Searching "):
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
        if self._backfill_running:
            return
        conn = sqlite3.connect(DB_FILE)
        rows = conn.execute(
            "SELECT id, english FROM words "
            "WHERE sound IS NULL AND TRIM(english) != '' ORDER BY id"
        ).fetchall()
        conn.close()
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
            conn = sqlite3.connect(DB_FILE, timeout=30)
        except sqlite3.Error:
            return True
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM words WHERE id IN (%s) AND sound IS NULL"
                % placeholders, word_ids).fetchone()
        except sqlite3.Error:
            return True
        finally:
            conn.close()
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
        conn = sqlite3.connect(DB_FILE)
        try:
            glosses = _hanzi_glosses(conn)
        finally:
            conn.close()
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
        conn = sqlite3.connect(DB_FILE)
        try:
            row = conn.execute(
                "SELECT sound FROM words "
                "WHERE english = ? COLLATE NOCASE AND sound IS NOT NULL LIMIT 1",
                (eng,),
            ).fetchone()
        finally:
            conn.close()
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
            if data and word_id:
                store_sound(word_id, data)
        except Exception:
            data = None
        finally:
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
        eng, cn, mm, cat = values
        try:
            conn = sqlite3.connect(DB_FILE)
            try:
                word_id = conn.execute(
                    "INSERT INTO words (english, chinese, myanmar, category) VALUES (?,?,?,?)",
                    (eng, cn, mm, cat),
                ).lastrowid
                rebuild_word_chars(conn, [word_id])
                conn.commit()
            finally:
                conn.close()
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
        found = self.selected_word()
        if not found:
            return
        word_id, _values = found
        cn = normalize_chinese_entry(normalize_myanmar_text(self.ent_cn.text()))
        if not cn:
            QMessageBox.warning(self, "သတိပေးချက်", "ပထမ တရုတ်အဓိပ္ပာယ် ရိုက်ထည့်ပါ။")
            return
        conn = sqlite3.connect(DB_FILE)
        conn.execute("UPDATE words SET chinese=? WHERE id=?", (cn, word_id))
        rebuild_word_chars(conn, [word_id])
        conn.commit()
        conn.close()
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
        eng, cn, mm, cat = values
        word_id = self.editing_id
        try:
            conn = sqlite3.connect(DB_FILE)
            try:
                conn.execute(
                    "UPDATE words SET english=?, chinese=?, myanmar=?, category=? WHERE id=?",
                    (eng, cn, mm, cat, word_id),
                )
                rebuild_word_chars(conn, [word_id])
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            QMessageBox.critical(self, "သိမ်းမရပါ", f"စကားလုံး မပြင်နိုင်ပါ —\n{exc}")
            return
        previous_english = getattr(self, "_editing_english", None)
        self.cancel_edit()
        self._clear_filter()
        self._refresh_filter_options()
        self.load_words()
        self._reveal_word(word_id)
        # Re-download when the English word changed or no audio exists yet.
        if eng != previous_english or get_sound(word_id) is None:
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
        conn = sqlite3.connect(DB_FILE)
        try:
            # foreign_keys is off, so the ON DELETE CASCADE never fires —
            # delete the breakdown rows explicitly.
            conn.executemany("DELETE FROM word_chars WHERE word_id=?",
                             [(word_id,) for word_id in ids])
            conn.executemany("DELETE FROM words WHERE id=?",
                             [(word_id,) for word_id in ids])
            conn.commit()
        finally:
            conn.close()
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
            sql_order = f"{col} COLLATE NOCASE {order}, words.id DESC"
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
        conn = sqlite3.connect(DB_FILE)
        rows = conn.execute(
            f"SELECT {', '.join(self.tree_columns)} FROM words {where} ORDER BY {sql_order}",
            params,
        ).fetchall()
        conn.close()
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
        if not self._backfill_running:
            return text
        done, total, failed = getattr(self, "_sound_progress_state", (0, 0, 0))
        detail = f" • အသံများ ဒေါင်းလုဒ်… {done}/{total}"
        if failed:
            detail += f" ({failed} လုံး မရ)"
        return text + detail

    def _total_count(self):
        conn = sqlite3.connect(DB_FILE)
        total = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        conn.close()
        return total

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
        try:
            exporter(path, rows)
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
            conn = sqlite3.connect(DB_FILE)
            where = ""
            params = ()
            if category:
                where = " WHERE LOWER(category) = LOWER(?)"
                params = (category,)
            rows = conn.execute(
                "SELECT english, category, myanmar, chinese FROM words%s "
                "ORDER BY RANDOM() LIMIT 10" % where,
                params,
            ).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) FROM words%s" % where, params
            ).fetchone()[0]
            conn.close()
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


# First family in the chain wins for each text run, so Latin letters are
# always drawn from a real English font instead of the Myanmar font's
# built-in (often mismatched) Latin glyphs, e.g. "ကျွန်မ Padauk ပါ။".
LATIN_FONT_CANDIDATES = (
    "Segoe UI",
    "Roboto",
    "Noto Sans",
    "Arial",
    "Helvetica",
)

# Last in the chain: covers Chinese runs that neither the Latin nor the
# Myanmar font provides.
CJK_FONT_CANDIDATES = (
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "PingFang SC",
    "Noto Sans CJK SC",
    "SimSun",
)


def build_ui_font(myanmar_family):
    """Application font with a Latin -> Myanmar -> CJK fallback chain.

    Every run of text is rendered with the first family in the chain that
    provides its glyphs, so mixed English/Myanmar strings keep a uniform
    look instead of showing the Myanmar font's own Latin alphabet."""
    installed = set(QFontDatabase.families())
    families = [myanmar_family]
    for candidate in LATIN_FONT_CANDIDATES:
        if candidate in installed and candidate != myanmar_family:
            families.insert(0, candidate)
            break
    for candidate in CJK_FONT_CANDIDATES:
        if candidate in installed and candidate not in families:
            families.append(candidate)
            break
    font = QFont()
    font.setFamilies(families)
    font.setPointSize(11)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    return font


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
