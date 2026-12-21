"""
Unit tests for the dedicated Node.js scraper integration (Business Standard & Moneycontrol).
No live network, database, or Node.js process is required.

    cd backend && python -m pytest tests/test_node_scraper.py -q
"""

import unittest
from unittest.mock import patch

from app.automation import config, node_scraper, paywall, sources, workflow
from app.automation.extract import Link
from app.automation.net import FetchError


class NodeScraperRoutingTests(unittest.TestCase):
    def test_only_bs_and_mc_route_to_node_scraper(self):
        bs = sources.Source(id="bs-companies", name="BS", url="https://www.business-standard.com/companies/news", kind="html")
        mc = sources.Source(id="mc-economy", name="MC", url="https://www.moneycontrol.com/news/business/economy/", kind="html")
        et = sources.Source(id="et-corporate", name="ET", url="https://economictimes.indiatimes.com/news/company/corporate-trends", kind="html")
        cnbc = sources.Source(id="cnbc-market", name="CNBC", url="https://www.cnbctv18.com/market/news/", kind="html")

        with patch.object(config, "get_bool", return_value=True):
            self.assertTrue(node_scraper.is_node_scraper_source(bs))
            self.assertTrue(node_scraper.is_node_scraper_source(mc))
            self.assertFalse(node_scraper.is_node_scraper_source(et))
            self.assertFalse(node_scraper.is_node_scraper_source(cnbc))

    def test_can_disable_bs_or_mc_individually(self):
        bs = sources.Source(id="bs-latest", name="BS", url="https://www.business-standard.com/latest-news", kind="html")
        mc = sources.Source(id="mc-world", name="MC", url="https://www.moneycontrol.com/world/", kind="html")

        def fake_bool(key):
            return key == "wf1_mc_scraper_enabled"

        with patch.object(config, "get_bool", side_effect=fake_bool):
            self.assertFalse(node_scraper.is_node_scraper_source(bs))
            self.assertTrue(node_scraper.is_node_scraper_source(mc))

    def test_config_validation_for_new_settings(self):
        clean = config.validate({
            "wf1_bs_scraper_enabled": "true",
            "wf1_mc_scraper_enabled": "false",
            "wf1_node_scraper_max_articles": "15",
            "wf1_node_scraper_nav_timeout_ms": "45000",
            "wf1_node_scraper_extract_timeout_ms": "25000",
            "wf1_node_scraper_retry_count": "3",
            "wf1_node_scraper_browser_mode": "headless",
        })
        self.assertEqual(clean["wf1_bs_scraper_enabled"], "true")
        self.assertEqual(clean["wf1_mc_scraper_enabled"], "false")
        self.assertEqual(clean["wf1_node_scraper_browser_mode"], "headless")

        with self.assertRaises(ValueError):
            config.validate({"wf1_node_scraper_browser_mode": "invalid"})


