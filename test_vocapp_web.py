"""Automated tests for the VocApp web backend (vocapp_web.FastAPI app).

The server shares the same SQLite database as the desktop GUI through
``vocapp_core``; these tests boot one uvicorn instance in-process and talk
to it over plain HTTP with urllib (no extra test dependencies).

Run with:
    QT_QPA_PLATFORM=offscreen .env/bin/python -m unittest discover -v
"""
import http.cookiejar
import json
import os
import re
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import vocapp  # noqa: E402  (module-attr DB redirects + test seeds)
from test_vocapp import _TempDbMixin  # noqa: E402  (same redirect pattern)

import uvicorn  # noqa: E402
import vocapp_web  # noqa: E402


class _WebServerMixin(_TempDbMixin):
    """Boot one shared uvicorn server and give each test a cookie jar.

    The DB is redirected per test by ``_TempDbMixin`` (handlers resolve the
    DB path per request through ``vocapp_core``), and the login password is
    read from ``VOCAPP_WEB_PASSWORD`` per request, so a single server class
    can serve every test in the class.
    """

    PASSWORD = "test-pw-vocapp"
    PORT = None
    _server = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Never let the test server's startup hook touch the real database.
        os.environ.setdefault("VOCAPP_WEB_SKIP_INIT_DB", "1")
        cls._cls_tmp = tempfile.TemporaryDirectory()
        cls._cls_db = vocapp.DB_FILE
        vocapp.DB_FILE = os.path.join(cls._cls_tmp.name, "scratch.db")
        vocapp.init_db(backup=False)
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        cls.PORT = probe.getsockname()[1]
        probe.close()
        cls._server = uvicorn.Server(
            uvicorn.Config(vocapp_web.app, host="127.0.0.1", port=cls.PORT,
                           log_level="warning"))
        threading.Thread(target=cls._server.run, daemon=True).start()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", cls.PORT), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("web server did not start in 20 s")

    @classmethod
    def tearDownClass(cls):
        if cls._server is not None:
            cls._server.should_exit = True
        vocapp.DB_FILE = cls._cls_db
        cls._cls_tmp.cleanup()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self._pw_prev = os.environ.get("VOCAPP_WEB_PASSWORD")
        os.environ["VOCAPP_WEB_PASSWORD"] = self.PASSWORD
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def tearDown(self):
        if self._pw_prev is None:
            os.environ.pop("VOCAPP_WEB_PASSWORD", None)
        else:
            os.environ["VOCAPP_WEB_PASSWORD"] = self._pw_prev
        super().tearDown()

    # -- helpers --------------------------------------------------------

    def http(self, method, path, body=None, authed=True, raw=False):
        """(status, data[, content_type]) — JSON decoded unless raw=True."""
        url = "http://127.0.0.1:%d%s" % (self.PORT, path)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        opener = self.opener if authed else urllib.request.build_opener()
        try:
            resp = opener.open(req, timeout=20)
            status, payload, ctype = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            status, payload, ctype = exc.code, exc.read(), exc.headers
        if raw:
            return status, payload, ctype.get("Content-Type", "")
        try:
            return status, json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, payload.decode("utf-8", "replace")

    def fresh_jar(self):
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar))

    def login(self):
        return self.http("POST", "/api/auth/login", {"password": self.PASSWORD})

    def seed_words(self):
        """Three words: one with sound + breakdown chars, one literal '%',
        one without Chinese."""
        conn = sqlite3.connect(vocapp.DB_FILE)
        conn.executemany(
            "INSERT INTO hanzi (hanzi, simplified, pinyin, english, myanmar, "
            "reading_note, source) VALUES (?,?,?,?,?,?,?)",
            [
                ("成", "", "chéng", "completed", "ပြည့်စုံသော", "", "curated"),
                ("績", "绩", "jì", "achievement", "အောင်မြင်မှု", "", "curated"),
            ],
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category, sound, "
            "breakdown_mode) VALUES (?,?,?,?,?,?)",
            ("achievement", "成績 (chéngjì)", "အောင်မြင်မှု", "TOEIC",
             b"ID3-fake-mp3", "auto"),
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category, "
            "breakdown_mode) VALUES (?,?,?,?,?)",
            ("50% off", "半價 (bànjià)", "တစ်ဝက်လျှော့", "TextBook", "auto"),
        )
        conn.execute(
            "INSERT INTO words (english, chinese, myanmar, category) "
            "VALUES (?,?,?,?)",
            ("wolverine", "", "ဝူဗာရင်း", "TextBook"),
        )
        vocapp.rebuild_word_chars(conn)
        conn.commit()
        conn.close()


