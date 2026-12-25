"""VocApp web backend — a FastAPI app sharing the desktop GUI's database.

The server imports only ``vocapp_core`` (never ``vocapp``/PySide6), so a slim
container image can serve the vocabulary on a home server while the desktop
GUI keeps using the very same data.

Run:
    .env/bin/uvicorn vocapp_web:app --host 0.0.0.0 --port 8000

Environment:
    VOCAPP_WEB_PASSWORD   login password (empty = open access, LAN only!)
    VOCAPP_DATA_DIR       where vocabulary.db lives (same override as GUI)
    VOCAPP_WEB_SKIP_INIT_DB  set to skip the startup migrate/backup pass
    VOCAPP_DATABASE_URL   home-server PostgreSQL primary (see vocapp_core.pg);
                          unreachable server -> read-only SQLite fallback
"""
import concurrent.futures
import contextlib
import datetime
import hashlib
import hmac
import os
import sqlite3
import threading
import time

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from vocapp_core.config import CATEGORIES, FONT_DIR
from vocapp_core.db import (
    current_backend,
    db_read_only,
    db_session,
    init_db,
    insert_returning_id,
    load_word_breakdown,
    rebuild_word_chars,
    store_sound,
    try_reconnect_postgres,
)
from vocapp_core.lookup import (
    fetch_sound,
    lookup_chinese,
    lookup_myanmar_detailed,
    search_ornagai,
)
from vocapp_core.pg import DatabaseError
from vocapp_core.text_utils import (
    _HANZI_RE,
    looks_like_zawgyi,
    normalize_chinese_entry,
    normalize_myanmar_text,
    search_clauses,
)

__all__ = ["app"]

SESSION_COOKIE = "vocapp_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600
_LOGIN_RATE_LIMIT = 10
_LOGIN_WINDOW_SECONDS = 60.0
_login_attempts = {}
_login_attempts_lock = threading.Lock()
_WORD_COLUMNS = ("id", "english", "chinese", "category", "myanmar", "sound")
_SORTABLE = set(_WORD_COLUMNS)
_WEB_STATIC_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "web_static")


class LoginPayload(BaseModel):
    password: str = Field(default="", max_length=256)


class WordPayload(BaseModel):
    english: str = Field(default="", max_length=300)
    myanmar: str = Field(default="", max_length=1000)
    chinese: str = Field(default="", max_length=300)
    category: str = Field(default="", max_length=100)


class ChinesePayload(BaseModel):
    chinese: str = Field(default="", max_length=300)


class BreakdownModePayload(BaseModel):
    mode: str = Field(default="", max_length=20)


class GlossPayload(BaseModel):
    myanmar: str = Field(default="", max_length=500)


class LookupPayload(BaseModel):
    english: str = Field(default="", max_length=300)


def _client_ip(request: Request):
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip
    return request.client.host if request.client else "unknown"


def _is_https_request(request: Request):
    if request.url.scheme == "https":
        return True
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def _check_login_rate_limit(ip):
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    with _login_attempts_lock:
        recent = [t for t in _login_attempts.get(ip, []) if t > cutoff]
        if recent:
            _login_attempts[ip] = recent
        else:
            _login_attempts.pop(ip, None)
        return len(recent) >= _LOGIN_RATE_LIMIT


def _record_login_failure(ip):
    now = time.monotonic()
    with _login_attempts_lock:
        _login_attempts.setdefault(ip, []).append(now)


def _clear_login_failures(ip):
    with _login_attempts_lock:
        _login_attempts.pop(ip, None)


# --------------------------------------------------------------------------
# Auth: a password from the environment + an HMAC-signed session cookie.
# No storage: restarting (or changing the password) invalidates sessions.
# --------------------------------------------------------------------------

def current_web_password():
    return (os.environ.get("VOCAPP_WEB_PASSWORD") or "").strip()


def _session_secret(password):
    return hashlib.sha256(
        ("vocapp-web-v1:" + password).encode("utf-8")).digest()


def _sign(password, expiry_text):
    return hmac.new(
        _session_secret(password), expiry_text.encode("ascii"),
        "sha256").hexdigest()


