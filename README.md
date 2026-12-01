# VocApp

VocApp is a small desktop vocabulary manager built with Python and PySide6 (Qt). It is designed for English, Chinese, and Myanmar vocabulary and stores words in a local SQLite database.

## Features

- Add English, Chinese, and Myanmar vocabulary.
- Search words across all three language fields. When nothing matches your
  library, matching entries from the local `ornagai.db` dictionary are shown
  as italic **Dictionary** rows (clearly not saved words). The dictionary
  lookup runs in the background, so the window stays responsive while typing.
- Edit and delete saved vocabulary.
- Add or update a Chinese definition for a selected word.
- Open a quiz window with up to 10 randomly selected words from the selected
  category filter (the whole library when **All categories** is chosen).
- Use Myanmar-compatible fonts when available.
- Package the application as a Windows executable with PyInstaller.
- Pronunciation audio: word sounds are downloaded from MyOrdbok automatically
  when a word is saved (existing words are backfilled at startup) and stored
  inside `vocabulary.db`, so they replay offline. Play them with the
  🔊 buttons in the word list / editor or with `Ctrl+P`.
- Chinese character breakdown: tap the **Chinese** column (or the 字 button in
  the editor) to see the meaning of each character next to the meaning of the
  whole word — e.g. 成績 (chéngjì) → 成 (chéng) "to complete" → ပြည့်စုံသော … +
  績 (jì) "achievement" → အောင်မြင်မှု. Words that should not be split
  (transliterations, erhua like 藏貓兒) are kept whole; the dialog's
  "Show as one word" toggle remembers that choice per word. Myanmar meanings
  can be fixed per character right in the dialog.
- Web app (`vocapp_web.py` + `web_static/`): the same vocabulary served over
  HTTP for phone/iPad browsers, sharing the one SQLite database with the GUI.
  The quiz is a flashcard flow with a focus countdown (5/10/15 s or off) —
  try to recall the meaning before the answer reveals itself. When the
  home-server PostgreSQL is unreachable, a banner shows and the site turns
  read-only (browsing, quizzes and sounds keep working).

## Requirements

- Windows or Linux with a desktop session
- Python 3.10 or newer
- Packages listed in `requirements.txt` (`PySide6`, plus optional `opencc`, `pypinyin`, `openpyxl`)

The database, exports and font handling use the Python standard library (`sqlite3`, `os`, `unicodedata`).

## Installation

Open PowerShell in the project directory:

```powershell
cd C:\Users\%username%\Desktop\VocApp
py -m venv env
.\env\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If PowerShell blocks activation, run the application with the virtual-environment interpreter directly:

```powershell
.\env\Scripts\python.exe vocapp.py
```

## Run

With the virtual environment activated:

```powershell
python vocapp.py
```

On first launch, the application creates the `words` table in the SQLite database automatically.

## Linux Desktop Shortcut

Create the virtualenv first (the menu entry runs the app through it):

```bash
python3 -m venv .env
.env/bin/python -m pip install -r requirements.txt
```

Then add VocApp to the applications menu (with its icon):

```bash
./install-desktop.sh
```

The menu entry starts `vocapp.py` from this repository using the local `.env`
virtualenv. That means new features are available the next time you launch it
after `git pull` or an edit — there is nothing to rebuild. Only re-run
`.env/bin/python -m pip install -r requirements.txt` when `requirements.txt`
changes, and re-run `./install-desktop.sh` if you move the repository.

Remove the menu entry with:

```bash
./install-desktop.sh --uninstall
```

## Using VocApp

1. Enter English and Myanmar text. Chinese is optional.
2. Select **Save Word** to add the vocabulary.
3. Use the search field to filter the vocabulary table. If no saved word
   matches, results from the local English→Myanmar dictionary (`ornagai.db`)
   appear in italic **Dictionary** rows — they cannot be edited or deleted
   until you add them to your library.
4. Select a row and choose **Edit Selected** to update it.
5. Choose **Cancel Edit** to leave edit mode without saving changes.
6. Choose **Delete Selected** to remove selected words.
7. Choose **Add Chinese to Selected** to add a Chinese definition to the selected row.
8. Choose **Open Quiz**, then **Refresh Items** to display a new random set of up to 10 words from the selected category filter.
9. Use the **☀ Light theme / ☾ Black theme** button in the header (or `Ctrl+T`) to switch themes. The choice is saved in `vocapp.ini` next to the database and restored on the next launch; the app starts in the black theme.

## Vocabulary by Category (data/vocab_by_category.csv)

`data/vocab_by_category.csv` (`category_zh,category_en,english,chinese`) is
imported with:

```bash
.env/bin/python import_vocab_by_category.py --online
```

Chinese is converted to the app's `Traditional (pinyin)` format, Myanmar is
filled from `ornagai.db` (add `--online` to query MyOrdbok for words the local
dictionary misses), and `--dry-run` previews the changes without writing. Rows
already present (same English + category) are skipped; if such a row has an
empty Myanmar gloss, it is filled. The import is safe to re-run, and each CSV
category becomes a category in the GUI's filter.

## Web App (home server, phone, iPad)

`vocapp_web.py` is a FastAPI backend (plus the `web_static/` page) that serves
the **same `vocabulary.db`** as the desktop GUI, so both frontends stay in
sync. It imports only `vocapp_core` — never PySide6 — which keeps the Docker
image slim.

```bash
# Development (LAN only, no login):
VOCAPP_WEB_PASSWORD=something .env/bin/uvicorn vocapp_web:app --host 0.0.0.0 --port 8000
```

Home-server deployment (Docker + optional Cloudflare Tunnel for access from
other networks — no router port forwarding, HTTPS included):
see **WEB_DEPLOY.md** for the step-by-step Burmese guide. Key files:
`Dockerfile`, `docker-compose.yml`, `deploy.env.example` (the compose env
file is `deploy.env` — `.env` is the Python venv folder!).

Endpoints mirror the GUI exactly: word list/search (same `search_clauses`
matching, including per-character Myanmar glosses), CRUD with Traditional +
pinyin normalization and Zawgyi rejection, random-10 quiz, Chinese character
breakdown (view + whole/auto toggle + per-character gloss curation with the
same curated/tombstone semantics), dictionary fallback (`ornagai.db`), and
pronunciation audio fetched on first play and stored in the DB.

## Database Location

`vocabulary.db` lives next to `vocapp.py` (or next to the executable in a PyInstaller build). It is created automatically on first start, so there is nothing to configure. This project commits the database to Git on purpose — it holds your curated vocabulary; commit a checkpointed copy (quit the app first so `-wal` transactions are folded in).

### Optional: home-server PostgreSQL as the primary database

Set `VOCAPP_DATABASE_URL` (GUI and web app both honour it) to store the vocabulary on your home server instead, e.g.:

```bash
# 1. one-time copy of the existing data (uses the repo venv).
#    A missing database is created automatically when your PG user has
#    CREATEDB rights; otherwise the printed command creates it manually:
#    sudo -u postgres createdb -O <your_pg_user> vocapp
.env/bin/python migrate_sqlite_to_postgres.py --url 'postgresql://user:password@192.168.1.20:5432/vocapp'

# 2. point the app at the server
export VOCAPP_DATABASE_URL='postgresql://user:password@192.168.1.20:5432/vocapp'
.env/bin/python vocapp.py
```

While the server is reachable everything is read from and written to PostgreSQL; `vocabulary.db` stays behind as the **offline fallback copy** (refreshed from the server at each start). If the server is unreachable, the app opens that local file in **read-only mode** — searching, browsing and quizzes keep working, and editing waits until the server is back, so the two copies can never diverge. Leave `VOCAPP_DATABASE_URL` empty to keep the classic plain-SQLite behaviour.

After running offline curation/import scripts (`build_chinese_breakdown.py`, `import_*.py`) that write `vocabulary.db` directly, push their changes up with the same migration command (default mode); `--mirror` refreshes the local file from the server instead, and `--dry-run` only shows row counts on both sides.

## Myanmar Fonts

VocApp first checks for an installed Myanmar-compatible font. If one is not available, it registers a bundled `.ttf` from the `fonts/` folder (the static Noto Sans Myanmar Regular; variable fonts are skipped). Keep `fonts/` beside `vocapp.py`, and ship it inside PyInstaller builds (`--add-data "fonts;fonts"`) so PDF export can use it too.

## Build a Windows Executable

Install PyInstaller in the active environment if needed:

```powershell
python -m pip install pyinstaller
pyinstaller --onefile --windowed --name VocabApp --add-data "fonts;fonts" --add-data "assets;assets" vocapp.py
```

No spec file is tracked in the repo — build directly with the command above (add more `--add-data` entries as needed; on Linux/macOS use `:` instead of `;` as the separator). The executable is created in the `dist` directory; `vocapp.py` reads bundled fonts and the window icon from `sys._MEIPASS` and keeps `vocabulary.db` beside the executable.

## The Chinese Character Breakdown (build-time data)

The per-character data (pinyin, English glosses, Myanmar glosses) is precomputed
and stored inside `vocabulary.db` (tables `hanzi` and `word_chars`). To
regenerate it:

```bash
# 1. Download CC-CEDICT once (about 5 MB)
curl -L -o cedict.txt.gz \
  "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
gunzip cedict.txt.gz

# 2. Import the dictionary + curated glosses and rebuild the breakdown rows
python3 build_chinese_breakdown.py --cedict cedict.txt

