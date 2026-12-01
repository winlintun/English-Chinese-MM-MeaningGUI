# AGENTS.md — VocApp

English–Chinese–Myanmar vocabulary manager. Single-file PySide6 desktop app (`vocapp.py`).

## Run & verify

```bash
source .env/bin/activate        # venv is a folder named .env (NOT .venv)
python vocapp.py                # desktop app
```

- Run the automated test suite (`test_vocapp.py` + `test_vocapp_web.py` + `test_vocapp_postgres.py`, stdlib `unittest`):
  `QT_QPA_PLATFORM=offscreen .env/bin/python -m unittest discover -v`
- Also verify syntax and lint: `python3 -m py_compile vocapp.py vocapp_web.py` and `pyflakes vocapp.py test_vocapp.py vocapp_web.py test_vocapp_web.py` (keep clean; see `report.md`).
- Linux desktop entry: `./install-desktop.sh` installs a menu entry + icon that
  launches `vocapp.py` through the repo's `.env` virtualenv, so source changes
  need no rebuild (only re-install the entry if the repo moves). Remove it with
  `./install-desktop.sh --uninstall`.
- `pyflakes vocapp.py` should stay clean (was used for past fix passes, see `report.md`).
- `requirements.txt` is the full dependency list (PySide6, openpyxl, pypinyin, opencc-python-reimplemented — nothing else needed; online lookups use stdlib `urllib`).

## Database (vocabulary.db)

- Lives next to `vocapp.py`; `VOCAPP_DATA_DIR` env overrides the path (useful for testing on a copy).
- **The DB is committed to git on purpose** (`!*.db` in .gitignore) so curated data is versioned and shareable. The DB runs in WAL mode: **checkpoint before committing** — quit the app (or run `PRAGMA wal_checkpoint(TRUNCATE);`) so transactions sitting in `vocabulary.db-wal` are not lost from the commit.
- Startup creates a rolling backup `vocabulary_backup.db`, refreshed only when `_db_data_fingerprint()` changes. **When adding data tables, extend the fingerprint** or curation changes won't trigger backups.
- Schema changes are numbered `_migrate_*()` functions gated by `PRAGMA user_version` (currently 6). Add a new `_migrate_...`, bump the version, call it from `init_db()`; make it idempotent. No ORM — raw sqlite3 everywhere.

## Home-server PostgreSQL (primary) + SQLite fallback

- `VOCAPP_DATABASE_URL` (e.g. `postgresql://user:pass@192.168.1.20:5432/vocapp`) makes the home server the **primary** database for GUI and web together. Empty = classic local SQLite. `psycopg[binary]` is optional at runtime: missing driver or unreachable server → the local SQLite file serves **read-only** (`PRAGMA query_only`), so the fallback copy can never diverge; write endpoints answer 503 (web) / blocked dialogs (GUI).
- All app SQL flows through `db_session()` (`vocapp_core/db.py`), which yields the PG wrapper (`vocapp_core/pg.py`: `?`→`%s`, `instr()`→`position()`, BYTEA→bytes, errors raised as `sqlite3.Error` subclasses). Keep new SQL dialect-neutral (`LOWER(x)` not `COLLATE NOCASE`; LIKE patterns as params — psycopg needs `%%` for literal `%` in SQL text, `translate_sql()` handles it).
- Startup (`init_db()`): probe (3 s) → ensure schema (`vocapp_meta.user_version=6`, the twin of the SQLite migrations) → **bootstrap** an empty server from the local file → refresh the local mirror. The mirror refresh **refuses to overwrite a locally-changed file** (fingerprint marker `vocabulary.db.pg-mirror.sha256`): after running offline curation/import scripts (`build_chinese_breakdown.py`, `import_*.py`, …) that write the SQLite file directly, push them up with `migrate_sqlite_to_postgres.py` (default mode) or refresh the file with `--mirror`.
- `migrate_sqlite_to_postgres.py --url …` — one-time copy + reconciliation CLI (`--dry-run`, `--mirror`, `--force`). Copies preserve ids, verify row counts, fix identity sequences. A **missing database is created automatically** when the PG user has CREATEDB rights (`ensure_database()` connects to the maintenance DB `postgres`); otherwise the script and the probe reason print the manual `createdb` command.
- Optional integration test: `VOCAPP_TEST_PG_URL=… .env/bin/python -m unittest test_vocapp_postgres` (skipped without it; unit tests use an unreachable port + a fake connection).

## Text conventions