def _make_token(password):
    expiry = int(time.time()) + SESSION_TTL_SECONDS
    return "%d.%s" % (expiry, _sign(password, str(expiry)))


def _valid_token(password, token):
    if not token or "." not in token:
        return False
    expiry, _, signature = token.partition(".")
    if not expiry.isdigit() or int(expiry) < int(time.time()):
        return False
    return hmac.compare_digest(signature, _sign(password, expiry))


def _is_authed(request):
    password = current_web_password()
    if not password:
        return True
    return _valid_token(password, request.cookies.get(SESSION_COOKIE, ""))


@contextlib.asynccontextmanager
async def _lifespan(_app):
    # Same startup behaviour as the GUI's main(): create/migrate + backup.
    if not os.environ.get("VOCAPP_WEB_SKIP_INIT_DB"):
        init_db()
    yield


app = FastAPI(title="VocApp Web", lifespan=_lifespan)

_OFFLINE_DETAIL = {
    "code": "offline",
    "message": "Home server မချိတ်ဆက်နိုင်ပါ — ဖတ်ရုံသက်သက်သာ "
               "အသုံးပြုနိုင်ပါသည်။ Server ပြန်လာမှ ပြင်ဆင်/ဖျက်နိုင်ပါမည်။",
}


@app.exception_handler(sqlite3.Error)
async def _database_error_handler(_request, exc):
    """Map backend failures to a clean JSON response instead of a 500.

    A PostgreSQL failure mid-request (DatabaseError, already rolled back and
    degraded to the fallback by db_session) or a write hitting the read-only
    fallback is reported as 503 "offline" — the same contract as
    ``_ensure_writable``. Anything else stays a 500 with a generic detail.
    """
    if (isinstance(exc, DatabaseError) or db_read_only()
            or "readonly" in str(exc).lower()):
        return JSONResponse(
            status_code=503, content={"detail": dict(_OFFLINE_DETAIL)})
    return JSONResponse(
        status_code=500,
        content={"detail": {"code": "db_error",
                            "message": "database error"}})


@app.middleware("http")
async def _security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; media-src 'self' blob:; style-src 'self'; "
        "script-src 'self'; img-src 'self' data:; font-src 'self'",
    )
    return response


@app.middleware("http")
async def _require_login(request, call_next):
    """Protect every /api/* route except the auth endpoints and health.

    Static assets (page, css, js, fonts) stay open — they carry no data; the
    page itself asks /api/auth/status and shows the login card if needed.
    """
    path = request.url.path
    password = current_web_password()
    if (password and path.startswith("/api/")
            and not path.startswith("/api/auth/")):
        if not _valid_token(password, request.cookies.get(SESSION_COOKIE, "")):
            return JSONResponse({"detail": "login required"}, status_code=401)
    return await call_next(request)


@app.get("/healthz")
def healthz(retry: int = 0):
    if retry and db_read_only():
        try_reconnect_postgres()
    backend = current_backend()
    return {
        "status": "ok",
        "auth": bool(current_web_password()),
        "db": backend["mode"],
        "db_read_only": backend["read_only"],
    }


@app.get("/api/auth/status")
def auth_status(request: Request):
    password = current_web_password()
    return {
        "auth_required": bool(password),
        "authenticated": _is_authed(request),
    }


@app.post("/api/auth/login")
def login(body: LoginPayload, request: Request):
    password = current_web_password()
    if not password:
        return {"ok": True, "message": "no password configured"}
    ip = _client_ip(request)
    if _check_login_rate_limit(ip):
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited",
                    "message": "ကြိုးစားမှု များလွန်းနေသည် — ခဏစောင့်ပြီး ပြန်စမ်းပါ။"})
    supplied = body.password or ""
    if not hmac.compare_digest(
            supplied.encode("utf-8"), password.encode("utf-8")):
        _record_login_failure(ip)
        raise HTTPException(status_code=401, detail="wrong password")
    _clear_login_failures(ip)
    response = JSONResponse({"ok": True})
    response.set_cookie(
        SESSION_COOKIE, _make_token(password), max_age=SESSION_TTL_SECONDS,
        httponly=True, samesite="lax", secure=_is_https_request(request))
    return response


