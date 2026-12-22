"""
Regression tests verifying that Business Standard, Moneycontrol, and all other
sources run cleanly through the restored Python scraper without scraper-service.

    cd backend && python -m pytest tests/test_python_bs_mc_scraper.py -q
"""

import unittest
from unittest.mock import patch

from app.automation import config, paywall, sources, workflow
from app.automation.extract import Link
from app.automation.net import FetchError, Page


class _DummyBrowser:
    unavailable_reason = ""

    def render(self, url):
        return None


class _DummyFetcher:
    def __init__(self, html_by_url):
        self.html_by_url = html_by_url

    def get(self, url):
        return Page(url=url, body=self.html_by_url[url].encode("utf-8"), content_type="text/html")


class PythonScraperRestoredTests(unittest.TestCase):
    def test_bs_and_mc_use_python_discover_and_fetch_article(self):
        bs = sources.Source(
            id="bs-companies",
            name="Business Standard - Companies",
            url="https://www.business-standard.com/companies/news",
            kind="html",
        )
        mc = sources.Source(
            id="mc-economy",
            name="Moneycontrol - Economy",
            url="https://www.moneycontrol.com/news/business/economy/",
            kind="html",
        )

        bs_listing = (
            '<html><body><a href="/companies/news/tata-motors-q3-profit-rises-126040100123_1.html">'
            "Tata Motors Q3 profit rises 18% on strong EV demand</a></body></html>"
        )
        mc_listing = (
            '<html><body><a href="/news/business/economy/india-gdp-growth-rises-12345678.html">'
            "India GDP growth rises in third quarter on strong manufacturing</a></body></html>"
        )

        bs_article_url = "https://www.business-standard.com/companies/news/tata-motors-q3-profit-rises-126040100123_1.html"
        bs_article_html = (
            "<html><head>"
            '<meta property="og:title" content="Tata Motors Q3 profit rises 18% on strong EV demand">'
            '<meta property="og:description" content="Automaker posts higher margins.">'
            '</head><body><article><div itemprop="articleBody">'
            "<p>Tata Motors reported higher quarterly profit backed by strong domestic passenger vehicle sales and steady commercial vehicle demand across India.</p>"
            "<p>Management noted that operating margins improved as commodity costs stabilized and electric vehicle deliveries expanded in key metro markets.</p>"
            "</div></article></body></html>"
        )

        fetcher = _DummyFetcher({
            bs.url: bs_listing,
            mc.url: mc_listing,
            bs_article_url: bs_article_html,
        })
        ctx = workflow.Context(fetcher, _DummyBrowser(), {})

        with patch.object(config, "get_str", return_value="never"), \
                patch.object(config, "get_bool", return_value=False), \
                patch.object(config, "get_int", return_value=150):
            bs_links = workflow.discover(ctx, bs)
            mc_links = workflow.discover(ctx, mc)
            self.assertEqual(len(bs_links), 1)
            self.assertEqual(bs_links[0].url, bs_article_url)
            self.assertEqual(len(mc_links), 1)
            self.assertIn("india-gdp-growth-rises-12345678.html", mc_links[0].url)

            article, verdict = workflow.fetch_article(ctx, bs, Link(url=bs_article_url))
            self.assertEqual(article.via, "http")
            self.assertEqual(verdict.access, paywall.FREE)
            self.assertIn("Tata Motors reported higher quarterly profit", article.text)

    def test_bs_and_mc_403_tracked_in_python_poll(self):
        bs = sources.Source(id="bs-companies", name="BS", url="https://www.business-standard.com/companies/news", kind="html")
        mc = sources.Source(id="mc-economy", name="MC", url="https://www.moneycontrol.com/news/business/economy/", kind="html")
        recorded = {}

        class FakeCtx:
            summary = {"found": 0, "new": 0, "source_errors": 0}

        def fake_discover(_ctx, source):
            raise FetchError(f"HTTP 403 from {source.id}", blocked=True, status_code=403)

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
        self.assertEqual(recorded["mc-economy"]["status"], "blocked_403")
        self.assertEqual(recorded["mc-economy"]["consecutive_403"], 1)

    def test_nseflow_app_and_config_have_no_node_scraper_dependency(self):
        self.assertNotIn("wf1_bs_scraper_enabled", config.SETTINGS)
        self.assertNotIn("wf1_mc_scraper_enabled", config.SETTINGS)
        self.assertFalse(hasattr(workflow, "node_scraper"))