- All Myanmar strings must pass `normalize_myanmar_text()` (NFC, strips ZWSP/ZWNJ/ZWJ). Unicode Burmese only, never Zawgyi; render with bundled `fonts/` Noto Sans Myanmar.
- Chinese entries are stored as `"Traditional (pinyin)"` via `normalize_chinese_entry()` — do not change the format of `words.chinese`; search, editor, exports, and import scripts all parse it.

## Chinese character breakdown (hanzi / word_chars tables)

- Pipeline: `python3 build_chinese_breakdown.py --cedict cedict.txt` (CC-CEDICT, ~5 MB download) → fills `hanzi` dictionary + `word_chars` per-word rows. Idempotent.
- **`data/hanzi_myanmar.csv` holds human-curated Myanmar glosses; generated data must never overwrite `source='curated'` rows.** Auto-suggested rows are `source='auto'` and visibly marked in the UI until reviewed. A `myanmar` cell of `-` in the CSV is a tombstone (`source='tombstone'`: intentional no-gloss, blocks auto-suggestion, sticky in the DB); a note-only row (empty gloss + `reading_note`) is `source='note'` and never wipes an existing gloss or pinyin. Duplicate CSV rows: LAST NON-EMPTY row wins. `--report-myanmar [--report-limit N]` prints the coverage report (missing-but-visible / auto glosses to review / most frequent missing) after applying CSV edits.
- Split rule: a wrong split is worse than no split — split a word only when every character exists in the `hanzi` table; transliterations/proper nouns stay whole via `words.breakdown_mode='whole'` (dialog toggle or `--whole-word`).
- `word_chars` snapshots pinyin/english/myanmar/note per word. Curating a gloss in the dialog (`_save_gloss`) updates `hanzi`, directly patches existing `word_chars` snapshots, and rebuilds only auto-mode words that were whole because the character was unknown. Bulk edits: run `python3 build_chinese_breakdown.py --rebuild-only`.
- Keep the `pypinyin`/`opencc` imports guarded inside `_generate_pinyin` / `_simplified_to_traditional`
  (graceful degradation when the optional deps are missing).

## Online lookups

- MyOrdbok redesigned to client-side rendering: `lookup_myanmar()` reads the `og:description` meta tag. Ornagai API is Cloudflare-403 now. MDBG is used for Chinese.
- **`ornagai.db` (optional local English→Myanmar dictionary, ~56 MB, gitignored):** when present next to `vocapp.py` (or `VOCAPP_ORNAGAI_DB`), `lookup_myanmar()` answers offline first and the pipeline's `--suggest-ornagai` fills glosses without network, replacing the noisy `--suggest-mdbg` path. `--resuggest` regenerates `source='auto'` rows; curated/tombstone rows are never touched. Both read the DB read-only (`entries.headword` → `senses.definition_my`).
- Parallel background downloads use `DOWNLOAD_WORKERS` (env `VOCAPP_SOUND_WORKERS`, default 4; gloss lookups use `LOOKUP_WORKERS` / `VOCAPP_LOOKUP_WORKERS`, default 2) through the daemon-thread `_parallel_run()` helper; `_pace_remote_request()` spaces request starts across those threads (`VOCAPP_SOUND_INTERVAL`, default 0.5 s) instead of sleeping per word. Each worker keeps its own cookie jar and warms the MyOrdbok definition page once. Pronunciation audio is fetched once and stored in the DB.
- The search fallback (`search_ornagai`) also runs on a daemon worker (`_start_dictionary_search` is single-flight); results are discarded unless the token, term and category still match, so slow scans never block or overwrite newer searches.

## Spec docs

`feature.md` / `feature-do.md` are the product specs for the character-breakdown feature; `report.md` / `report-font.md` record past fix passes.

## Web app (vocapp_web.py + web_static/)