class NodeScraperClientTests(unittest.TestCase):
    def test_discover_maps_links(self):
        src = sources.Source(id="bs-world", name="BS World", url="https://www.business-standard.com/world-news", kind="html")
        payload = {
            "ok": True,
            "links": [
                {
                    "url": "https://www.business-standard.com/world-news/test-story-126040100123_1.html",
                    "title": "Global markets rally on central bank comments",
                    "published": "2026-12-21T08:00:00",
                }
            ],
        }
        with patch.object(node_scraper, "_post", return_value=payload):
            links = node_scraper.discover(src)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].title, "Global markets rally on central bank comments")
        self.assertIsNotNone(links[0].published)

    def test_fetch_article_maps_article_and_verdict(self):
        src = sources.Source(id="mc-rupee", name="MC Rupee", url="https://www.moneycontrol.com/news/tags/indian-rupee.html", kind="html")
        link = Link(url="https://www.moneycontrol.com/news/business/markets/rupee-gains-1234567.html")
        payload = {
            "ok": True,
            "restricted": False,
            "article": {
                "url": link.url,
                "title": "Rupee gains 12 paise against US dollar in early trade",
                "summary": "The domestic currency strengthened on lower crude prices.",
                "text": "The Indian rupee appreciated 12 paise to 84.10 against the US dollar. " * 25,
                "published": "2026-12-21T09:15:00",
                "image_url": "https://images.moneycontrol.com/static-mcnews/rupee.jpg",
                "access": {"status": "free", "reason": "no subscription signals", "method": "rules"},
                "via": "node-playwright",
            },
        }
        with patch.object(node_scraper, "_post", return_value=payload):
            article, verdict = node_scraper.fetch_article(src, link)
        self.assertEqual(article.via, "node-playwright")
        self.assertEqual(verdict.access, paywall.FREE)
        self.assertIn("appreciated 12 paise", article.text)

    def test_robots_and_access_denied_map_to_blocked_fetch_error(self):
        src = sources.Source(id="bs-companies", name="BS", url="https://www.business-standard.com/companies/news", kind="html")
        with patch.object(node_scraper, "_post", return_value={"ok": False, "status": "blocked", "errorType": "robots_restricted", "error": "Disallowed by robots.txt"}):
            with self.assertRaises(FetchError) as ctx:
                node_scraper.discover(src)
        self.assertTrue(ctx.exception.blocked)
        self.assertFalse(ctx.exception.transient)

        with patch.object(node_scraper, "_post", return_value={"ok": False, "status": "forbidden", "errorType": "access_denied", "error": "HTTP 403"}):
            with self.assertRaises(FetchError) as ctx2:
                node_scraper.discover(src)
        self.assertTrue(ctx2.exception.blocked)
        self.assertEqual(ctx2.exception.status_code, 403)
        self.assertFalse(ctx2.exception.transient)

        with patch.object(node_scraper, "_post", return_value={"ok": False, "status": "forbidden", "errorType": "robots_access_error", "statusCode": 403, "error": "robots.txt returned HTTP 403"}):
            with self.assertRaises(FetchError) as ctx3:
                node_scraper.discover(src)
        self.assertTrue(ctx3.exception.blocked)
        self.assertEqual(ctx3.exception.status_code, 403)
        self.assertFalse(ctx3.exception.transient)
        self.assertIn("robots_access_error:403", str(ctx3.exception))

        mc = sources.Source(id="mc-economy", name="MC Economy", url="https://www.moneycontrol.com/news/business/economy/", kind="html")
        with patch.object(node_scraper, "_post", return_value={"ok": False, "status": "forbidden", "errorType": "robots_access_error", "statusCode": 403, "error": "robots.txt returned HTTP 403"}):
            with self.assertRaises(FetchError) as ctx4:
                node_scraper.discover(mc)
        self.assertTrue(ctx4.exception.blocked)
        self.assertEqual(ctx4.exception.status_code, 403)
        self.assertIn("robots_access_error:403", str(ctx4.exception))

    def test_poll_records_blocked_403_for_robots_access_error(self):
        bs = sources.Source(id="bs-companies", name="BS", url="https://www.business-standard.com/companies/news", kind="html")
        mc = sources.Source(id="mc-economy", name="MC", url="https://www.moneycontrol.com/news/business/economy/", kind="html")
        recorded = {}

        class FakeCtx:
            summary = {"found": 0, "new": 0, "source_errors": 0}

        def fake_discover(_ctx, source):
            raise FetchError(
                f"[robots_access_error:403] robots.txt returned HTTP 403 for {source.id}",
                transient=False,
                blocked=True,
                status_code=403,
            )

        with patch.object(workflow.sources, "health", return_value={}), \
                patch.object(workflow.sources, "enabled", return_value=[bs, mc]), \
                patch.object(workflow.sources, "record_health", side_effect=lambda h: recorded.update(h)), \
                patch.object(workflow.runtime, "heartbeat"), \
                patch.object(workflow.runtime, "progress"), \
                patch.object(workflow.store, "log"), \
                patch.object(workflow, "discover", side_effect=fake_discover):
            workflow._poll(FakeCtx())

        self.assertEqual(recorded["bs-companies"]["status"], "blocked_403")
        self.assertEqual(recorded["bs-companies"]["consecutive_403"], 1)
        self.assertIn("robots_access_error:403", recorded["bs-companies"]["error"])
        self.assertEqual(recorded["mc-economy"]["status"], "blocked_403")
        self.assertEqual(recorded["mc-economy"]["consecutive_403"], 1)
        self.assertIn("robots_access_error:403", recorded["mc-economy"]["error"])

    def test_timeout_maps_to_transient_fetch_error(self):
        src = sources.Source(id="mc-commodities", name="MC", url="https://www.moneycontrol.com/news/business/commodities/", kind="html")
        with patch.object(node_scraper, "_post", return_value={"ok": False, "errorType": "timeout", "error": "Navigation timeout", "transient": True}):
            with self.assertRaises(FetchError) as ctx:
                node_scraper.discover(src)
        self.assertFalse(ctx.exception.blocked)
        self.assertTrue(ctx.exception.transient)

    def test_workflow_routes_bs_to_node_and_et_to_python(self):
        bs = sources.Source(id="bs-companies", name="BS", url="https://www.business-standard.com/companies/news", kind="html")
        et = sources.Source(id="et-corporate", name="ET", url="https://economictimes.indiatimes.com/news/company/corporate-trends", kind="html")

        class FakeCtx:
            fetcher = None
            browser = None

        with patch.object(config, "get_bool", return_value=True), \
                patch.object(workflow.node_scraper, "discover", return_value=[Link(url="https://www.business-standard.com/a-123456_1.html")]) as mock_node:
            links = workflow.discover(FakeCtx(), bs)
            self.assertEqual(len(links), 1)
            mock_node.assert_called_once()

        self.assertFalse(node_scraper.is_node_scraper_source(et))

    def test_remote_service_url_never_spawns_local_subprocess(self):
        with patch.object(node_scraper, "_BASE_URL", "http://scraper-service:3200"), \
                patch.object(node_scraper, "is_service_alive", return_value=False), \
                patch.object(node_scraper.subprocess, "Popen") as mock_popen:
            self.assertFalse(node_scraper.start_service())
            mock_popen.assert_not_called()