class TestWebAuth(_WebServerMixin, unittest.TestCase):

    def test_healthz_is_open_and_reports_ok(self):
        status, data = self.http("GET", "/healthz", authed=False)
        self.assertEqual(status, 200)
        self.assertEqual(data.get("status"), "ok")

    def test_static_index_served_without_login(self):
        status, payload, _ctype = self.http("GET", "/", authed=False, raw=True)
        self.assertEqual(status, 200)
        self.assertIn("VocApp", payload.decode("utf-8", "replace"))

    def test_font_file_served_without_login(self):
        status, payload, ctype = self.http(
            "GET",
            "/fonts/Noto_Sans_Myanmar/static/NotoSansMyanmar-Regular.ttf",
            authed=False, raw=True)
        self.assertEqual(status, 200)
        self.assertGreater(len(payload), 10000)

    def test_api_requires_login_without_cookie(self):
        for method, path in (("GET", "/api/stats"), ("POST", "/api/words")):
            with self.subTest(path=path):
                status, _ = self.http(method, path, body={}, authed=False)
                self.assertEqual(status, 401)

    def test_login_rejects_wrong_password(self):
        opener = self.fresh_jar()
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/auth/login" % self.PORT,
            data=json.dumps({"password": "wrong"}).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json"})
        try:
            opener.open(req, timeout=20)
            status = 200
        except urllib.error.HTTPError as exc:
            status = exc.code
        self.assertEqual(status, 401)

    def test_status_endpoint_reports_auth_state(self):
        status, data = self.http("GET", "/api/auth/status", authed=False)
        self.assertEqual(status, 200)
        self.assertTrue(data["auth_required"])
        self.assertFalse(data["authenticated"])
        self.assertEqual(self.login()[0], 200)
        status, data = self.http("GET", "/api/auth/status")
        self.assertEqual(status, 200)
        self.assertTrue(data["authenticated"])

    def test_login_sets_cookie_and_grants_access(self):
        self.assertEqual(self.login()[0], 200)
        self.assertTrue(any(c.name == "vocapp_session" for c in self.jar))
        status, data = self.http("GET", "/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(data.get("total"), 0)

    def test_logout_clears_session_and_blocks_api(self):
        self.assertEqual(self.login()[0], 200)
        status, data = self.http("POST", "/api/auth/logout")
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        status, _ = self.http("GET", "/api/stats")
        self.assertEqual(status, 401)

    def test_login_rate_limit_returns_429(self):
        vocapp_web._clear_login_failures("127.0.0.1")
        try:
            for _ in range(vocapp_web._LOGIN_RATE_LIMIT):
                status, _ = self.http(
                    "POST", "/api/auth/login", {"password": "bad"}, authed=False)
                self.assertEqual(status, 401)
            status, data = self.http(
                "POST", "/api/auth/login", {"password": "bad"}, authed=False)
            self.assertEqual(status, 429)
            self.assertEqual(data["detail"]["code"], "rate_limited")
        finally:
            vocapp_web._clear_login_failures("127.0.0.1")

    def test_security_headers_present(self):
        url = "http://127.0.0.1:%d/healthz" % self.PORT
        with urllib.request.urlopen(url, timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertIn("default-src 'self'", headers.get("content-security-policy", ""))


class TestWebOpenMode(_WebServerMixin, unittest.TestCase):
    """With no password configured (LAN mode) the API stays open."""

    PASSWORD = ""

    def test_open_mode_allows_api_without_login(self):
        status, data = self.http("GET", "/api/stats", authed=False)
        self.assertEqual(status, 200)
        self.assertEqual(data.get("total"), 0)
        status, data = self.http("GET", "/api/auth/status", authed=False)
        self.assertFalse(data["auth_required"])


class TestWebWords(_WebServerMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.seed_words()
        self.assertEqual(self.login()[0], 200)

    def _english_ids(self, data):
        return [w["english"] for w in data["words"]]

    def test_list_words_fields_and_counts(self):
        status, data = self.http("GET", "/api/words")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["filtered"], 3)
        self.assertEqual(len(data["words"]), 3)
        word = data["words"][0]
        self.assertEqual(word["id"], 1)
        self.assertEqual(word["english"], "achievement")
        self.assertEqual(word["chinese"], "成績 (chéngjì)")
        self.assertEqual(word["category"], "TOEIC")
        self.assertEqual(word["myanmar"], "အောင်မြင်မှု")
        self.assertTrue(word["has_sound"])
        self.assertFalse(data["words"][1]["has_sound"])

    def test_search_matches_chinese_and_char_glosses(self):
        # Chinese text match
        status, data = self.http("GET", "/api/words?search=" +
                                 urllib.parse.quote("成績"))
        self.assertEqual(status, 200)
        self.assertEqual(self._english_ids(data), ["achievement"])
        # Per-character Myanmar gloss finds the word (mirrors GUI search)
        status, data = self.http("GET", "/api/words?search=" +
                                 urllib.parse.quote("ပြည့်စုံသော"))
        self.assertEqual(self._english_ids(data), ["achievement"])
        # Literal '%' must not act as a wildcard
        status, data = self.http("GET", "/api/words?search=50%25")
        self.assertEqual(self._english_ids(data), ["50% off"])

    def test_category_filter_and_sort(self):
        status, data = self.http("GET", "/api/words?category=TextBook")
        self.assertEqual(data["filtered"], 2)
        self.assertEqual(sorted(self._english_ids(data)),
                         ["50% off", "wolverine"])
        status, data = self.http(
            "GET", "/api/words?sort=english&order=desc")
        self.assertEqual(self._english_ids(data)[0], "wolverine")

    def test_pagination_limit_offset(self):
        status, data = self.http("GET", "/api/words?sort=id&limit=1&offset=1")
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["filtered"], 3)
        self.assertEqual(self._english_ids(data), ["50% off"])

    def test_stats_and_categories(self):
        status, data = self.http("GET", "/api/stats")
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["with_sound"], 1)
        cats = {c["name"]: c["count"] for c in data["categories"]}
        self.assertEqual(cats["TOEIC"], 1)
        self.assertEqual(cats["TextBook"], 2)
        status, data = self.http("GET", "/api/categories")
        self.assertEqual(status, 200)
        self.assertIn("TOEIC", data["categories"])
        self.assertIn("TextBook", data["categories"])

    def test_create_word_validation(self):
        # Missing Myanmar -> 400
        status, data = self.http("POST", "/api/words",
                                 {"english": "solo"})
        self.assertEqual(status, 400)
        self.assertEqual(data["detail"]["code"], "missing_field")
        # Zawgyi Myanmar -> 400
        status, data = self.http(
            "POST", "/api/words",
            {"english": "bad", "myanmar": "\u1031\u1000\u102c\u1004\u1039\u1038"})
        self.assertEqual(status, 400)
        self.assertEqual(data["detail"]["code"], "zawgyi")

    def test_create_word_normalizes_and_breaks_down(self):
        status, data = self.http(
            "POST", "/api/words",
            {"english": "sticker", "myanmar": "ကပ်စတစ်",
             "chinese": "貼紙", "category": "TextBook"})
        self.assertEqual(status, 201)
        word_id = data["id"]
        status, data = self.http("GET", "/api/words/%d" % word_id)
        self.assertEqual(status, 200)
        # Chinese stored as Traditional (pinyin)
        self.assertIn("貼紙", data["chinese"])
        self.assertIn("(", data["chinese"])
        # word_chars snapshot exists for the new word
        with vocapp.db_session() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM word_chars WHERE word_id=?", (word_id,)
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_create_word_defaults_category(self):
        status, data = self.http(
            "POST", "/api/words", {"english": "bare", "myanmar": "ဘီးယား"})
        self.assertEqual(status, 201)
        status, data = self.http("GET", "/api/words/%d" % data["id"])
        self.assertEqual(data["category"], "TOEIC")

    def test_update_word(self):
        status, data = self.http(
            "PUT", "/api/words/1",
            {"english": "achievement", "myanmar": "အောင်မြင်မှုကြီး",
             "chinese": "成績 (chéngjì)", "category": "TextBook"})
        self.assertEqual(status, 200)
        status, data = self.http("GET", "/api/words/1")
        self.assertEqual(data["myanmar"], "အောင်မြင်မှုကြီး")
        self.assertEqual(data["category"], "TextBook")
        self.assertTrue(data["has_sound"])

    def test_update_word_clears_stale_sound_when_english_changes(self):
        status, _ = self.http(
            "PUT", "/api/words/1",
            {"english": "accomplishment", "myanmar": "အောင်မြင်မှု",
             "chinese": "成績 (chéngjì)", "category": "TOEIC"})
        self.assertEqual(status, 200)
        status, data = self.http("GET", "/api/words/1")
        self.assertEqual(data["english"], "accomplishment")
        self.assertFalse(data["has_sound"])

    def test_oversized_payload_rejected_with_422(self):
        status, _ = self.http(
            "POST", "/api/words",
            {"english": "a" * 500, "myanmar": "မြန်မာ"})
        self.assertEqual(status, 422)

    def test_update_missing_word_is_404(self):
        status, _ = self.http(
            "PUT", "/api/words/999",
            {"english": "x", "myanmar": "x"})
        self.assertEqual(status, 404)

    def test_delete_word_cascades_breakdown_rows(self):
        status, _ = self.http("DELETE", "/api/words/1")
        self.assertEqual(status, 200)
        status, _ = self.http("GET", "/api/words/1")
        self.assertEqual(status, 404)
        with vocapp.db_session() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM word_chars WHERE word_id=1"
            ).fetchone()[0]
        self.assertEqual(count, 0)
        status, data = self.http("GET", "/api/stats")
        self.assertEqual(data["total"], 2)

    def test_word_audio_stored_and_missing(self):
        status, payload, ctype = self.http(
            "GET", "/api/words/1/audio", raw=True)
        self.assertEqual(status, 200)
        self.assertTrue(payload.startswith(b"ID3"))
        self.assertEqual(ctype, "audio/mpeg")
        status, _, _ = self.http("GET", "/api/words/2/audio", raw=True)
        self.assertEqual(status, 404)

    def test_add_chinese_to_word(self):
        status, data = self.http(
            "POST", "/api/words/3/chinese", {"chinese": "金剛狼 (Jīngāngláng)"})
        self.assertEqual(status, 200)
        status, data = self.http("GET", "/api/words/3/breakdown")
        self.assertEqual(status, 200)
        # Unknown chars stay whole (mirrors the GUI split rule)
        self.assertEqual(len(data["rows"]), 1)
        self.assertEqual(data["rows"][0]["hanzi"], "金剛狼")

    def test_quiz_random_and_category(self):
        status, data = self.http("GET", "/api/quiz")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 3)
        self.assertEqual(len(data["words"]), 3)
        word = data["words"][0]
        for field in ("id", "english", "category", "myanmar", "chinese",
                      "has_sound"):
            self.assertIn(field, word)
        status, data = self.http("GET", "/api/quiz?category=TOEIC")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["words"][0]["english"], "achievement")
        status, data = self.http("GET", "/api/quiz?limit=2")
        self.assertEqual(len(data["words"]), 2)


