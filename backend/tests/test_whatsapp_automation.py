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