- `vocapp_web.py` is a FastAPI backend sharing the GUI's SQLite DB; **it must import only `vocapp_core`, never `vocapp`/PySide6** (keeps the Docker image slim and the desktop deps optional).
- Frontend: `web_static/` — vanilla **ES modules** under `web_static/js/` (state/api/ui/list/editor/quiz/breakdown/app), no build step, served straight by FastAPI. `list.js` ↔ `editor.js` import each other's functions (runtime-only cycle — safe with ES live bindings; keep imports function-scoped). `TestFrontendStructure` asserts the wiring invariants (every `$("id")` in JS exists in index.html) — extend it when adding views.
- Quiz is a flashcard flow with a focus countdown (5/10/15 s or off, `#quizTimerSelect`); offline read-only mode surfaces via `#offlineBanner` (`/healthz` `db_read_only` + 503 `detail.code === "offline"` → `ui.markOffline()`; writes disable, reads incl. sounds stay). Touch targets: 44px controls + 16px inputs on coarse/small screens (iOS focus-zoom guard).
- Env vars: `VOCAPP_WEB_PASSWORD` (login; empty = open access, LAN only), `VOCAPP_DATA_DIR` (DB location, same as GUI), `VOCAPP_WEB_SKIP_INIT_DB` (tests only). Session auth is an HMAC-signed cookie — no storage, restart-safe, invalidated by a password change.
- Endpoint semantics intentionally mirror the GUI (search `search_clauses`, CRUD normalization + Zawgyi rejection, random-10 quiz, breakdown view/toggle/gloss curation with curated/tombstone rules, `ornagai.db` dictionary fallback, on-play audio fetch stored in the DB). Change behaviour in `vocapp.py` and `vocapp_web.py` together.
- Web tests (`test_vocapp_web.py`) boot one uvicorn server per test class and redirect the DB via the same `vocapp` module-attribute overrides as `test_vocapp.py` (`_TempDbMixin`). Never point them at the real `vocabulary.db`.
- Deployment: Docker (`Dockerfile`, `requirements-web.txt`) + `docker-compose.yml` with `deploy.env` (**not `.env` — that folder is the Python venv**). The container mounts the repo/data dir so GUI and web share `vocabulary.db`; run it as the DB owner's UID. External access: Cloudflare Tunnel (`WEB_DEPLOY.md` has the Burmese step-by-step; router port forwarding is NOT used).

<!-- WORKFORCE-MANAGED-START -->
# English-Chinese-MM-MeaningGUI — Agent Instructions (AGENTS)

> Auto-generated from project goals and Workforce Reference Docs (`1.Personal-Agent-Documents.md, 2.The-Personal-AI-Workforce-Company.md, 3.Best-Practices-for-Managing-the-User-AI.md`).

## 1. Project Goal & Scope (Ref Doc 1 — Project Charter)
- **Project:** `English-Chinese-MM-MeaningGUI`
- **Goal:** VocApp — VocApp is a small desktop vocabulary manager built with Python and PySide6 (Qt). It is designed for English, Chinese, and Myanmar vocabulary and stores words in a local SQLite database.
- **Detected Stack:** python, gui, sql
- **Lifecycle:** `Start → Plan → Do & Test → Monitor → Close`

## 2. User Language & Communication Profile (Mandatory)
- **Primary Language:** Burmese (မြန်မာစာ) — ရိုးရှင်းနားလည်လွယ်အောင် ရှင်းပြရမည်။
- **Academic / CS Terms:** Pair with Traditional Chinese (`繁體中文`, TOCFL B1), e.g. Algorithm (`演算法`), Matrix (`矩陣`), Vector Database (`向量資料庫`).
- **English Level:** Basic — Coding/Tech keywords များကို မြန်မာလို အမြဲတွဲရှင်းပြရမည်။

## 3. 4-Tier AI Workforce Hierarchy & Harness Rules (Ref Doc 2 & 3)
- **Gatekeeper:** Never execute major changes without CEO approval; invalidate on directive tamper.
- **Circuit Breaker:** Max 2 retries per step with corrective feedback; escalate to CEO if still blocked.
- **Protected Data Guard:** NEVER delete, truncate, or overwrite `data/**`, `backups/**`, `migrations/**`, `*.db`, `*.sqlite*`, `*.sql`, `.env*`.
- **Persistent Memory CLI:**
  - Read: `python3 main.py --memory-read "<query>"` --workspace "/home/winlintun/Desktop/English-Chinese-MM-MeaningGUI"
  - Save (CEO approved): `python3 main.py --memory-write "<topic>" "<summary>" --approve` --workspace "/home/winlintun/Desktop/English-Chinese-MM-MeaningGUI"

## 4. Autonomous Goal Completion & Mandatory Testing (目標導向自動完成與強制測試)
- **Complete End-to-End Delivery:** Once CEO approves the goal/plan, autonomously build all required files, modules, and features to fulfill the user's goal completely — never stop at half-finished stubs or unimplemented `TODO` placeholders.
- **Mandatory Automated Testing (`強制自動化測試`):** Before reporting completion, write and run automated tests (unit/integration/smoke tests) verifying every core requirement of the user's goal.
- **Verify & Self-Fix Loop:** If any test, lint, or runtime check fails, inspect the error, fix the root cause, and re-run tests until 100% green (up to Circuit Breaker limit; escalate to CEO only if truly blocked).
- **Definition of Done (`完成定義`):** A task is ONLY complete when (1) the user's goal works end-to-end, (2) all tests pass with verifiable output, and (3) docs/configs are updated cleanly.
<!-- WORKFORCE-MANAGED-END -->