# 3. Optional: auto-suggest Myanmar glosses from the local Ornagai dictionary
#    (offline, instant). Results are marked "auto" in the UI until reviewed.
#    Without ornagai.db, the online MyOrdbok suggester still works:
#    --suggest-mdbg --suggest-limit 300
python3 build_chinese_breakdown.py --suggest-ornagai --suggest-limit 300
python3 build_chinese_breakdown.py --suggest-ornagai --resuggest  # redo source='auto'

# 4. Only recompute the breakdown rows (after editing data/hanzi_myanmar.csv)
python3 build_chinese_breakdown.py --rebuild-only
```

- **Local English→Myanmar dictionary (`ornagai.db`)** — optional, not
  committed (56 MB third-party export). Put it next to `vocapp.py` or point
  `VOCAPP_ORNAGAI_DB` / `--ornagai PATH` at it. When present:
  - `lookup_myanmar()` (the app's auto-fill) answers offline first, then
    falls back to MyOrdbok; no network delay, no Cloudflare blocks.
  - `--suggest-ornagai` fills character glosses from CC-CEDICT's English
    glosses. It skips curated/tombstoned rows, prefers ordinary senses over
    capitalised names, and stores the result as `source='auto'`
    (reviewable in the UI). `--resuggest` regenerates every existing auto row
    (ignoring `--suggest-limit`) and clears auto glosses the dictionary cannot
    back any more; curated rows are still untouched.
  - Data shape: `entries(id, headword, headword_lc)` →
    `senses(entry_id, sense_no, pos, pron_my, definition_my)` →
    `examples(text_en)`.

- `data/hanzi_myanmar.csv` (`hanzi,pinyin,myanmar,reading_note`) holds the
  human-curated Myanmar glosses; curated rows are never overwritten by
  generated data. `reading_note` marks special cases such as
  `erhua — နောက်ဆက် "-r" အသံ`.
- Special `myanmar` cells in the CSV:
  - `-` — tombstone: the character is intentionally gloss-less. It clears
    the gloss, blocks auto-suggestion, and is sticky (deleting the CSV row
    does not restore auto-suggestion; add a real gloss row to undo).
  - empty with a `reading_note` — note-only row: never wipes an existing
    gloss or pinyin; the character stays eligible for auto-suggestion.
  - duplicate rows: the LAST NON-EMPTY row wins (a row with an empty
    gloss AND an empty note is ignored; use `-` to clear a gloss).
- `python3 build_chinese_breakdown.py --report-myanmar [--report-limit N]`
  prints the Myanmar-gloss coverage report: [1] missing-but-visible
  characters ranked by usage, [2] auto glosses awaiting review, [3] most
  frequent missing characters. It first applies CSV edits and refreshes
  snapshots, so it always reflects the current curated file.
- Words that must not be split can be fixed permanently with
  `--whole-word "english text"` (repeatable), or per word in the dialog.

### CC-CEDICT attribution

English per-character glosses are derived from
[CC-CEDICT](https://www.mdbg.net/chinese/dictionary), edited by MDBG,
licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
Myanmar glosses are original content of this project.

## Project Files

```text
vocapp.py                     Main PySide6 application
vocapp_web.py                 FastAPI web backend (shares vocabulary.db)
web_static/                   Web frontend (index.html / app.js / styles.css)
test_vocapp_web.py            Web backend tests (boots uvicorn in-process)
build_chinese_breakdown.py    Generator for the per-character data
import_vocab_by_category.py   Importer for data/vocab_by_category.csv
install-desktop.sh            Linux applications-menu entry (install/uninstall)
Dockerfile / docker-compose.yml / deploy.env.example   Server deployment
WEB_DEPLOY.md                 Burmese deployment guide (Docker + Cloudflare)
data/hanzi_myanmar.csv        Curated Myanmar glosses per character
data/vocab_by_category.csv    Categorized vocabulary source data
requirements.txt              Python package requirements (desktop + web dev)
requirements-web.txt          Slim deps for the web Docker image (no PySide6)
assets/icon.png               Application icon
fonts/                        Optional Myanmar font files
vocabulary.db                 Local database created at runtime
```

## Notes

- The database path follows the application folder; `DB_FILE` can be reassigned before `init_db()` when embedding or testing.
- Background downloads (pronunciation audio and online gloss suggestions) run in a small worker pool paced by `VOCAPP_SOUND_WORKERS` (default 4; `VOCAPP_LOOKUP_WORKERS`, default 2, for gloss lookups) and `VOCAPP_SOUND_INTERVAL` (default 0.5 s), so the dictionary sites are not hammered by the parallel requests.
- `build/`, `dist/`, `env/`, `.env/` and Python cache files are ignored by Git.