class TestWebBreakdown(_WebServerMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.seed_words()
        self.assertEqual(self.login()[0], 200)

    def test_breakdown_view(self):
        status, data = self.http("GET", "/api/words/1/breakdown")
        self.assertEqual(status, 200)
        self.assertEqual(data["chinese"], "成績 (chéngjì)")
        self.assertEqual(data["word_myanmar"], "အောင်မြင်မှု")
        self.assertEqual(data["mode"], "auto")
        self.assertEqual(len(data["entries"]), 1)
        self.assertEqual(data["entries"][0]["core"], "成績")
        self.assertEqual([r["hanzi"] for r in data["rows"]], ["成", "績"])
        self.assertEqual([r["myanmar"] for r in data["rows"]],
                         ["ပြည့်စုံသော", "အောင်မြင်မှု"])
        self.assertEqual(data["sources"].get("成"), "curated")
        self.assertEqual(data["simplified"].get("績"), "绩")

    def test_breakdown_missing_chinese_is_404(self):
        status, _ = self.http("GET", "/api/words/3/breakdown")
        self.assertEqual(status, 404)

    def test_breakdown_mode_toggle_whole(self):
        status, data = self.http(
            "POST", "/api/words/1/breakdown_mode", {"mode": "whole"})
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "whole")
        status, data = self.http("GET", "/api/words/1/breakdown")
        self.assertEqual(len(data["rows"]), 1)
        self.assertEqual(data["rows"][0]["hanzi"], "成績")
        # back to auto
        status, data = self.http(
            "POST", "/api/words/1/breakdown_mode", {"mode": "auto"})
        self.assertEqual(status, 200)
        status, data = self.http("GET", "/api/words/1/breakdown")
        self.assertEqual(len(data["rows"]), 2)
        status, _ = self.http(
            "POST", "/api/words/1/breakdown_mode", {"mode": "bogus"})
        self.assertEqual(status, 400)

    def test_curate_char_gloss_updates_hanzi_and_snapshots(self):
        status, data = self.http(
            "POST", "/api/hanzi/%s/gloss" % urllib.parse.quote("成"),
            {"myanmar": "ပြီးစီးသော"})
        self.assertEqual(status, 200)
        self.assertTrue(data["persisted"])
        self.assertEqual(data["source"], "curated")
        with vocapp.db_session() as conn:
            hanzi_mm = conn.execute(
                "SELECT myanmar, source FROM hanzi WHERE hanzi='成'"
            ).fetchone()
            snap = conn.execute(
                "SELECT myanmar FROM word_chars WHERE word_id=1 AND hanzi='成'"
            ).fetchone()
        self.assertEqual(hanzi_mm[0], "ပြီးစီးသော")
        self.assertEqual(hanzi_mm[1], "curated")
        self.assertEqual(snap[0], "ပြီးစီးသော")

    def test_curate_char_gloss_rejects_non_hanzi_input(self):
        for bad in ("AB", "a", "%20"):
            status, data = self.http(
                "POST", "/api/hanzi/%s/gloss" % urllib.parse.quote(bad),
                {"myanmar": "စမ်း"})
            self.assertEqual(status, 400, bad)
            self.assertEqual(data["detail"]["code"], "invalid_char")

    def test_breakdown_only_returns_relevant_hanzi_meta(self):
        with vocapp.db_session() as conn:
            conn.execute(
                "INSERT INTO hanzi (hanzi, pinyin, source) VALUES (?,?,?)",
                ("貓", "māo", "curated"))
            conn.commit()
        status, data = self.http("GET", "/api/words/1/breakdown")
        self.assertEqual(status, 200)
        self.assertNotIn("貓", data["sources"])
        self.assertNotIn("貓", data["simplified"])

    def test_database_error_maps_to_503_offline(self):
        with mock.patch.object(
                vocapp_web, "load_word_breakdown",
                side_effect=vocapp_web.DatabaseError("server died")):
            status, data = self.http("GET", "/api/words/1/breakdown")
        self.assertEqual(status, 503)
        self.assertEqual(data["detail"]["code"], "offline")

    def test_tombstone_on_unknown_char_is_not_persisted(self):
        # '-' means "explicitly no gloss"; unknown chars have nothing to block
        status, data = self.http(
            "POST", "/api/hanzi/%s/gloss" % urllib.parse.quote("狼"),
            {"myanmar": "-"})
        self.assertEqual(status, 200)
        self.assertFalse(data["persisted"])

    def test_zawgyi_gloss_rejected(self):
        status, data = self.http(
            "POST", "/api/hanzi/%s/gloss" % urllib.parse.quote("成"),
            {"myanmar": "\u1031\u1000\u102c\u1004\u1039\u1038"})
        self.assertEqual(status, 400)
        self.assertEqual(data["detail"]["code"], "zawgyi")


