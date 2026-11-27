# AGENTS.md — VocApp

English–Chinese–Myanmar vocabulary manager. Single-file PySide6 desktop app (`vocapp.py`).

## Run & verify

```bash
source .env/bin/activate        # venv is a folder named .env (NOT .venv)
python vocapp.py                # desktop app
```

- Run the automated test suite (`test_vocapp.py`, stdlib `unittest`):
  `QT_QPA_PLATFORM=offscreen .env/bin/python -m unittest discover -v`
- Also verify syntax and lint: `python3 -m py_compile vocapp.py` and `pyflakes vocapp.py test_vocapp.py` (keep clean; see `report.md`).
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
