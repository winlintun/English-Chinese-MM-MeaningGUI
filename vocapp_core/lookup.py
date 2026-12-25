"""Offline/online dictionary lookups, HTTP retry, and pronunciation downloads."""
import html
import http.cookiejar
import json
import os
import pathlib
import queue
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from vocapp_core.config import (
    DOWNLOAD_INTERVAL,
    HTTP_HEADERS,
    MDBG_URL,
    MYORDBOK_URL,
    ORNAGAI_DB,
    ORNAGAI_URL,
    SOUND_API_URL,
    SOUND_REFERER,
    resolve_setting,
)
from vocapp_core.text_utils import normalize_myanmar_text


def _current_ornagai_db():
    return resolve_setting("ORNAGAI_DB", ORNAGAI_DB)


def _current_download_interval():
    return resolve_setting("DOWNLOAD_INTERVAL", DOWNLOAD_INTERVAL)


MAX_HTTP_BYTES = 5 * 1024 * 1024  # 5 MB cap against unbounded upstream responses


def _read_bounded(resp, max_bytes=MAX_HTTP_BYTES):
    data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("HTTP response exceeded %d bytes" % max_bytes)
    return data


def _http_get(url, timeout=10, attempts=3):
    """GET ``url`` with a small retry/backoff."""
    scheme = urllib.parse.urlparse(url).scheme
    if scheme not in ("http", "https"):
        raise ValueError("Only http/https URLs are allowed")
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    attempts = max(1, attempts)
    last_error = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return _read_bounded(resp).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                raise
            last_error = exc
        except urllib.error.URLError as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(min(0.5 * (2 ** attempt), 2.0))
    raise last_error


def _strip_tags(fragment):
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _myordbok_og_meanings(page):
    """Definitions from the current MyOrdbok og:description meta tag."""
    og = re.search(r'<meta property="og:description" content="([^"]*)"', page or "")
    if not og:
        return []
    content = html.unescape(og.group(1))
    start = None
    for index, ch in enumerate(content):
        if "\u1000" <= ch <= "\u109f":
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
    """First distinct Myanmar meaning fragments of a dictionary definition."""
    fragments = []
    for chunk in re.split(r"[၊,;、]|။", definition or ""):
        chunk = chunk.strip(" .…")
        for connective in _MYANMAR_CONNECTIVES:
            if chunk.startswith(connective + " "):
                chunk = chunk[len(connective):].strip()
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


_SHORT_FOLDS = {"does": "do", "goes": "go", "has": "have", "its": "it"}
_NO_ED_FOLD = frozenset(
    """
    breed creed deed feed heed need reed seed speed steed weed
    shed sled
    """.split()
)


def _word_variants(term):
    """Cheap inflection folding: notes->note, boxes->box, running->run."""
    variants = [term]
    if term in _SHORT_FOLDS:
        variants.append(_SHORT_FOLDS[term])
    if term.endswith("ies") and len(term) > 4:
        variants.append(term[:-3] + "y")
    if term.endswith("ied") and len(term) > 4:
        variants.append(term[:-3] + "y")
    if term.endswith("s") and not term.endswith("ss") and len(term) > 3:
        variants.append(term[:-1])
    if term.endswith("es") and len(term) > 3:
        variants.append(term[:-2])
    if term.endswith("ing") and len(term) > 5:
        stem = term[:-3]
        variants.append(stem + "e")
        variants.append(stem)
        if len(stem) > 2 and stem[-1] == stem[-2]:
            variants.append(stem[:-1])
    if term.endswith("ed") and len(term) > 3 and term not in _NO_ED_FOLD:
        variants.append(term[:-1])
        if len(term) > 4:
            stem = term[:-2]
            variants.append(stem)
            if len(stem) > 2 and stem[-1] == stem[-2]:
                variants.append(stem[:-1])
    seen = []
    for variant in variants:
        if variant and variant not in seen:
            seen.append(variant)
    return seen