class TestWebDictionaryLookup(_WebServerMixin, unittest.TestCase):

    def _create_fake_ornagai(self):
        path = os.path.join(self._tmpdir.name, "ornagai.db")
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE entries (id INTEGER PRIMARY KEY, headword TEXT, "
            "headword_lc TEXT)")
        conn.execute(
            "CREATE TABLE senses (entry_id INTEGER, sense_no INTEGER, "
            "pos TEXT, definition_my TEXT)")
        conn.executemany(
            "INSERT INTO entries VALUES (?,?,?)",
            [(1, "apple", "apple")])
        conn.executemany(
            "INSERT INTO senses VALUES (?,?,?,?)",
            [(1, 1, "n", "ပန်းသီး။")])
        conn.commit()
        conn.close()
        vocapp.ORNAGAI_DB = path

    def setUp(self):
        super().setUp()
        self._create_fake_ornagai()
        self.assertEqual(self.login()[0], 200)

    def test_dictionary_search(self):
        status, data = self.http("GET", "/api/dictionary?q=apple")
        self.assertEqual(status, 200)
        self.assertEqual(data["results"],
                         [{"headword": "apple", "definition": "ပန်းသီး"}])
        status, data = self.http("GET", "/api/dictionary?q=missing")
        self.assertEqual(data["results"], [])

    def test_lookup_endpoint_autofills_both_languages(self):
        with mock.patch.object(vocapp_web, "lookup_myanmar_detailed",
                               return_value=("ပန်းသီး", "offline")), \
             mock.patch.object(vocapp_web, "lookup_chinese",
                               return_value="苹果 (píngguǒ)"):
            status, data = self.http("POST", "/api/lookup",
                                     {"english": "apple"})
        self.assertEqual(status, 200)
        self.assertEqual(data["myanmar"], "ပန်းသီး")
        self.assertEqual(data["myanmar_source"], "offline")
        # Simplified input is normalized to Traditional + pinyin
        self.assertIn("蘋果", data["chinese"])

    def test_lookup_requires_term(self):
        status, _ = self.http("POST", "/api/lookup", {"english": "  "})
        self.assertEqual(status, 400)