@app.post("/api/auth/logout")
def logout(request: Request):
    response = JSONResponse({"ok": True})
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, samesite="lax",
        secure=_is_https_request(request))
    return response


# --------------------------------------------------------------------------
# Shared DB helpers (mirror the GUI's query/normalization rules exactly).
# --------------------------------------------------------------------------

def _known_categories(conn):
    cats = list(CATEGORIES)
    # GROUP BY (not SELECT DISTINCT) so ORDER BY LOWER(category) is valid on PostgreSQL.
    for (cat,) in conn.execute(
            "SELECT category FROM words "
            "WHERE category IS NOT NULL AND category != '' "
            "GROUP BY category ORDER BY LOWER(category)"):
        if cat not in cats:
            cats.append(cat)
    return cats


def _normalize_category(value, known):
    value = (value or "").strip()
    for cat in known:
        if value.lower() == cat.lower():
            return cat
    return CATEGORIES[0]


def _read_word_payload(body: WordPayload, known):
    english = normalize_myanmar_text(body.english or "")
    myanmar = normalize_myanmar_text(body.myanmar or "")
    chinese = normalize_chinese_entry(
        normalize_myanmar_text(body.chinese or ""))
    if not english or not myanmar:
        raise HTTPException(
            status_code=400,
            detail={"code": "missing_field",
                    "message": "အင်္ဂလိပ်နှင့် မြန်မာစာလုံး လိုအပ်ပါသည်။"})
    if looks_like_zawgyi(myanmar):
        raise HTTPException(
            status_code=400,
            detail={"code": "zawgyi",
                    "message": "Zawgyi စာလုံးများ မသိမ်းနိုင်ပါ — Unicode "
                               "သာ သုံးပါ။"})
    category = _normalize_category(body.category or "", known)
    return english, chinese, myanmar, category


def _word_row(conn, word_id):
    row = conn.execute(
        "SELECT id, english, chinese, category, myanmar, "
        "(sound IS NOT NULL) FROM words WHERE id=?", (word_id,)).fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "english": row[1] or "",
        "chinese": row[2] or "",
        "category": row[3] or CATEGORIES[0],
        "myanmar": row[4] or "",
        "has_sound": bool(row[5]),
    }


def _sort_sql(sort, order):
    # Mirrors VocabApp._current_rows ordering (sound groups missing audio).
    if sort == "id":
        return "words.id %s" % order
    if sort == "sound":
        return "(words.sound IS NULL) %s, words.id DESC" % order
    # LOWER() sorts case-insensitively on both SQLite and PostgreSQL.
    return "LOWER(%s) %s, words.id DESC" % (sort, order)


def _ensure_writable():
    """503 while the home server is unreachable (read-only fallback).

    The fallback copy must never diverge from the server, so every
    write endpoint stops here instead of touching the local file.
    """
    if db_read_only():
        raise HTTPException(status_code=503, detail=dict(_OFFLINE_DETAIL))


# --------------------------------------------------------------------------
# Words: list/search/paginate + CRUD.
# --------------------------------------------------------------------------

@app.get("/api/words")
def list_words(search: str = "", category: str = "", sort: str = "id",
               order: str = "asc", limit: int = 100, offset: int = 0):
    term = normalize_myanmar_text(search)
    sort = sort if sort in _SORTABLE else "id"
    order = "DESC" if order.lower() == "desc" else "ASC"
    limit = max(1, min(500, int(limit)))
    offset = max(0, int(offset))

    clauses, params = [], []
    if category:
        clauses.append("(LOWER(category) = LOWER(?))")
        params.append(category)
    if term:
        clause, search_params = search_clauses(term)
        clauses.append(clause)
        params.extend(search_params)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    with db_session() as conn:
        filtered = conn.execute(
            "SELECT COUNT(*) FROM words %s" % where, params).fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        rows = conn.execute(
            "SELECT id, english, chinese, category, myanmar, "
            "(sound IS NOT NULL) FROM words %s ORDER BY %s LIMIT ? OFFSET ?"
            % (where, _sort_sql(sort, order)),
            params + [limit, offset]).fetchall()
        words = [
            {"id": r[0], "english": r[1] or "", "chinese": r[2] or "",
             "category": r[3] or CATEGORIES[0], "myanmar": r[4] or "",
             "has_sound": bool(r[5])}
            for r in rows
        ]
    return {"total": total, "filtered": filtered, "words": words}