def lookup_myanmar_local(term):
    """Offline English->Myanmar lookup in the optional Ornagai export."""
    term = (term or "").strip().lower()
    if not term:
        return None
    path = _current_ornagai_db()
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
                (candidate,),
            ).fetchall()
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
    """Dictionary matches for a search term: [(headword, definition), ...]."""
    term = (term or "").strip().lower()
    path = _current_ornagai_db()
    if not term or not os.path.isfile(path):
        return []
    try:
        conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        entries = []
        for candidate in _word_variants(term):
            entries = conn.execute(
                "SELECT id, headword FROM entries WHERE headword_lc = ? "
                "ORDER BY headword, id LIMIT ?",
                (candidate, limit),
            ).fetchall()
            if entries:
                break
        if not entries:
            entries = conn.execute(
                "SELECT id, headword FROM entries "
                "WHERE headword_lc >= ? AND headword_lc < ? "
                "ORDER BY headword_lc, headword, id LIMIT ?",
                (term, term + "\U0010FFFF", limit),
            ).fetchall()
        if not entries and len(term) >= 3:
            entries = conn.execute(
                "SELECT id, headword FROM entries WHERE instr(headword_lc, ?) > 0 "
                "ORDER BY LENGTH(headword), headword, id LIMIT ?",
                (term, limit),
            ).fetchall()
        by_headword = {}
        for entry_id, headword in entries:
            display, fragments = by_headword.setdefault(
                headword.lower(), (headword, [])
            )
            for (definition,) in conn.execute(
                "SELECT definition_my FROM senses WHERE entry_id=? "
                "ORDER BY sense_no LIMIT 3",
                (entry_id,),
            ):
                for piece in myanmar_definition_fragments(definition):
                    if piece not in fragments and len(fragments) < 3:
                        fragments.append(piece)
        return [
            (display, normalize_myanmar_text(" ၊ ".join(fragments)))
            for display, fragments in by_headword.values()
            if fragments
        ]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def lookup_myanmar_detailed(term):
    """(definition, source) — source is 'offline', 'online', or None."""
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
    for candidate in _myordbok_og_meanings(page):
        return candidate
    meanings = re.findall(r'<div class="mean">\s*<p>(.*?)</p>', page, re.S)
    candidates = [_strip_tags(m) for m in meanings if _strip_tags(m)]
    for candidate in candidates:
        if any("\u1000" <= ch <= "\u109f" for ch in candidate):
            if candidate.startswith("~"):
                parts = [
                    p
                    for p in candidate[1:].split()
                    if any("\u1000" <= ch <= "\u109f" for ch in p)
                ]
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
        defs = re.search(
            r'<td class="details">\s*<div class="defs">(.*?)</div>', row, re.S
        )
        if not head:
            continue
        hanzi_m = re.search(r'<div class="hanzi"[^>]*>(.*?)</div>', head.group(1), re.S)
        pinyin_m = re.search(
            r'<div class="pinyin"[^>]*>(.*?)</div>', head.group(1), re.S
        )
        if not hanzi_m:
            continue
        hanzi = _strip_tags(hanzi_m.group(1)).replace(" ", "")
        pinyin = _strip_tags(pinyin_m.group(1)).replace(" ", "") if pinyin_m else ""
        definition = _strip_tags(defs.group(1)) if defs else ""
        tail = re.search(r'<td class="tail">(.*?)</td>', row, re.S)
        hsk_m = (
            re.search(r'<div class="hsk">\s*HSK\s*([0-9]+)', tail.group(1))
            if tail
            else None
        )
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
_DOWNLOAD_BUSY = object()


def _sound_key(term):
    """Normalized in-flight key so 'Apple' and 'apple ' share one download."""
    return (term or "").strip().casefold()


def _sound_session():
    """One opener per download thread with its own cookie jar."""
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
        _sound_next_request = slot + _current_download_interval()
    delay = slot - time.monotonic()
    if delay > 0:
        time.sleep(delay)


def _parallel_run(func, items, max_workers):
    """Yield (item, result) as daemon worker threads finish."""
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
        pending.put(sentinel)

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
        threading.Thread(
            target=work, name="vocapp-download-%d" % index, daemon=True
        ).start()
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
        return _read_bounded(resp)


def _is_mp3(data):
    """MP3 frames start with an ID3 tag or a synchronised frame header."""
    return bool(data) and (
        data[:3] == b"ID3" or (data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    )


def fetch_sound(term):
    """Download the English pronunciation MP3 for a word from MyOrdbok."""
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
