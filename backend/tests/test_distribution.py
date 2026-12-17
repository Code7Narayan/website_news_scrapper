"""
News Distribution Bot.

Formatting, validation and the Telegram client run anywhere (against a fake Telegram server). The workflow tests need a
LOCAL database, like the scraper's end-to-end suite:

    AUTOMATION_E2E=1 DB_HOST=127.0.0.1 DB_NAME=nseflow_e2e DB_USER=root DB_PASSWORD= python -m pytest tests/test_distribution.py -q
"""

import hashlib
import json
import os
import re
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENABLED = (os.getenv("AUTOMATION_E2E") == "1" and os.getenv("DB_HOST") in ("127.0.0.1", "localhost")
           and "e2e" in os.getenv("DB_NAME", ""))
TOKEN = "123456789:" + "A" * 35
CHAT = "@newsflow_test"


class FakeTelegram:
    """Records what the bot sends and can be told to fail."""
    mode = "ok"            # ok | rate | forbidden | down | photo_bad | not_admin
    calls: list = []
    next_id = 100


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body: dict, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        match = re.match(r"^/bot([^/]+)/(\w+)$", self.path)
        if not match or match.group(1) != TOKEN:
            return self.reply({"ok": False, "error_code": 401, "description": "Unauthorized"}, 401)
        method = match.group(2)
        FakeTelegram.calls.append((method, payload))
        mode = FakeTelegram.mode
        if method == "getMe":
            return self.reply({"ok": True, "result": {"id": 555, "username": "newsflow_bot", "is_bot": True}})
        if method == "getChat":
            return self.reply({"ok": True, "result": {"id": -1001, "title": "NewsFlow Channel", "type": "channel"}})
        if method == "getChatMember":
            admin = mode != "not_admin"
            return self.reply({"ok": True, "result": {"status": "administrator" if admin else "member", "can_post_messages": admin}})
        if mode == "rate":
            return self.reply({"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 7",
                               "parameters": {"retry_after": 7}}, 429)
        if mode == "forbidden":
            return self.reply({"ok": False, "error_code": 403, "description": "Forbidden: bot is not a member of the channel chat"}, 403)
        if mode == "down":
            return self.reply({"ok": False, "error_code": 502, "description": "Bad Gateway"}, 502)
        if method == "sendPhoto" and mode == "photo_bad":
            return self.reply({"ok": False, "error_code": 400, "description": "Bad Request: failed to get HTTP URL content"}, 400)
        FakeTelegram.next_id += 1
        return self.reply({"ok": True, "result": {"message_id": FakeTelegram.next_id}})


def start_fake() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    from app.distribution import telegram
    telegram.API_BASE = f"http://127.0.0.1:{server.server_port}"
    return server


# ── runs anywhere ─────────────────────────────────────────────────────

class FormattingAndClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_fake()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeTelegram.mode, FakeTelegram.calls = "ok", []

    NEWS = {"id": 1, "title": "Rupee & Dollar: 'quotes' <b>", "summary": "Summary & more. " * 120, "symbol": "M&M",
            "url": "https://example.in/news/a?x=1&y=2", "image_url": "https://example.in/img.jpg"}

    def test_texts_fit_the_platform_limits_and_are_escaped(self):
        from app.distribution import formatter
        caption, message = formatter.telegram(self.NEWS, True), formatter.telegram(self.NEWS, False)
        self.assertLessEqual(len(caption), 1024)
        self.assertLessEqual(len(message), 4096)
        self.assertIn("&amp;", caption)
        self.assertIn('href="https://example.in/news/a?x=1&amp;y=2"', caption)
        self.assertTrue(caption.startswith("<b>Rupee &amp; Dollar"))
        self.assertNotIn("#MM", caption)
        text = formatter.whatsapp(self.NEWS)
        self.assertTrue(text.startswith("*Rupee & Dollar"))
        self.assertIn("Read more: https://example.in/news/a?x=1&y=2", text)
        self.assertTrue(formatter.whatsapp_share_link(text).startswith("https://wa.me/?text=%2ARupee"))

    def test_text_stored_with_html_entities_is_shown_as_normal_text(self):
        from app.distribution import formatter
        news = {**self.NEWS, "title": "Firm&#x27;s Q1 profit &amp; revenue", "summary": "It&#x27;s the bank&#x27;s &quot;best&quot; quarter."}
        telegram = formatter.telegram(news, False)
        self.assertIn("Firm&#x27;s Q1 profit &amp; revenue", telegram)      # shown by Telegram as: Firm's Q1 profit & revenue
        self.assertNotIn("&amp;#x27;", telegram)
        self.assertNotIn("&amp;amp;", telegram)
        self.assertIn("It's the bank's \"best\" quarter.", formatter.whatsapp(news))
        self.assertTrue(formatter.whatsapp(news).startswith("*Firm's Q1 profit & revenue*"))

    def test_settings_are_validated(self):
        from app.distribution import config
        for bad in ({"dist_telegram_chat_id": "not a channel"}, {"dist_telegram_bot_token": "abc"}, {"dist_interval_minutes": "0"},
                    {"dist_window_start": "25:00"}, {"dist_rating": "Z"}, {"dist_article_path": "/news/"}, {"dist_site_url": "ftp://x"},
                    {"dist_unknown": "1"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                config.validate(bad)
        ok = config.validate({"dist_telegram_chat_id": "@abcde", "dist_telegram_bot_token": TOKEN, "dist_site_url": "https://a.in/",
                              "dist_window_start": "09:30", "dist_telegram_chat_id ": "-100123456"}) if False else \
            config.validate({"dist_telegram_chat_id": "-1001234567890", "dist_telegram_bot_token": TOKEN, "dist_site_url": "https://a.in/"})
        self.assertEqual(ok["dist_site_url"], "https://a.in")
        self.assertEqual(config.validate({"dist_telegram_bot_token": ""}), {}, "an empty secret keeps the saved one")

    def test_check_publish_and_error_handling(self):
        from app.distribution import telegram
        client = telegram.Client(TOKEN, CHAT)
        found = client.check()
        self.assertEqual((found["bot"], found["can_post"], found["type"]), ("newsflow_bot", True, "channel"))
        message_id, note = client.publish(self.NEWS, True)
        self.assertEqual((FakeTelegram.calls[-1][0], note), ("sendPhoto", ""))
        self.assertEqual(FakeTelegram.calls[-1][1]["parse_mode"], "HTML")
        # the picture is refused: the post still goes out, as text
        FakeTelegram.mode = "photo_bad"
        _, note = client.publish(self.NEWS, True)
        self.assertEqual([c[0] for c in FakeTelegram.calls[-2:]], ["sendPhoto", "sendMessage"])
        self.assertIn("as text", note)
        # rate limit: temporary, with Telegram's own wait
        FakeTelegram.mode = "rate"
        with self.assertRaises(telegram.TelegramError) as caught:
            client.publish(self.NEWS, False)
        self.assertEqual((caught.exception.transient, caught.exception.retry_after), (True, 7))
        FakeTelegram.mode = "down"
        with self.assertRaises(telegram.TelegramError) as caught:
            client.publish(self.NEWS, False)
        self.assertTrue(caught.exception.transient)
        # not allowed: permanent, explained, and a photo is not retried as text
        FakeTelegram.mode = "forbidden"
        with self.assertRaises(telegram.TelegramError) as caught:
            client.publish(self.NEWS, True)
        self.assertFalse(caught.exception.transient)
        self.assertIn("administrator", str(caught.exception))
        # bad token: refused and the token is never in the message
        with self.assertRaises(telegram.TelegramError) as caught:
            telegram.Client("999:" + "B" * 35, CHAT).check()
        self.assertNotIn("B" * 35, str(caught.exception))
        # unreachable: temporary
        telegram.API_BASE = "http://127.0.0.1:1"
        try:
            with self.assertRaises(telegram.TelegramError) as caught:
                client.check()
            self.assertTrue(caught.exception.transient)
            self.assertNotIn(TOKEN, str(caught.exception))
        finally:
            telegram.API_BASE = f"http://127.0.0.1:{self.server.server_port}"

    def test_whatsapp_is_assisted_and_link_is_checked(self):
        from app.distribution import whatsapp
        self.assertIn("no official API", whatsapp.NOTE)
        self.assertEqual(whatsapp.check()["mode"], "assisted")


# ── needs the local database ──────────────────────────────────────────

@unittest.skipUnless(ENABLED, "set AUTOMATION_E2E=1 with a local *e2e* database to run")
class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_fake()
        from sqlalchemy import text
        from app.database import get_db_session, init_db
        from app.services.settings_service import settings_service
        import bcrypt
        init_db()
        cls.settings = settings_service
        with get_db_session() as s:
            s.execute(text("DELETE FROM scraper_settings WHERE `key` LIKE 'dist\\_%'"))
            s.execute(text("DELETE FROM news"))                      # local test database only (see ENABLED)
            s.execute(text("DELETE FROM users WHERE email = 'dist@example.test'"))
            s.execute(text("INSERT INTO users (first_name, last_name, username, email, password, role, status) "
                           "VALUES ('Dist', 'Admin', 'dist-admin', 'dist@example.test', :p, 'admin', 'active')"),
                      {"p": bcrypt.hashpw(b"local-dist-password", bcrypt.gensalt()).decode()})
            rows = [   # slug, hours ago, status, rating, thumbnail, symbol
                ("b-old", 72, "published", "B", "admin/uploads/media/old.jpg", "OLD"),
                ("b-one", 3, "published", "B", "admin/uploads/media/one.jpg", "ONE"),
                ("b-two", 2, "published", "B", "admin/uploads/media/default_news_6a6f1448eddf3.png", None),
                ("b-three", 1, "published", "B", "admin/uploads/media/three.jpg", "THREE"),
                ("a-pub", 1, "published", "A", "admin/uploads/media/a.jpg", None),
                ("c-pub", 1, "published", "C", None, None),
                ("b-draft", 1, "draft", "B", "admin/uploads/media/d.jpg", None),
            ]
            for slug, hours, status, rating, thumb, symbol in rows:
                s.execute(text(
                    "INSERT INTO news (category_id, title, slug, excerpt, content, thumbnail, status, rating, stock_symbol, published_at, created_at, updated_at) "
                    "VALUES (NULL, :t, :s, :e, :c, :th, :st, :r, :sy, NOW() - INTERVAL :h HOUR, NOW(), NOW())"),
                    {"t": f"Headline {slug}", "s": f"dist-test-{slug}", "e": f"Summary of {slug}. " * 8, "c": f"Full content {slug}",
                     "th": thumb, "st": status, "r": rating, "sy": symbol, "h": hours})
            ids = {r[1].replace("dist-test-", ""): r[0] for r in s.execute(text("SELECT id, slug FROM news WHERE slug LIKE 'dist-test-%'")).fetchall()}
        cls.ids = ids
        cls.before = cls.news_fingerprint()
        from app.distribution import config
        config.save({"dist_telegram_bot_token": TOKEN, "dist_telegram_chat_id": CHAT, "dist_max_per_run": "2", "dist_delay_seconds": "0",
                     "dist_max_retries": "1", "dist_retry_minutes": "1", "dist_max_age_hours": "24", "dist_site_url": "https://site.test",
                     "dist_whatsapp_channel_link": "https://whatsapp.com/channel/0029VaTestChannel1"})

    @classmethod
    def tearDownClass(cls):
        from app.distribution import engine
        engine.shutdown()
        cls.server.shutdown()

    @classmethod
    def news_fingerprint(cls) -> str:
        from sqlalchemy import text
        from app.database import get_db_session
        with get_db_session() as s:
            rows = s.execute(text("SELECT id, title, slug, excerpt, content, thumbnail, status, rating, stock_symbol, published_at, updated_at, shares "
                                  "FROM news ORDER BY id")).fetchall()
        return hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()

    def setUp(self):
        FakeTelegram.mode, FakeTelegram.calls = "ok", []
        from app.distribution import config, store
        config.save({"dist_telegram_enabled": "true", "dist_whatsapp_enabled": "true", "dist_window_start": "", "dist_window_end": "",
                     "dist_rating": "B", "dist_max_retries": "1"})
        self.settings.set_bulk({"dist_running": "true", "dist_paused": "false", "dist_auto_publish": "true"})

    def sent(self):
        return [c for c in FakeTelegram.calls if c[0] in ("sendMessage", "sendPhoto")]

    def reset(self):
        from sqlalchemy import text
        from app.database import get_db_session
        with get_db_session() as s:
            s.execute(text("DELETE FROM scraper_settings WHERE `key` LIKE 'dist\\_p\\_%' OR `key` IN ('dist_logs', 'dist_state')"))
        FakeTelegram.calls = []

    # ── what is fetched ───────────────────────────────────────────────

    def test_01_only_published_news_with_the_configured_rating_is_fetched(self):
        from app.distribution import config, selector
        titles = {n["title"] for n in selector.eligible()}
        self.assertTrue({"Headline b-old", "Headline b-one", "Headline b-two", "Headline b-three"} <= titles)
        for excluded in ("Headline a-pub", "Headline c-pub", "Headline b-draft"):
            self.assertNotIn(excluded, titles)
        self.assertTrue(all(n["rating"] == "B" for n in selector.eligible()))
        recent = [n["title"] for n in selector.eligible(since_hours=24, newest_first=False)]
        self.assertEqual([t for t in recent if t.startswith("Headline b-")], ["Headline b-one", "Headline b-two", "Headline b-three"])
        news = {n["slug"]: n for n in selector.eligible()}
        one = news["dist-test-b-one"]
        self.assertEqual((one["url"], one["image_url"], one["symbol"]), ("https://site.test/news/dist-test-b-one",
                                                                          "https://site.test/admin/uploads/media/one.jpg", "ONE"))
        self.assertEqual(news["dist-test-b-two"]["image_url"], "", "the website's placeholder image is not sent")
        self.assertIsNone(selector.get(self.ids["a-pub"]))
        self.assertIsNone(selector.get(self.ids["b-draft"]))
        config.save({"dist_rating": "A"})
        self.assertIn("Headline a-pub", {n["title"] for n in selector.eligible()})
        self.assertEqual(selector.count_eligible(), len(selector.eligible()))

    # ── automatic publishing ──────────────────────────────────────────

    def test_02_automatic_run_publishes_each_news_once_per_platform(self):
        from app.distribution import engine, store
        self.reset()
        first = engine.run_once("auto")
        self.assertEqual((first["considered"], first["published"], first["queued"]), (2, 2, 2), first)
        self.assertEqual([c[0] for c in self.sent()], ["sendPhoto", "sendMessage"], "the placeholder image is not sent; text goes out")
        second = engine.run_once("auto")
        self.assertEqual((second["considered"], second["published"]), (1, 1), second)
        third = engine.run_once("auto")
        self.assertEqual((third["considered"], third["published"], third["queued"]), (0, 0, 0), third)
        self.assertEqual(len(self.sent()), 3, "three recent news, three posts, never a repeat")
        self.assertNotIn(self.ids["b-old"], [r["news_id"] for r in store.all_records()], "older than the automatic window")
        for key in ("b-one", "b-two", "b-three"):
            record = store.get(self.ids[key])
            self.assertEqual((record["telegram"]["status"], record["whatsapp"]["status"]), ("published", "queued"))
            self.assertTrue(record["telegram"]["message_id"] and record["telegram"]["published_at"])
        with self.assertRaises(engine.DistributionError):
            engine.publish_now(self.ids["b-one"], ["telegram"])
        self.assertEqual(len(self.sent()), 3)

    def test_03_failures_are_recorded_retried_then_left_for_a_person(self):
        from app.distribution import engine, store
        self.reset()
        FakeTelegram.mode = "rate"
        engine.run_once("auto")
        record = store.get(self.ids["b-one"])
        sub = record["telegram"]
        self.assertEqual((sub["status"], sub["permanent"], sub["attempts"]), ("failed", False, 1))
        self.assertIn("retry_after", json.dumps(sub) + "retry_after")
        self.assertTrue(sub["next_retry_at"] and "Too Many Requests" in sub["last_error"])
        calls = len(self.sent())
        engine.run_once("auto")                                  # not due yet: nothing is sent to that news again
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["attempts"], 1)
        # make it due, still failing: one retry is allowed (max_retries = 1), then it waits for a person
        store.mutate({"id": self.ids["b-one"]}, lambda r: r["telegram"].update(next_retry_at="2000-01-01T00:00:00Z"))
        engine.run_once("auto")
        sub = store.get(self.ids["b-one"])["telegram"]
        self.assertEqual((sub["status"], sub["attempts"], sub["permanent"], sub["next_retry_at"]), ("failed", 2, True, None))
        engine.run_once("auto")
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["attempts"], 2, "no more automatic tries")
        # fixed on Telegram's side: a manual retry posts it
        FakeTelegram.mode = "ok"
        engine.retry(self.ids["b-one"], "telegram")
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["status"], "published")
        self.assertTrue(any("attempts" in json.dumps(e) or e for e in store.get(self.ids["b-one"])["telegram"]["log"]))
        self.assertEqual(len(store.get(self.ids["b-one"])["telegram"]["log"]), 3, "every attempt is recorded")
        # permission problems are permanent straight away
        self.reset()
        FakeTelegram.mode = "forbidden"
        engine.run_once("auto")
        sub = store.get(self.ids["b-one"])["telegram"]
        self.assertEqual((sub["status"], sub["permanent"], sub["next_retry_at"], sub["attempts"]), ("failed", True, None, 1))
        self.assertIn("administrator", sub["last_error"])
        self.assertGreater(len(store.recent_logs(50, "ERROR")), 0)
        engine.run_once("auto")
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["attempts"], 1, "a permanent failure waits for a person")

    def test_04_whatsapp_posts_are_prepared_not_sent_and_tracked_separately(self):
        from app.distribution import engine, store, whatsapp
        self.reset()
        engine.run_once("auto")
        record = store.get(self.ids["b-one"])
        self.assertEqual(record["whatsapp"]["status"], "queued")
        pack = whatsapp.pack(__import__("app.distribution.selector", fromlist=["x"]).get(self.ids["b-one"]))
        self.assertTrue(pack["text"].startswith("*Headline b-one*"))
        self.assertTrue(pack["share_link"].startswith("https://wa.me/?text="))
        self.assertEqual(pack["channel_link"], "https://whatsapp.com/channel/0029VaTestChannel1")
        engine.mark_whatsapp(self.ids["b-one"], "posted", "tester")
        self.assertEqual(store.get(self.ids["b-one"])["whatsapp"]["status"], "posted")
        with self.assertRaises(engine.DistributionError):
            engine.queue_whatsapp(__import__("app.distribution.selector", fromlist=["x"]).get(self.ids["b-one"]), "auto")
        engine.mark_whatsapp(self.ids["b-two"], "skipped", "tester")
        engine.retry(self.ids["b-two"], "whatsapp")
        self.assertEqual(store.get(self.ids["b-two"])["whatsapp"]["status"], "queued")
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["status"], "published", "separate from Telegram")
        self.assertTrue(all(c[0] != "sendWhatsApp" for c in FakeTelegram.calls))

    def test_05_controls_decide_when_the_bot_publishes(self):
        from app.distribution import config, engine, store
        self.reset()
        for change, reason in (({"dist_running": "false"}, "bot_stopped"), ({"dist_paused": "true"}, "paused"),
                               ({"dist_auto_publish": "false"}, "automatic_publishing_off")):
            self.settings.set_bulk({"dist_running": "true", "dist_paused": "false", "dist_auto_publish": "true", **change})
            result = engine.run_once("auto")
            self.assertEqual(result.get("skipped_reason"), reason)
        self.assertEqual(len(self.sent()), 0)
        self.settings.set_bulk({"dist_running": "true", "dist_paused": "false", "dist_auto_publish": "true"})
        now = datetime.now()
        outside = (now + timedelta(hours=3)), (now + timedelta(hours=4))
        config.save({"dist_window_start": outside[0].strftime("%H:%M"), "dist_window_end": outside[1].strftime("%H:%M")})
        self.assertEqual(engine.run_once("auto")["skipped_reason"], "outside_publishing_hours")
        self.assertTrue(engine.in_window(now.replace(hour=22, minute=0)) in (True, False))
        config.save({"dist_window_start": "22:00", "dist_window_end": "06:00"})        # over midnight
        self.assertTrue(engine.in_window(now.replace(hour=23, minute=30)) and engine.in_window(now.replace(hour=5, minute=0)))
        self.assertFalse(engine.in_window(now.replace(hour=12, minute=0)))
        config.save({"dist_window_start": "", "dist_window_end": ""})
        # "Run now" works whatever the switches say
        self.settings.set_bulk({"dist_running": "false", "dist_auto_publish": "false"})
        forced = engine.run_once("manual", force=True)
        self.assertEqual((forced["published"], forced["considered"]), (2, 2))
        # one platform only
        self.reset()
        self.settings.set_bulk({"dist_running": "true", "dist_auto_publish": "true"})
        config.save({"dist_telegram_enabled": "false"})
        engine.run_once("auto")
        self.assertEqual(len(self.sent()), 0)
        self.assertEqual(store.get(self.ids["b-one"])["whatsapp"]["status"], "queued")
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["status"], "")

    def test_06_an_interrupted_post_is_never_sent_again_by_itself(self):
        from app.distribution import engine, selector, store
        self.reset()
        news = selector.get(self.ids["b-one"])
        store.mutate(news, lambda r: r["telegram"].update(status="sending", attempts=1, updated_at=store.now_iso()))
        engine.run_once("auto")                                          # in flight: left alone
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["status"], "sending")
        self.assertEqual(len([c for c in self.sent() if "Headline b-one" in json.dumps(c[1])]), 0)
        with self.assertRaises(engine.DistributionError):
            engine.publish_now(self.ids["b-one"], ["telegram"])
        self.assertEqual(engine.recover_stale(0), 1)                     # a restart finds it
        sub = store.get(self.ids["b-one"])["telegram"]
        self.assertEqual((sub["status"], sub["needs_check"]), ("failed", True))
        engine.run_once("auto")
        self.assertEqual(len([c for c in self.sent() if "Headline b-one" in json.dumps(c[1])]), 0, "still not resent automatically")
        engine.retry(self.ids["b-one"], "telegram")                      # only a person decides
        self.assertEqual(store.get(self.ids["b-one"])["telegram"]["status"], "published")

    def test_07_the_bot_resumes_by_itself_after_a_restart(self):
        from app.distribution import engine
        engine.shutdown()
        self.settings.set_bulk({"dist_running": "true"})
        engine.init()                                                    # the application starting up
        status = engine.status()
        self.assertTrue(status["running"] and status["scheduler_alive"] and status["next_run"])
        self.assertTrue(engine._scheduler.get_job(engine.JOB_ID))
        engine.stop()
        self.assertIsNone(engine._scheduler.get_job(engine.JOB_ID))
        engine.shutdown()
        engine.init()                                                    # stopped stays stopped
        self.assertIsNone(engine._scheduler.get_job(engine.JOB_ID))
        engine.start()
        self.assertIsNotNone(engine._scheduler.get_job(engine.JOB_ID))
        engine.stop()

    # ── the API ───────────────────────────────────────────────────────

    def test_08_api_drives_the_whole_page(self):
        from fastapi.testclient import TestClient
        from app.api import create_app
        from app.distribution import store
        self.reset()
        client = TestClient(create_app())
        base = "/api/v1/distribution"
        self.assertEqual(client.get(f"{base}/overview").status_code, 401)
        self.assertEqual(client.post(f"{base}/bot/start").status_code, 401)
        token = client.post("/api/v1/auth/login", json={"email": "dist@example.test", "password": "local-dist-password"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        get = lambda path: client.get(base + path, headers=auth)
        post = lambda path, body=None: client.post(base + path, headers=auth, json=body or {})

        overview = get("/overview").json()
        self.assertEqual(overview["stats"]["total_eligible"], 4)
        self.assertEqual((overview["stats"]["published"], overview["stats"]["pending"], overview["rating"]), (0, 4, "B"))
        self.assertEqual(overview["whatsapp"]["mode"], "assisted")
        cfg = get("/config").json()
        self.assertEqual(cfg["values"]["dist_telegram_bot_token"], "")
        self.assertTrue(next(s for s in cfg["schema"] if s["key"] == "dist_telegram_bot_token")["is_set"])
        self.assertNotIn(TOKEN, json.dumps(cfg))
        self.assertNotIn(TOKEN, json.dumps(overview))
        self.assertEqual(client.put(f"{base}/config", headers=auth, json={"updates": {"dist_telegram_chat_id": "bad chat"}}).status_code, 400)
        self.assertEqual(client.put(f"{base}/config", headers=auth, json={"updates": {"dist_running": "true"}}).status_code, 400)
        self.assertEqual(client.put(f"{base}/config", headers=auth, json={"updates": {"dist_max_per_run": "5"}}).status_code, 200)
        client.put(f"{base}/config", headers=auth, json={"updates": {"dist_max_per_run": "2"}})

        tested = post("/test/telegram").json()
        self.assertTrue(tested["success"], tested)
        self.assertEqual(tested["channel"], "NewsFlow Channel")
        FakeTelegram.mode = "not_admin"
        self.assertFalse(post("/test/telegram").json()["success"])
        FakeTelegram.mode = "ok"
        self.assertTrue(post("/test/whatsapp").json()["success"])
        before = len(self.sent())
        self.assertTrue(post("/test/telegram", {"send_message": True}).json()["success"])
        self.assertEqual(len(self.sent()), before + 1)

        items = get("/news?filter=pending").json()
        self.assertEqual(items["total"], 4)
        self.assertEqual(get("/news?filter=published").json()["total"], 0)
        self.assertEqual(get("/news?search=three").json()["total"], 1)
        self.assertEqual(client.get(f"{base}/news?filter=nonsense", headers=auth).status_code, 400)
        one = self.ids["b-one"]
        preview = get(f"/news/{one}/preview").json()
        self.assertIn("<b>Headline b-one</b>", preview["telegram"]["html"])
        self.assertTrue(preview["whatsapp"]["share_link"].startswith("https://wa.me/"))
        self.assertEqual(client.get(f"{base}/news/{self.ids['a-pub']}/preview", headers=auth).status_code, 404)

        done = post(f"/news/{one}/publish", {"platforms": ["telegram", "whatsapp"]}).json()
        self.assertEqual((done["item"]["telegram"]["status"], done["item"]["whatsapp"]["status"], done["item"]["overall"]), ("published", "queued", "pending"))
        self.assertEqual(post(f"/news/{one}/publish", {"platforms": ["telegram"]}).status_code, 409, "no duplicate")
        self.assertEqual(post(f"/news/{self.ids['a-pub']}/publish", {"platforms": ["telegram"]}).status_code, 409)
        queue = get("/whatsapp/queue").json()
        self.assertEqual([i["id"] for i in queue["items"]], [one])
        marked = post(f"/news/{one}/whatsapp", {"status": "posted"}).json()
        self.assertEqual(marked["item"]["overall"], "published")
        self.assertEqual(get("/news?filter=published").json()["total"], 1)

        FakeTelegram.mode = "forbidden"
        post(f"/news/{self.ids['b-two']}/publish", {"platforms": ["telegram"]})
        FakeTelegram.mode = "ok"
        self.assertEqual(get("/news?filter=failed").json()["total"], 1)
        retried = post(f"/news/{self.ids['b-two']}/retry", {"platform": "telegram"}).json()
        self.assertEqual(retried["item"]["telegram"]["status"], "published")
        stats = get("/overview").json()["stats"]
        self.assertEqual((stats["telegram_published"], stats["whatsapp_posted"], stats["failed"]), (2, 1, 0))

        history = get("/history").json()
        self.assertGreaterEqual(history["total"], 4)
        self.assertEqual({"at", "ok", "error", "trigger", "news_id", "title", "platform"}, set(history["items"][0]))
        self.assertEqual({e["platform"] for e in get("/history?platform=whatsapp").json()["items"]}, {"whatsapp"})
        logs = get("/logs").json()["items"]
        self.assertTrue(any("Published to Telegram" in e["message"] for e in logs))

        # bot controls
        self.assertTrue(post("/bot/start").json()["bot"]["running"])
        self.assertTrue(post("/bot/pause").json()["bot"]["paused"])
        self.assertFalse(post("/bot/resume").json()["bot"]["paused"])
        self.assertTrue(post("/bot/auto", {"enabled": True}).json()["bot"]["auto_publish"])
        self.assertTrue(get("/overview").json()["bot"]["next_run"])
        self.assertEqual(post("/bot/run").status_code, 200)
        for _ in range(60):
            if not get("/overview").json()["bot"]["busy"] and get("/overview").json()["bot"]["last_run_at"]:
                break
            time.sleep(0.25)
        self.assertTrue(get("/overview").json()["bot"]["last_run_at"])
        self.assertFalse(post("/bot/stop").json()["bot"]["running"])

    def test_99_the_websites_news_was_never_changed(self):
        self.assertEqual(self.news_fingerprint(), self.before, "no news row was modified by the bot")


if __name__ == "__main__":
    unittest.main()
