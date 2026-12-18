"""
Tests for the independent WhatsApp Channel Automation module.
"""

import unittest
from unittest.mock import patch

from app.whatsapp_automation import config, formatter, store


class TestWhatsAppFormatterAndConfig(unittest.TestCase):
    def test_format_news_post(self):
        news = {
            "title": "Acme Corp &amp; Co posts Q4 profit *surge*",
            "summary": "<p>Revenue grew 22% YoY in Q4.</p>",
            "url": "https://trackmystocks.in/news/acme-q4",
        }
        out = formatter.format_news_post(news)
        self.assertIn("*Acme Corp & Co posts Q4 profit surge*", out)
        self.assertNotIn("📰", out)
        self.assertIn("Revenue grew 22% YoY in Q4.", out)
        self.assertIn("*Read More:*\nhttps://trackmystocks.in/news/acme-q4", out)

    def test_channel_id_validation_rejects_non_newsletter(self):
        with self.assertRaises(ValueError):
            config.validate({"wa_channel_id": "919876543210@c.us"})
        with self.assertRaises(ValueError):
            config.validate({"wa_channel_id": "120363000000@g.us"})
        clean = config.validate({"wa_channel_id": "120363317079207099@newsletter"})
        self.assertEqual(clean["wa_channel_id"], "120363317079207099@newsletter")


class TestWhatsAppDuplicatePrevention(unittest.TestCase):
    def test_claim_publish_and_duplicate_block(self):
        test_news_id = 99999901
        test_channel = "120363000000000001@newsletter"
        store.ensure_table()

        from sqlalchemy import text
        from app.database import get_db_session

        with get_db_session() as s:
            s.execute(
                text("DELETE FROM whatsapp_delivery_logs WHERE news_id = :nid AND channel_id = :cid"),
                {"nid": test_news_id, "cid": test_channel},
            )

        try:
            att = store.claim_article(test_news_id, "Test Headline", "https://example.com/1", test_channel, "Test Ch")
            self.assertEqual(att, 1)

            # Second claim while sending must raise
            with self.assertRaises(store.DuplicateOrInProgressError):
                store.claim_article(test_news_id, "Test Headline", "https://example.com/1", test_channel, "Test Ch")

            # Mark failed and verify retry claim increments attempts
            store.mark_failed(test_news_id, test_channel, "Temporary timeout", att, retry_minutes=5, max_retries=3)
            att2 = store.claim_article(test_news_id, "Test Headline", "https://example.com/1", test_channel, "Test Ch")
            self.assertEqual(att2, 2)

            # Mark published and verify duplicate claim is blocked permanently
            store.mark_published(test_news_id, test_channel, message_id="msg_123", sent_with_image=False)
            with self.assertRaises(store.DuplicateOrInProgressError):
                store.claim_article(test_news_id, "Test Headline", "https://example.com/1", test_channel, "Test Ch")
        finally:
            with get_db_session() as s:
                s.execute(
                    text("DELETE FROM whatsapp_delivery_logs WHERE news_id = :nid AND channel_id = :cid"),
                    {"nid": test_news_id, "cid": test_channel},
                )


class TestWhatsAppRoutesAuth(unittest.TestCase):
    def test_routes_require_auth(self):
        from fastapi.testclient import TestClient
        from app.api import create_app

        with patch("app.whatsapp_automation.client.start_service", return_value=False):
            app = create_app()
            tc = TestClient(app)
            resp = tc.get("/api/v1/whatsapp-automation/overview")
            self.assertEqual(resp.status_code, 401)


class TestSharedImageResolution(unittest.TestCase):
    def test_resolves_local_generated_image_and_normalizes(self):
        import io
        from PIL import Image
        from app.utils.media import resolve_image_bytes, _DEFAULT_GENERATED_DIR

        _DEFAULT_GENERATED_DIR.mkdir(parents=True, exist_ok=True)
        test_file = _DEFAULT_GENERATED_DIR / "news-999999-test1234.jpg"
        buf = io.BytesIO()
        Image.new("RGBA", (100, 80), (20, 80, 160, 255)).save(buf, format="PNG")
        test_file.write_bytes(buf.getvalue())
        try:
            res = resolve_image_bytes(
                image_url="https://trackmystocks.in/admin/uploads/media/news-999999-test1234.jpg",
                thumbnail="admin/uploads/media/news-999999-test1234.jpg",
            )
            self.assertIsNotNone(res)
            img_bytes, filename, mime = res
            self.assertGreater(len(img_bytes), 100)
            self.assertTrue(filename.endswith((".jpg", ".png")))
            self.assertIn(mime, ("image/jpeg", "image/png"))
        finally:
            test_file.unlink(missing_ok=True)

    def test_telegram_uploads_resolved_image_via_multipart(self):
        from app.distribution.telegram import Client as TgClient

        tg = TgClient("123:ABC", "@test_chan")
        news = {
            "title": "Test Title",
            "summary": "Test summary",
            "url": "https://trackmystocks.in/news/test",
            "image_url": "https://trackmystocks.in/admin/uploads/media/test.jpg",
            "thumbnail": "admin/uploads/media/test.jpg",
        }
        with patch("app.distribution.telegram.resolve_image_bytes", return_value=(b"fakejpg", "test.jpg", "image/jpeg")), \
             patch.object(tg, "_call_multipart", return_value={"message_id": 42}) as mock_mp:
            msg_id, note = tg.publish(news, send_image=True)
            self.assertEqual(msg_id, "42")
            self.assertEqual(note, "")
            mock_mp.assert_called_once()
            self.assertEqual(mock_mp.call_args[0][0], "sendPhoto")
            self.assertEqual(mock_mp.call_args[1]["files"]["photo"], ("test.jpg", b"fakejpg", "image/jpeg"))

    def test_whatsapp_worker_passes_base64_image(self):
        from app.whatsapp_automation import worker

        news = {
            "id": 99999902,
            "title": "Test WA Image",
            "summary": "Summary",
            "url": "https://trackmystocks.in/news/test-wa",
            "image_url": "https://trackmystocks.in/admin/uploads/media/test.jpg",
            "thumbnail": "admin/uploads/media/test.jpg",
        }
        with patch("app.whatsapp_automation.store.claim_article", return_value=1), \
             patch("app.whatsapp_automation.store.mark_published"), \
             patch("app.whatsapp_automation.config.get_bool", return_value=True), \
             patch("app.whatsapp_automation.worker.resolve_image_bytes", return_value=(b"imgbytes", "test.jpg", "image/jpeg")), \
             patch("app.whatsapp_automation.client.publish", return_value={"ok": True, "message_id": "m1", "sent_with_image": True}) as mock_pub:
            res = worker.publish_article(news, "120363000000000001@newsletter", "Test Ch")
            self.assertTrue(res["ok"])
            mock_pub.assert_called_once()
            kwargs = mock_pub.call_args[1]
            self.assertEqual(kwargs["image_mime"], "image/jpeg")
            self.assertEqual(kwargs["image_filename"], "test.jpg")
            self.assertTrue(len(kwargs["image_base64"]) > 0)