@app.post("/api/words", status_code=201)
def create_word(body: WordPayload):
    _ensure_writable()
    with db_session() as conn:
        english, chinese, myanmar, category = _read_word_payload(
            body, _known_categories(conn))
        word_id = insert_returning_id(
            conn,
            "INSERT INTO words (english, chinese, myanmar, category) "
            "VALUES (?,?,?,?)", (english, chinese, myanmar, category))
        rebuild_word_chars(conn, [word_id])
        conn.commit()
    return {"id": word_id}


@app.get("/api/words/{word_id}")
def get_word(word_id: int):
    with db_session() as conn:
        word = _word_row(conn, word_id)
    if not word:
        raise HTTPException(status_code=404, detail="word not found")
    return word


@app.put("/api/words/{word_id}")
def update_word(word_id: int, body: WordPayload):
    _ensure_writable()
    with db_session() as conn:
        existing = conn.execute(
            "SELECT english FROM words WHERE id=?", (word_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="word not found")
        english, chinese, myanmar, category = _read_word_payload(
            body, _known_categories(conn))
        # Clear stale pronunciation audio when the English spelling changed.
        if english.strip().lower() != (existing[0] or "").strip().lower():
            conn.execute(
                "UPDATE words SET english=?, chinese=?, myanmar=?, category=?, "
                "sound=NULL WHERE id=?",
                (english, chinese, myanmar, category, word_id))
        else:
            conn.execute(
                "UPDATE words SET english=?, chinese=?, myanmar=?, category=? "
                "WHERE id=?", (english, chinese, myanmar, category, word_id))
        rebuild_word_chars(conn, [word_id])
        conn.commit()
    return {"ok": True, "id": word_id}


@app.delete("/api/words/{word_id}")
def delete_word(word_id: int):
    _ensure_writable()
    with db_session() as conn:
        if not conn.execute(
                "SELECT 1 FROM words WHERE id=?", (word_id,)).fetchone():
            raise HTTPException(status_code=404, detail="word not found")
        # foreign_keys = ON cascades word_chars cleanup (same as the GUI).
        conn.execute("DELETE FROM words WHERE id=?", (word_id,))
        conn.commit()
    return {"ok": True}


@app.post("/api/words/{word_id}/chinese")
def add_chinese(word_id: int, body: ChinesePayload):
    _ensure_writable()
    chinese = normalize_chinese_entry(
        normalize_myanmar_text(body.chinese or ""))
    if not chinese:
        raise HTTPException(
            status_code=400,
            detail={"code": "missing_field",
                    "message": "တရုတ်စာလုံး လိုအပ်ပါသည်။"})
    with db_session() as conn:
        if not conn.execute(
                "SELECT 1 FROM words WHERE id=?", (word_id,)).fetchone():
            raise HTTPException(status_code=404, detail="word not found")
        conn.execute("UPDATE words SET chinese=? WHERE id=?",
                     (chinese, word_id))
        rebuild_word_chars(conn, [word_id])
        conn.commit()
    return {"ok": True, "chinese": chinese}


@app.get("/api/words/{word_id}/audio")
def word_audio(word_id: int, fetch: int = 0):
    with db_session() as conn:
        row = conn.execute(
            "SELECT english, sound FROM words WHERE id=?",
            (word_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    english, sound = row[0] or "", row[1]
    if not sound and fetch:
        # On-demand pronunciation download, exactly like the GUI's play
        # button: fetch once, store in the DB, then serve offline forever.
        _ensure_writable()  # storing needs a writable backend
        sound = fetch_sound(english)
        if sound:
            store_sound(word_id, sound)
    if not sound:
        raise HTTPException(status_code=404, detail="no audio stored")
    return Response(
        content=sound,
        media_type="audio/mpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# --------------------------------------------------------------------------
# Quiz, stats, categories (mirror the GUI's random-10 quiz dialog).
# --------------------------------------------------------------------------

@app.get("/api/quiz")
def quiz(category: str = "", limit: int = 10):
    limit = max(1, min(50, int(limit)))
    where, params = "", []
    if category:
        where = " WHERE LOWER(category) = LOWER(?)"
        params = [category]
    with db_session() as conn:
        rows = conn.execute(
            "SELECT id, english, category, myanmar, chinese, "
            "(sound IS NOT NULL) FROM words%s ORDER BY RANDOM() LIMIT ?"
            % where, params + [limit]).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM words%s" % where, params).fetchone()[0]
    return {"total": total, "words": [
        {"id": r[0], "english": r[1] or "",
         "category": r[2] or CATEGORIES[0], "myanmar": r[3] or "",
         "chinese": r[4] or "", "has_sound": bool(r[5])}
        for r in rows
    ]}


@app.get("/api/categories")
def categories():
    with db_session() as conn:
        return {"categories": _known_categories(conn)}


@app.get("/api/stats")
def stats():
    with db_session() as conn:
        total = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        with_sound = conn.execute(
            "SELECT COUNT(*) FROM words WHERE sound IS NOT NULL"
        ).fetchone()[0]
        counts = conn.execute(
            "SELECT category, COUNT(*) FROM words "
            "WHERE category IS NOT NULL AND category != '' "
            "GROUP BY category ORDER BY LOWER(category)").fetchall()
        known = _known_categories(conn)
        names = [c for c in known if c in {row[0] for row in counts}]
        names += [row[0] for row in counts if row[0] not in names]
        by_name = dict(counts)
        cat_list = [{"name": name, "count": by_name.get(name, 0)}
                    for name in names]
    return {"total": total, "with_sound": with_sound, "categories": cat_list}


# --------------------------------------------------------------------------
# Chinese character breakdown (feature-do.md §7.2 — same rules as the GUI).
# --------------------------------------------------------------------------

@app.get("/api/words/{word_id}/breakdown")
def word_breakdown(word_id: int):
    data = load_word_breakdown(word_id)
    if not data:
        raise HTTPException(status_code=404, detail="no chinese breakdown")
    chinese, myanmar, mode, entries, rows = data
    needed = set()
    for row in rows:
        raw = row[2] or ""
        if raw:
            needed.add(raw)
            needed.update(_HANZI_RE.findall(raw))
    sources, simplified = {}, {}
    if needed:
        with db_session() as conn:
            wanted = sorted(needed)
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                for hanzi, source, simp in conn.execute(
                        "SELECT hanzi, source, simplified FROM hanzi "
                        "WHERE hanzi IN (%s)" % ",".join("?" * len(chunk)),
                        chunk):
                    sources[hanzi] = source or ""
                    if simp and simp != hanzi:
                        simplified[hanzi] = simp
    return {
        "chinese": chinese,
        "word_myanmar": myanmar,
        "mode": mode,
        "entries": [
            {"entry_index": e["entry_index"], "core": e["core"],
             "pinyin": e["pinyin"], "display": e["display"]}
            for e in entries
        ],
        "rows": [
            {"entry_index": r[0], "position": r[1], "hanzi": r[2],
             "pinyin": r[3] or "", "english": r[4] or "",
             "myanmar": r[5] or "", "note": r[6] or ""}
            for r in rows
        ],
        "sources": sources,
        "simplified": simplified,
    }


@app.post("/api/words/{word_id}/breakdown_mode")
def set_breakdown_mode(word_id: int, body: BreakdownModePayload):
    _ensure_writable()
    mode = body.mode or ""
    if mode not in ("auto", "whole"):
        raise HTTPException(status_code=400, detail="mode must be auto|whole")
    with db_session() as conn:
        if not conn.execute(
                "SELECT 1 FROM words WHERE id=?", (word_id,)).fetchone():
            raise HTTPException(status_code=404, detail="word not found")
        conn.execute(
            "UPDATE words SET breakdown_mode=? WHERE id=?", (mode, word_id))
        rebuild_word_chars(conn, [word_id])
        conn.commit()
    return {"ok": True, "mode": mode}


@app.post("/api/hanzi/{char}/gloss")
def curate_gloss(char: str, body: GlossPayload):
    """Curate one character's Myanmar gloss (mirrors _save_gloss).

    An empty or '-' gloss means "explicitly no gloss" (tombstone) and blocks
    auto-suggestion; a gloss for a character missing from the dictionary
    tombstone-persists nothing (auto-suggestion only targets existing rows).
    """
    _ensure_writable()
    if not _HANZI_RE.fullmatch(char):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_char",
                    "message": "တရုတ်စာလုံး တစ်လုံးသာ ပို့ရပါမည်။"})
    myanmar = normalize_myanmar_text(body.myanmar or "")
    if myanmar == "-":
        myanmar = ""
    if myanmar and looks_like_zawgyi(myanmar):
        raise HTTPException(
            status_code=400,
            detail={"code": "zawgyi",
                    "message": "Zawgyi စာလုံးများ မသိမ်းနိုင်ပါ — Unicode "
                               "သာ သုံးပါ။"})
    gloss_source = "curated" if myanmar else "tombstone"
    now = datetime.datetime.now().isoformat(timespec="seconds")
    with db_session() as conn:
        exists = conn.execute(
            "SELECT 1 FROM hanzi WHERE hanzi=?", (char,)).fetchone()
        if not exists and gloss_source == "tombstone":
            return {"persisted": False, "source": "",
                    "message": "%s သည် စာလုံးအဘိဓာန်တွင် မရှိ — ပိတ်ရန် "
                               "အဓိပ္ပာယ်လည်း မရှိ၍ မည်သည့်ပြောင်းလဲမှုမှ "
                               "မသိမ်းဆည်းပါ။" % char}
        if exists:
            conn.execute(
                "UPDATE hanzi SET myanmar=?, source=?, updated_at=? "
                "WHERE hanzi=?", (myanmar, gloss_source, now, char))
        else:
            conn.execute(
                "INSERT INTO hanzi (hanzi, myanmar, source, updated_at) "
                "VALUES (?,?,?,?)", (char, myanmar, gloss_source, now))
        # Fast path: patch every per-character snapshot directly…
        conn.execute(
            "UPDATE word_chars SET myanmar=? WHERE hanzi=?", (myanmar, char))
        # …then rebuild auto-mode words that were kept whole because this
        # character was unknown at snapshot time.
        ids = [row[0] for row in conn.execute(
            "SELECT id FROM words w WHERE w.breakdown_mode='auto' "
            "AND EXISTS (SELECT 1 FROM word_chars c WHERE c.word_id=w.id "
            "AND c.hanzi != ? AND instr(c.hanzi, ?) > 0)", (char, char))]
        if ids:
            rebuild_word_chars(conn, ids)
        conn.commit()
    return {"persisted": True, "source": gloss_source}


# --------------------------------------------------------------------------
# Dictionary fallback + auto-fill lookups (same sources as the GUI).
# --------------------------------------------------------------------------

@app.get("/api/dictionary")
def dictionary(q: str = ""):
    term = normalize_myanmar_text(q)
    rows = search_ornagai(term) if term else []
    return {"results": [
        {"headword": headword, "definition": definition}
        for headword, definition in rows
    ]}


@app.post("/api/lookup")
def lookup(body: LookupPayload):
    term = normalize_myanmar_text(body.english or "")
    if not term:
        raise HTTPException(status_code=400, detail="english term required")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        mm_future = pool.submit(lookup_myanmar_detailed, term)
        cn_future = pool.submit(lookup_chinese, term)
        myanmar, myanmar_source = mm_future.result()
        chinese = cn_future.result()
    return {
        "myanmar": myanmar or "",
        "myanmar_source": myanmar_source or "",
        "chinese": normalize_chinese_entry(chinese) if chinese else "",
    }


# Static assets mount LAST so /api/* routes registered above win.
app.mount("/fonts", StaticFiles(directory=FONT_DIR), name="fonts")
app.mount("/", StaticFiles(directory=_WEB_STATIC_DIR, html=True),
          name="static")