class TestWebOfflineFallback(_WebServerMixin, unittest.TestCase):
    """VOCAPP_DATABASE_URL set but the home server is unreachable.

    Reads keep working from the local SQLite fallback copy; every write
    endpoint answers 503 with an offline explanation.
    """

    def _enter_fallback(self):
        vocapp.DATABASE_URL = "postgresql://vocapp:vocapp@127.0.0.1:1/vocapp"
        vocapp.init_db(backup=False)
        backend = vocapp_web.current_backend()
        self.assertEqual(backend["mode"], "sqlite")
        self.assertTrue(backend["read_only"])

    def _leave_fallback(self):
        vocapp.DATABASE_URL = None
        vocapp.init_db(backup=False)
        self.assertFalse(vocapp_web.db_read_only())

    def setUp(self):
        super().setUp()
        self._enter_fallback()
        self.assertEqual(self.login()[0], 200)

    def tearDown(self):
        self._leave_fallback()
        super().tearDown()

    def test_healthz_reports_read_only_fallback(self):
        status, data = self.http("GET", "/healthz", authed=False)
        self.assertEqual(status, 200)
        self.assertEqual(data["db"], "sqlite")
        self.assertTrue(data["db_read_only"])

    def test_reads_still_work(self):
        status, data = self.http("GET", "/api/words")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 0)
        status, data = self.http("GET", "/api/categories")
        self.assertEqual(status, 200)
        status, data = self.http("GET", "/api/quiz")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 0)

    def test_writes_answer_503_offline(self):
        hanzi_path = "/api/hanzi/%s/gloss" % urllib.parse.quote("成")
        checks = (
            ("POST", "/api/words",
             {"english": "apple", "myanmar": "ပန်းသီး"}),
            ("PUT", "/api/words/1",
             {"english": "apple", "myanmar": "ပန်းသီး"}),
            ("DELETE", "/api/words/1", None),
            ("POST", "/api/words/1/chinese", {"chinese": "蘋果 (píngguǒ)"}),
            ("POST", "/api/words/1/breakdown_mode", {"mode": "whole"}),
            ("POST", hanzi_path, {"myanmar": "ပြည့်စုံသော"}),
        )
        for method, path, body in checks:
            with self.subTest(path=path):
                status, data = self.http(method, path, body=body or {})
                self.assertEqual(status, 503)
                self.assertEqual(data["detail"]["code"], "offline")

    def test_audio_fetch_store_is_offline_but_stored_audio_serves(self):
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            conn.execute(
                "INSERT INTO words (english, chinese, myanmar, category) "
                "VALUES (?,?,?,?)", ("noaudio", "", "အသံမရှိ", "TOEIC"))
            conn.commit()
        finally:
            conn.close()
        # A word without stored audio: fetching+storing needs a writable
        # backend, so the request answers 503 instead.
        status, _ = self.http("GET", "/api/words/1/audio?fetch=1")
        self.assertEqual(status, 503)
        # Serving previously stored audio is a read — allowed offline.
        conn = sqlite3.connect(vocapp.DB_FILE)
        try:
            conn.execute("UPDATE words SET sound=? WHERE id=1", (b"ID3-fake",))
            conn.commit()
        finally:
            conn.close()
        status, payload, ctype = self.http(
            "GET", "/api/words/1/audio", raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "audio/mpeg")
        self.assertEqual(payload, b"ID3-fake")


