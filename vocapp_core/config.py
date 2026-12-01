"""Shared paths, constants, and runtime configuration for VocApp."""
import os
import sys

# In a PyInstaller onefile build, bundled data (fonts) lives in the temp
# _MEIPASS folder, but the database must stay next to the executable so it
# survives restarts.
BUNDLE_DIR = getattr(
    sys,
    "_MEIPASS",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)
_APP_HOME = (
    os.path.dirname(os.path.abspath(sys.executable))
    if getattr(sys, "frozen", False)
    else BUNDLE_DIR
)
DATA_DIR = os.environ.get("VOCAPP_DATA_DIR") or _APP_HOME

_font_dirs = [os.path.join(BUNDLE_DIR, "fonts"), os.path.join(DATA_DIR, "fonts")]
FONT_DIR = next((p for p in _font_dirs if os.path.isdir(p)), _font_dirs[0])
DB_FILE = os.path.join(DATA_DIR, "vocabulary.db")
BACKUP_FILE = DB_FILE.replace(".db", "") + "_backup.db"
BACKUP_HASH_FILE = BACKUP_FILE + ".sha256"
SETTINGS_FILE = os.path.join(DATA_DIR, "vocapp.ini")

SEARCH_PLACEHOLDER = "စာလုံးရှာဖွေရန်…"
CATEGORIES = ("TOEIC", "TextBook")

# Primary PostgreSQL backend (home server). Set VOCAPP_DATABASE_URL, e.g.
#   postgresql://vocapp:password@192.168.1.20:5432/vocapp
# Empty (default) keeps the classic local-SQLite mode; an unreachable
# server falls back to the local SQLite file in read-only mode.
DATABASE_URL = os.environ.get("VOCAPP_DATABASE_URL") or ""
COLUMN_LABELS = {
    "id": "ID",
    "english": "အင်္ဂလိပ်",
    "chinese": "တရုတ်",
    "category": "အမျိုးအစား",
    "myanmar": "မြန်မာ",
    "sound": "အသံ",
}

MYORDBOK_URL = "https://myordbok.com/definition?q="
SOUND_API_URL = "https://myordbok.com/api/pronunciation"
SOUND_REFERER = "https://myordbok.com/definition"
ORNAGAI_URL = "https://www.ornagai.com/index.php/api/word/?q="
MDBG_URL = "https://www.mdbg.net/chinese/dictionary?client=opensearch-wdb-v1&wdqb="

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

_or_ornagai_paths = [os.path.join(p, "ornagai.db") for p in (DATA_DIR, BUNDLE_DIR)]
ORNAGAI_DB = os.environ.get("VOCAPP_ORNAGAI_DB") or next(
    (p for p in _or_ornagai_paths if os.path.isfile(p)), _or_ornagai_paths[0]
)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def resolve_setting(attr_name, default):
    """Read a runtime path/setting, honouring overrides on the ``vocapp`` module.

    Tests and CLI scripts reassign ``vocapp.DB_FILE``, ``vocapp.ORNAGAI_DB``,
    ``vocapp.SETTINGS_FILE``, etc. Checking ``sys.modules['vocapp']`` keeps
    every core module synchronized with those overrides.
    """
    mod = sys.modules.get("vocapp")
    if mod is not None and hasattr(mod, attr_name):
        return getattr(mod, attr_name)
    return default
