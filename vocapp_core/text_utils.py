"""Text normalization, Zawgyi detection, Chinese parsing, and search helpers."""
import re
import unicodedata


def normalize_myanmar_text(text):
    if text is None:
        return ""
    text = text.strip()
    text = text.replace("\u200b", "")
    text = text.replace("\u200c", "")
    text = text.replace("\u200d", "")
    return unicodedata.normalize("NFC", text)


_HANZI_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3007]")
_S2T_RUN_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3007]+")

_s2t_converter = None
_s2t_failed = False


def _simplified_to_traditional(text):
    """Convert Simplified characters to Traditional; no-op with opencc missing.

    Conversion is applied per hanzi run, and only when the run contains at
    least one genuinely Simplified character. Runs that are already fully
    Traditional are passed through untouched, which protects them from
    OpenCC's phrase dictionary (it would otherwise rewrite e.g. 合家庭
    to 閤家庭) and keeps the conversion idempotent.
    """
    global _s2t_converter, _s2t_failed
    if _s2t_failed or not text or not _HANZI_RE.search(text):
        return text
    if _s2t_converter is None:
        try:
            from opencc import OpenCC
        except ImportError:
            _s2t_failed = True
            print(
                "opencc is not installed — Chinese stays as typed "
                "(pip install opencc-python-reimplemented)"
            )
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
    """Build tone-marked pinyin for a hanzi phrase; '' with pypinyin missing."""
    global _pinyin_failed
    if _pinyin_failed:
        return ""
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError:
        _pinyin_failed = True
        print("pypinyin is not installed — pinyin left empty (pip install pypinyin)")
        return ""
    raw = "".join(lazy_pinyin(hanzi, style=Style.TONE, errors=lambda chunk: chunk))
    raw = raw.replace("／", "/")
    return "".join(
        ch for ch in raw if ch in " '/" or unicodedata.category(ch) in ("Ll", "Lu", "Mn")
    )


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
    handled individually, non-Chinese text is returned unchanged.
    """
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
        out.append(part[: len(part) - len(strip)] + _normalize_single_chinese(strip))
    return "".join(out)


def split_chinese_entries(text):
    """Parse a words.chinese value into its comma-separated entries."""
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
        entries.append(
            {
                "entry_index": index,
                "core": core,
                "pinyin": pinyin,
                "display": part,
            }
        )
    return entries


def _contextual_pinyin(chars):
    """Tone-marked pinyin for each hanzi in a run, read in word context."""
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
    """Split a run-on tone-marked pinyin string ('chéngjì') into syllables."""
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
        if ch not in _PINYIN_INITIALS:
            current += ch
            continue
        if not current:
            current = ch
            continue
        previous = chars[index - 1]
        if ch == "h" and previous in "csz":
            current += ch
            continue
        if ch == "n":
            nxt = chars[index + 1] if index + 1 < len(chars) else ""
            if nxt and nxt not in _PINYIN_INITIALS:
                syllables.append(current)
                current = ch
                continue
        if ch in _PINYIN_CODA:
            current += ch
            continue
        syllables.append(current)
        current = ch
    if current:
        syllables.append(current)
    return [syl[0].lower() + syl[1:] if syl else syl for syl in syllables]


# Unambiguous Zawgyi indicators that never appear in valid Unicode Burmese.
_ZAWGYI_RE = re.compile(
    r"(?:^|[\s(\['\"/,၊။\-])[\u1031\u103b-\u103e]"
    r"|\u1031[\u103b-\u103e]"
    r"|[\u1060-\u1097]"
    r"|\u1039(?:$|[^\u1000-\u1021])"
)


def looks_like_zawgyi(text):
    """True when Myanmar ``text`` is probably Zawgyi-encoded."""
    return bool(_ZAWGYI_RE.search(text or ""))


def like_pattern(value):
    """LIKE pattern wrapping ``value``; % and _ are escaped as literals."""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_clauses(term):
    """(sql, params) matching ``term`` across word fields and char Myanmar glosses.

    Uses LOWER(...) on ASCII-bearing columns so searches are case-insensitive
    on PostgreSQL as well as SQLite.
    """
    chinese_variants = [term]
    converted = _simplified_to_traditional(term)
    if converted != term:
        chinese_variants.append(converted)
    chinese_alts = " OR ".join(["LOWER(chinese) LIKE LOWER(?) ESCAPE '\\'"] * len(chinese_variants))
    clause = (
        "(LOWER(english) LIKE LOWER(?) ESCAPE '\\' OR myanmar LIKE ? ESCAPE '\\' "
        "OR LOWER(category) LIKE LOWER(?) ESCAPE '\\' OR %s "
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