class TestFrontendStructure(unittest.TestCase):
    """Structural invariants of the no-build vanilla frontend (web_static).

    The frontend ships as ES modules with zero build tooling, so wiring
    mistakes (an id referenced in JS but missing from the HTML) are the
    main regression risk — asserted here, file-level, no browser needed.
    """

    WEB_STATIC = os.path.join(os.path.dirname(__file__), "web_static")

    def _read(self, *parts):
        with open(os.path.join(self.WEB_STATIC, *parts),
                  encoding="utf-8") as handle:
            return handle.read()

    def test_frontend_is_split_into_es_modules(self):
        html = self._read("index.html")
        self.assertIn('type="module"', html)
        self.assertIn('src="/js/app.js"', html)
        for name in ("api.js", "ui.js", "state.js", "editor.js",
                     "list.js", "quiz.js", "breakdown.js", "app.js"):
            with self.subTest(module=name):
                self._read("js", name)
        self.assertFalse(
            os.path.exists(os.path.join(self.WEB_STATIC, "app.js")),
            "the old flat app.js should be gone")

    def test_every_js_referenced_id_exists_in_html(self):
        html = self._read("index.html")
        html_ids = set(re.findall(r'id="([^"]+)"', html))
        js_dir = os.path.join(self.WEB_STATIC, "js")
        if not os.path.isdir(js_dir):
            self.fail("web_static/js/ missing — frontend not split into modules")
        referenced = set()
        for name in sorted(os.listdir(js_dir)):
            source = self._read("js", name)
            referenced |= set(re.findall(r'\$\("([^"]+)"\)', source))
            referenced |= set(re.findall(r'getElementById\("([^"]+)"\)', source))
        missing = referenced - html_ids
        self.assertEqual(
            missing, set(),
            "JS references ids that are missing from index.html: %s"
            % sorted(missing))

    def test_offline_banner_is_wired(self):
        html = self._read("index.html")
        self.assertIn('id="offlineBanner"', html)
        self.assertIn('id="btnRetryConnect"', html)
        css = self._read("styles.css")
        self.assertIn(".offline-banner", css)

    def test_quiz_flashcard_and_timer_controls_exist(self):
        html = self._read("index.html")
        for marker in ('id="quizProgress"', 'id="quizTimer"',
                       'id="quizCard"', 'id="quizAnswer"',
                       'id="quizReveal"', 'id="quizNext"',
                       'id="quizTimerSelect"', 'id="quizSummary"'):
            with self.subTest(marker=marker):
                self.assertIn(marker, html)
        # Durations: 5 / 10 (default) / 15 / off.
        self.assertIn('<option value="5"', html)
        self.assertIn('<option value="15"', html)
        self.assertIn('<option value="0"', html)
        quiz_js = self._read("js", "quiz.js")
        self.assertIn("setInterval", quiz_js)   # the countdown loop
        self.assertIn("revealAnswer", quiz_js)

    def test_mobile_touch_targets(self):
        css = self._read("styles.css")
        self.assertIn("min-height: 44px", css)
        # iOS zooms the viewport when focusing inputs below 16px.
        self.assertIn("font-size: 16px", css)

    def test_hidden_attribute_overrides_explicit_display(self):
        # Flex/block containers like .overlay, .login-wrap, .offline-banner
        # and .quiz-card use the HTML `hidden` attribute; without an explicit
        # `[hidden]` rule, author `display: flex` overrides the UA stylesheet
        # and leaves the breakdown modal stuck open on load.
        css = self._read("styles.css")
        self.assertRegex(css, r"\[hidden\]\s*\{\s*display:\s*none\s*!important;")


if __name__ == "__main__":
    unittest.main()
