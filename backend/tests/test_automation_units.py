"""
Unit tests for the web-news automation: parsing, access classification,
duplicate scoring, originality guards, stock matching, configuration and
network safety. No database, network or AI calls.

    cd backend && python -m pytest tests/test_automation_units.py -q
"""

import io
import json
import unittest
import zipfile
from datetime import datetime
from unittest.mock import patch

from app.ai.article_generator import ArticleGenerator
from app.ai.errors import explain
from app.automation import compare, config, entities, filters, images, onboard, paywall, runtime, sources, textutil, writer
from app.automation.extract import extract_article, parse_feed, parse_listing, story_only
from app.automation.net import FetchError, assert_public_url

BODY = " ".join(f"<p>Paragraph {i} explains how the engineering firm expects the new supply contract to "
                f"support its order book over the coming quarters in several regions.</p>" for i in range(8))


def page(extra_head="", extra_body="", body=BODY):
    return (f"<html><head><meta property='og:title' content='Acme Engineering wins large supply contract'>"
            f"<meta property='og:description' content='Acme Engineering said it received a contract.'>"
            f"<meta property='og:image' content='/img/a.jpg'>{extra_head}</head>"
            f"<body><nav><p>Subscribe to our newsletter for daily updates and alerts today</p></nav>"
            f"<article>{body}{extra_body}</article></body></html>")


class TextTests(unittest.TestCase):
    def test_canonical_url_drops_tracking_only(self):
        self.assertEqual(textutil.canonical_url("HTTPS://News.example.com/a/b/?utm_source=x&id=7#top"),
                         "https://news.example.com/a/b?id=7")

    def test_same_story_scores_high_other_company_low(self):
        same = textutil.headline_similarity("Reliance Industries wins Rs 500 crore solar order",
                                            "Reliance Industries bags solar order worth Rs 500 crore")
        other = textutil.headline_similarity("Infosys Q2 net profit rises 5 percent",
                                             "Wipro Q2 net profit rises 5 percent")
        self.assertGreaterEqual(same, 0.6)
        self.assertLess(other, 0.6)

    def test_shared_column_title_is_not_a_duplicate(self):
        # found on live feeds: two different companies under one column heading
        self.assertLess(textutil.headline_similarity("Broker’s Call: Arvind Smartspaces (Buy)",
                                                     "Broker’s Call: Deepak Nitrite (Buy)"), 0.4)
        self.assertGreaterEqual(textutil.headline_similarity(
            "Travelstack Raises Rs 298 Cr From Anchor Investors Ahead Of IPO",
            "Goldman Sachs raises its bet as Travelstack Tech gets Rs 298 crore from anchors ahead of IPO"), 0.55)

    def test_invented_figures_are_detected(self):
        source = "Revenue rose to Rs 1,250 crore, up 22% in Q2 2026."
        self.assertEqual(textutil.unsupported_numbers(source, "Revenue reached Rs 1250 crore, a 22% rise in 2026."), [])
        self.assertEqual(textutil.unsupported_numbers(source, "Margin was 37.5% on Rs 1,250 crore"), ["37.5"])

    def test_copy_overlap(self):
        source = "the company said on tuesday that it had received a large order from a state utility for equipment"
        self.assertGreater(textutil.copy_overlap(source, source), 0.9)
        self.assertEqual(textutil.copy_overlap(source, "A state power firm has placed a sizeable equipment purchase with the manufacturer this week"), 0)

    def test_four_byte_characters_removed_for_utf8_tables(self):
        self.assertEqual(textutil.db_safe("Up \U0001F680 ₹5\x00"), "Up  ₹5")


class ExtractionTests(unittest.TestCase):
    def test_feed_parsing(self):
        feed = b"""<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
        <item><title>Acme wins order</title><link>https://n.example.com/a-b-c-d?utm_medium=rss</link>
        <description>&lt;p&gt;Short &amp;amp; sweet&lt;/p&gt;</description><pubDate>Thu, 03 Dec 2026 10:00:00 +0530</pubDate>
        <media:content url="https://n.example.com/i.jpg"/></item></channel></rss>"""
        link = parse_feed(feed, "https://n.example.com/rss")[0]
        self.assertEqual(link.url, "https://n.example.com/a-b-c-d")
        self.assertEqual(link.published, datetime(2026, 12, 3, 4, 30))
        self.assertEqual(link.image_url, "https://n.example.com/i.jpg")

    def test_adverts_after_the_story_are_cut(self):
        story = "\n".join(["First paragraph of the story.", "Second paragraph of the story.", "Third paragraph of the story."])
        advert = "\n".join(["", "(You can now subscribe to our Economic Times WhatsApp channel)",
                            "15 Days Free: Unlock All Exclusives", "Stock tips."])
        self.assertEqual(story_only(story + advert), story)
        self.assertEqual(story_only(story), story)

    def test_external_entities_are_not_resolved(self):
        feed = b"""<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>
        <rss><channel><item><title>&x;</title><link>https://n.example.com/a-b-c-d</link></item></channel></rss>"""
        self.assertNotIn("root:", parse_feed(feed, "https://n.example.com/")[0].title)

    def test_listing_keeps_article_links_only(self):
        html = """<a href="/markets/acme-wins-large-new-order">Acme wins large new order today</a>
        <a href="/tag/acme-wins-large-new-order">Tag page for acme orders today</a>
        <a href="https://other.example.org/some-long-story-about-things">Off-site story link here</a>
        <a href="/about">About us</a>"""
        links = parse_listing(html, "https://news.example.com/markets")
        self.assertEqual([l.url for l in links], ["https://news.example.com/markets/acme-wins-large-new-order"])

    def test_article_extraction_excludes_navigation_and_hidden_text(self):
        art = extract_article(page(extra_body="<div style='display: none'><p>HIDDEN subscriber only paragraph with many words here</p></div>"),
                              "https://news.example.com/x-y-z-w")
        self.assertIn("order book", art.text)
        self.assertNotIn("newsletter", art.text)
        self.assertNotIn("HIDDEN", art.text)
        self.assertEqual(art.image_url, "https://news.example.com/img/a.jpg")


class PaywallTests(unittest.TestCase):
    URL = "https://news.example.com/x-y-z-w"

    def test_free(self):
        self.assertEqual(paywall.classify(extract_article(page(), self.URL), use_ai=False).access, "free")

    def test_publisher_metadata_marks_paywalled_and_ld_body_is_not_used(self):
        ld = json.dumps({"@type": "NewsArticle", "headline": "x", "isAccessibleForFree": False,
                         "articleBody": "SECRET full premium text " * 200})
        art = extract_article(page(extra_head=f"<script type='application/ld+json'>{ld}</script>",
                                   body="<p>This is only the short teaser that every visitor may read today.</p>"), self.URL)
        self.assertNotIn("SECRET", art.text)
        self.assertEqual(paywall.classify(art, use_ai=False).access, "paywalled")

    def test_subscription_prompt_with_short_text(self):
        art = extract_article(page(body="<p>The firm reported numbers on Tuesday evening. Subscribe to continue reading this story today.</p>"), self.URL)
        self.assertEqual(paywall.classify(art, use_ai=False).access, "paywalled")

    def test_metered_is_partial(self):
        art = extract_article(page(extra_head="<meta property='article:content_tier' content='metered'>"), self.URL)
        self.assertEqual(paywall.classify(art, use_ai=False).access, "partial")

    def test_ambiguous_uses_ai_answer(self):
        art = extract_article(page(body="<p>Teaser sentence that is visible to all readers of this site.</p>",
                                   extra_body="<div class='paywall-box'>x</div>"), self.URL)
        with patch("app.automation.paywall.ask_json", return_value={"access": "paywalled"}):
            self.assertEqual(paywall.classify(art, use_ai=True).method, "ai")


STOCKS = [entities.Stock(i, s, n, sec, entities._clean_company_name(n)) for i, (s, n, sec) in enumerate([
    ("RELIANCE", "Reliance Industries Limited", "Energy"), ("RPOWER", "Reliance Power Limited", "Power"),
    ("TCS", "Tata Consultancy Services Limited", "IT"), ("TATAMOTORS", "Tata Motors Limited", "Automobile"),
    ("GLOBAL", "Global Limited", "Services"), ("INFY", "Infosys Limited", "IT")], start=1)]


class EntityTests(unittest.TestCase):
    def symbols(self, title, summary="", body=""):
        return [c.symbol for c in entities.find_candidates(title, summary, body, STOCKS)]

    def test_matches_named_company_not_namesake(self):
        self.assertEqual(self.symbols("Reliance Industries announces new energy investment"), ["RELIANCE"])

    def test_institutions_and_lowercase_phrases_are_not_companies(self):
        tricky = [entities.Stock(i, s, n, "x", entities._clean_company_name(n)) for i, (s, n) in enumerate([
            ("BANKINDIA", "Bank of India"), ("OIL", "Oil India Limited"), ("M&M", "Mahindra & Mahindra Limited"),
            ("DRREDDY", "Dr. Reddy's Laboratories Limited")], 1)]
        found = lambda title: [c.symbol for c in entities.find_candidates(title, "", "", tricky)]
        self.assertEqual(found("Reserve Bank of India keeps repo rate unchanged"), [])
        self.assertEqual(found("India cuts crude oil India imports from Russia"), [])
        self.assertEqual(found("Bank of India posts higher profit"), ["BANKINDIA"])
        self.assertEqual(found("Oil India wins exploration block"), ["OIL"])
        self.assertEqual(found("Mahindra & Mahindra sales rise"), ["M&M"])
        self.assertEqual(found("Dr. Reddy's Laboratories gets approval"), ["DRREDDY"])

    def test_common_words_and_acronyms_do_not_match(self):
        self.assertEqual(self.symbols("Global markets slip as GDP data disappoints investors"), [])

    def test_multiple_companies(self):
        found = self.symbols("Infosys and TCS shares rise after US visa clarification")
        self.assertEqual(sorted(found), ["INFY", "TCS"])

    def test_ai_cannot_add_stocks_outside_candidates(self):
        with patch("app.automation.entities.ask_json", return_value={"primary": "TATAMOTORS", "related": ["INFY", "WIPRO"]}), \
             patch("app.automation.entities._sector_from_text", return_value=""):
            mapping = entities.identify("Infosys wins deal", "", "", stocks=STOCKS)
        # TATAMOTORS and WIPRO were never candidates, so the AI cannot introduce them
        self.assertIsNone(mapping.primary)
        self.assertEqual([s["symbol"] for s in mapping.related], ["INFY"])
        self.assertEqual(mapping.method, "ai-confirmed")

    def test_no_primary_when_two_companies_share_headline(self):
        with patch("app.automation.entities._sector_from_text", return_value=""):
            mapping = entities.identify("Infosys and TCS shares rise", "", "", use_ai=False, stocks=STOCKS)
        self.assertIsNone(mapping.primary)
        self.assertEqual(mapping.sector, "IT")


def listed(*pairs):
    return [entities.Stock(i, s, n, "x", entities._clean_company_name(n)) for i, (s, n) in enumerate(pairs, 1)]


class LiveHeadlineMappingTests(unittest.TestCase):
    """Each case is a mistake seen when real headlines met the full stock list."""

    STOCKS = (("TATAPOWER", "Tata Power Company Limited"), ("SJVN", "SJVN Limited"), ("ITI", "ITI Limited"),
              ("APEX", "Apex Frozen Foods Limited"), ("SBIN", "State Bank of India"), ("ARVIND", "Arvind Limited"),
              ("ARVSMART", "Arvind SmartSpaces Limited"), ("MAXHEALTH", "Max Healthcare Institute Limited"),
              ("GRASIM", "Grasim Industries Limited"), ("PARAS", "Paras Defence and Space Technologies Limited"),
              ("TCS", "Tata Consultancy Services Limited"), ("CANBK", "Canara Bank"), ("INFY", "Infosys Limited"))

    def map(self, title, body=""):
        with patch("app.automation.entities._sector_from_text", return_value=""):
            result = entities.identify(title, "", body, use_ai=False, stocks=listed(*self.STOCKS))
        return (result.primary or {}).get("symbol"), sorted(s["symbol"] for s in result.related)

    def test_order_winner_is_primary_not_the_customer(self):
        self.assertEqual(self.map("Tata Power bags LoA from SJVN for 330 MW project; shares trade lower"), ("TATAPOWER", ["SJVN"]))

    def test_fund_names_and_ordinary_words_are_not_stocks(self):
        self.assertEqual(self.map("ITI Flexi Cap vs Small Cap Fund: which delivered higher returns?"), (None, []))
        self.assertEqual(self.map("2027 APEX Awards: airline named best for inflight entertainment"), (None, []))
        self.assertEqual(self.map("SBI Funds and other houses report fresh interest"), (None, []))

    def test_longest_name_wins(self):
        self.assertEqual(self.map("Broker’s Call: Arvind Smartspaces (Buy)"), ("ARVSMART", []))

    def test_short_company_names_are_recognised(self):
        self.assertEqual(self.map("Max Healthcare shares rally over 4%"), ("MAXHEALTH", []))
        self.assertEqual(self.map("Paras Defence signs agreement with Airbus"), ("PARAS", []))

    def test_market_roundups_have_no_single_subject(self):
        self.assertEqual(self.map("Market wrap: Sensex drops 263 points as Grasim drags"), (None, ["GRASIM"]))
        self.assertEqual(self.map("Top gainers and losers: Max Healthcare surges 6%"), (None, ["MAXHEALTH"]))

    def test_broking_arm_is_not_the_bank(self):
        self.assertEqual(self.map("Buy TCS, says Canara Bank Securities"), ("TCS", []))
        self.assertEqual(self.map("Canara Bank posts higher quarterly profit"), ("CANBK", []))


class BreakSeparatedArticleTests(unittest.TestCase):
    def test_inline_links_never_drop_words_from_sentences(self):
        # the Economic Times layout: text separated by <br>, company names as links
        sentence = ("Shares in <a href='/topic/goldman-sachs'>Goldman Sachs</a> fell more than 30% from the high in July,\n"
                    "but they now appear ripe for a bounce, <a href='/definition/ta'>technical analysis</a> suggests.")
        more = "One of those formations, called a <a href='/d/bh'>bull hammer</a>, formed on the chart of the shares last week."
        body = f"<div class='artText'>{sentence}<br><br>{more}<br><br>{more.replace('last week', 'this month')}</div>"
        art = extract_article(page(body=body), "https://news.example.com/x-y-z-w")
        self.assertIn("Shares in Goldman Sachs fell more than 30% from the high in July, but they now appear", art.text)
        self.assertIn("bounce, technical analysis suggests.", art.text)
        self.assertIn("called a bull hammer, formed", art.text)
        self.assertNotIn("⁣", art.text)


class InvisiblePaddingTests(unittest.TestCase):
    def test_padded_promo_lines_are_dropped(self):
        promo = "<p>New music video " + "​" * 400 + " watch the latest release from the label right here today</p>"
        art = extract_article(page(extra_body=promo + "<p>The board​ will meet again later to review the order position.</p>"),
                              "https://news.example.com/x-y-z-w")
        self.assertNotIn("music video", art.text)
        self.assertIn("The board will meet again", art.text)


class TeaserTests(unittest.TestCase):
    def test_also_read_links_are_not_article_text(self):
        teaser = ("<ul class='listing_wrapper'><li><div><p><a href='/x'>Why veterans like Reliance, L&amp;T are on "
                  "acquisition spree? A closer look</a></p></div></li></ul>")
        art = extract_article(page(extra_body=teaser), "https://news.example.com/x-y-z-w")
        self.assertIn("order book", art.text)
        self.assertNotIn("acquisition spree", art.text)


class WriterGuardTests(unittest.TestCase):
    def test_copied_or_invented_draft_is_rejected(self):
        source = "Acme said it received an order worth Rs 500 crore from a state utility for grid equipment supply."
        overlap, issues = writer._problems("Different headline entirely", source, source, "Acme gets order", source, 0.12)
        self.assertTrue(any("copied" in i for i in issues))
        _, issues = writer._problems("Acme order", "Acme will earn Rs 900 crore.", "body", "x", source, 0.12)
        self.assertTrue(any("900" in i for i in issues))

    def test_rating_always_fits_the_existing_enum(self):
        self.assertEqual([writer.rating_for(g) for g in ("A", "B", "C", "D", "NOISE")], ["A", "B", "C", "D", "D"])


class AiClientCacheTests(unittest.TestCase):
    """Regression: a cached non-Groq client was replaced by a Groq client on the next call."""

    def test_selected_provider_is_kept_across_calls(self):
        from app.ai import article_generator as generator
        from app.ai import provider
        values = {"ai_provider": "openai", "openai_api_key_override": "sk-unit-test-key-123456"}
        with patch.object(provider, "_get_settings_service") as service:
            service.return_value.get.side_effect = lambda key, default=None: values.get(key, default)
            generator._client = None
            try:
                first, second, third = generator._get_client(), generator._get_client(), generator._get_client()
            finally:
                generator._client = None
        self.assertIs(first, second)
        self.assertIs(second, third)
        self.assertEqual(third._provider_name, "openai")
        self.assertIn("api.openai.com", str(third.base_url))


class SitemapTests(unittest.TestCase):
    def test_only_last_48_hours_and_index_followed(self):
        now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        index = f"<sitemapindex><sitemap><loc>https://s/news.xml</loc><lastmod>{now}</lastmod></sitemap></sitemapindex>"
        child = (f"<urlset><url><loc>https://s/acme-wins-big-order-12345678</loc><lastmod>{now}</lastmod></url>"
                 f"<url><loc>https://s/very-old-story-about-acme</loc><lastmod>2020-01-01</lastmod></url></urlset>")

        class Fake:
            def get(self, url, **kw):
                return type("P", (), {"body": (index if url.endswith("map.xml") else child).encode()})()

        entries = compare.fetch_sitemap(Fake(), "https://s/sitemap.xml")
        self.assertEqual([e.title for e in entries], ["acme wins big order"])


class ConfigAndSourceTests(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(config.validate({"wf1_enabled": "TRUE"}), {"wf1_enabled": "true"})
        for bad in ({"wf1_interval_minutes": "0"}, {"target_sitemap_url": "ftp://x"}, {"unknown": "1"},
                    {"wf1_publish_status": "live"}):
            with self.assertRaises(ValueError):
                config.validate(bad)

    def test_default_websites_match_the_client_document(self):
        defaults = sources.file_defaults()
        listed = [s for s in defaults if "Suggested substitute" not in s.note and "Candidate source" not in s.note]
        self.assertEqual(len(listed), 15)
        self.assertEqual(len(defaults), 29)
        candidates = [s for s in defaults if "Candidate source" in s.note]
        self.assertEqual(len(candidates), 11)
        self.assertTrue(all(not s.enabled for s in candidates))
        self.assertEqual(len({s.url for s in defaults}), len(defaults))
        self.assertEqual({s.category for s in defaults},
                         {"Stocks & Sector", "Indian Economics and Policy", "Commodity", "Currency", "Global News"})
        # only publishers that allow automated access are on; substitutes wait for the operator
        self.assertEqual({s.id for s in defaults if s.enabled},
                         {"et-corporate-trends", "cnbctv18-market", "et-rupee", "cnbctv18-world"})

    def test_load_adds_new_candidates_without_overwriting_saved_sources(self):
        existing = sources.Source(id="custom", name="Custom source", url="https://custom.example.com/news",
                                  kind="html", enabled=True, interval_minutes=30)
        candidate = sources.Source(id="candidate", name="Candidate", url="https://candidate.example.com/news",
                                   kind="html", enabled=False, note="Candidate source. test only.")
        duplicate_url = sources.Source(id="same-url", name="Duplicate URL", url="https://custom.example.com/news/",
                                        kind="html", enabled=False, note="Candidate source. duplicate.")
        suggested = sources.Source(id="suggested", name="Suggested substitute", url="https://suggested.example.com/news",
                                   kind="html", enabled=False, note="Suggested substitute (not in the original list).")
        class FakeSettings:
            def __init__(self):
                self.values = {}

            def get(self, key):
                return self.values.get(key, "")

            def set(self, key, value, *args):
                self.values[key] = value
                return True

        with patch.object(sources, "settings_service", FakeSettings()):
            with patch("app.automation.sources._read", return_value=json.dumps([existing.to_dict()])):
                with patch("app.automation.sources.file_defaults", return_value=[candidate, duplicate_url, suggested]):
                    loaded = sources.load()
        self.assertEqual([item.id for item in loaded], ["custom", "candidate", "suggested"])
        self.assertTrue(loaded[0].enabled)
        self.assertEqual(loaded[0].interval_minutes, 30)
        self.assertFalse(loaded[1].enabled)

    def test_bad_sources_rejected(self):
        for bad in ({"name": "x", "url": "javascript:alert(1)"}, {"name": "x", "url": "https://a.com", "link_pattern": "("}):
            with self.assertRaises(ValueError):
                sources.parse_source(bad)


def docx(paragraphs):
    """A minimal .docx: each entry is text, or (text, hyperlink target)."""
    body, relations = "", ""
    for n, entry in enumerate(paragraphs):
        if isinstance(entry, tuple):
            relations += f'<Relationship Id="r{n}" Target="{entry[1]}" TargetMode="External"/>'
            body += f'<w:p><w:hyperlink r:id="r{n}"><w:r><w:t>{entry[0]}</w:t></w:r></w:hyperlink></w:p>'
        else:
            body += f"<w:p><w:r><w:t>{entry}</w:t></w:r></w:p>"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                         f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>{body}</w:body></w:document>')
        archive.writestr("word/_rels/document.xml.rels",
                         f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{relations}</Relationships>')
    return out.getvalue()


class WebsiteOnboardingTests(unittest.TestCase):
    def test_document_headings_become_categories(self):
        data = docx(["stocks &amp; sector", "https://economictimes.indiatimes.com/news/company/corporate-trends",
                     "Indian economics and policy:-", "https://www.moneycontrol.com/news/business/economy/",
                     "Commodity  :-", ("Moneycontrol commodities", "https://www.moneycontrol.com/news/business/commodities/")])
        rows = onboard.parse_document(onboard.docx_lines(data), sources.file_defaults())
        self.assertEqual([r["category"] for r in rows], ["Stocks & Sector", "Indian Economics and Policy", "Commodity"])
        self.assertTrue(all(r["exists"] for r in rows))


    def test_source_check_skips_first_three_unusable_articles(self):
        from types import SimpleNamespace

        source = sources.Source(id="test-source", name="Test source", url="https://news.example.com/markets",
                                kind="html", category="Stocks")
        links = [type("LinkStub", (), {"url": f"https://news.example.com/story-{n}", "title": f"Story {n}",
                                       "summary": "", "image_url": "", "published": None})()
                 for n in range(4)]

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def get(self, url):
                return SimpleNamespace(body=b"<html><body>listing</body></html>")

        class FakeBrowser:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

        article = SimpleNamespace(url=links[-1].url, title="A substantial business news headline",
                                  summary="Business update", text="A" * 900, image_url="")
        def fake_fetch_article(ctx, source, link):
            if link.url == links[-1].url:
                return article, SimpleNamespace(access="free", reason="")
            return (SimpleNamespace(url=link.url, title=link.title, summary="", text="short", image_url=""),
                    SimpleNamespace(access="paywalled", reason="subscription required"))
        with patch("app.automation.onboard.Fetcher", FakeFetcher):
            with patch("app.automation.onboard.BrowserRenderer", FakeBrowser):
                with patch("app.automation.onboard.config.get_str", return_value=""):
                    with patch("app.automation.onboard.workflow.discover", return_value=links):
                        with patch("app.automation.onboard.workflow.fetch_article", side_effect=fake_fetch_article):
                            with patch("app.automation.onboard.workflow.validate", return_value=None):
                                result = onboard.check(source)

        self.assertTrue(result["reachable"])
        self.assertTrue(result["usable"], result)
        self.assertEqual(result["articles_checked"], 4)
        self.assertEqual(result["article"]["url"], links[-1].url)

    def test_pasted_list_names_new_websites(self):
        rows = onboard.parse_document(["currency:", "https://example.com/markets/forex-news", "https://example.com/markets/forex-news"], [])
        self.assertEqual(rows, [{"url": "https://example.com/markets/forex-news", "category": "Currency",
                                 "name": "Example - Forex News", "exists": False}])
        self.assertEqual(onboard.name_for("https://www.moneycontrol.com/news/business/economy/"), "Moneycontrol - Economy")
        self.assertEqual(onboard.unique_id("My Site", {"my-site"}), "my-site-2")

    def test_non_word_upload_is_refused(self):
        with self.assertRaises(ValueError):
            onboard.docx_lines(b"not a zip file")

    def test_section_page_keeps_its_own_articles(self):
        inside = "".join(f"<a href='/markets/forex/rupee-story-number-{n}-today/{1000000 + n}'>Rupee story number {n} today</a>" for n in range(6))
        other = "<a href='/sport/a-long-cricket-story-headline/2000001'>A long cricket story headline</a>"
        links = parse_listing(f"<body>{inside}{other}</body>", "https://example.com/markets/forex/indian-rupee")
        self.assertEqual(len(links), 6)
        self.assertTrue(all("/markets/forex/" in l.url for l in links))


class NewsQualityTests(unittest.TestCase):
    WORDS = [p.strip() for p in config.SETTINGS["wf1_skip_phrases"][0].split(",")]

    def test_rolling_coverage_and_listicles_are_not_collected(self):
        for title in ("Breaking News: markets react", "Top news of the day", "Stock Market LIVE Updates: Sensex flat",
                      "Stocks to watch today: Infosys, TCS", "Sensex closing bell", "RBI policy highlights"):
            self.assertIsNotNone(filters.skip_reason(title, "", self.WORDS), title)
        self.assertIsNotNone(filters.skip_reason("RBI policy", "https://x.com/markets/live-blog/rbi-123456", self.WORDS))
        self.assertIsNotNone(filters.skip_reason("", "https://x.com/news/top-10-stocks-1234567", self.WORDS))

    def test_real_stories_pass(self):
        for title in ("Infosys wins large cloud contract from European retailer", "Laptop 100 maker reports higher profit",
                      "Breakthrough in battery research lifts shares", "Government delivers livelihood scheme"):
            self.assertIsNone(filters.skip_reason(title, "https://x.com/news/story-1234567", self.WORDS), title)


class AiErrorTests(unittest.TestCase):
    def test_account_problems_are_explained_and_stop_writing(self):
        cases = {"Error code: 401 - {'error': {'message': 'Invalid API Key', 'code': 'expired_api_key'}}": "key_expired",
                 "Error code: 401 - invalid_api_key": "key_invalid", "Error code: 429 - insufficient_quota": "quota",
                 "Error code: 429 - rate_limit_exceeded": "rate_limit", "Error code: 404 - model_not_found": "model"}
        for message, code in cases.items():
            problem = explain(message, "groq")
            self.assertEqual((problem["code"], problem["blocking"]), (code, True), message)
        self.assertIn("console.groq.com", explain("expired_api_key", "groq")["fix"])

    def test_gemini_model_typed_with_capitals_is_sent_in_lower_case(self):
        # found with the live setting: article writing sent the name exactly as typed
        values = {"ai_provider": "gemini", "gemini_model": "Gemini-3.1-Flash-Lite"}
        with patch.object(ArticleGenerator, "_cfg_str", side_effect=lambda key, default="": values.get(key, default)):
            self.assertEqual(ArticleGenerator._get_active_model_and_tokens()[0], "gemini-3.1-flash-lite")
        self.assertEqual(explain("Error code: 400 - GenerateContentRequest.model: unexpected model name format", "gemini")["code"], "model")

    def test_temporary_and_quality_errors(self):
        self.assertFalse(explain("Error code: 503 - overloaded")["blocking"])
        for message in ("Rewrite failed originality/accuracy checks: 30% of the wording is copied", "",
                        "Validation failed: Article body too short (200 words, minimum 250 required)"):
            self.assertIsNone(explain(message), message)

    def test_progress_moves_from_reading_to_writing(self):
        runtime.begin(True)
        runtime.progress("Reading websites", 2, 4)
        reading = runtime.current_progress()["percent"]
        runtime.progress("Writing and publishing", 1, 2)
        self.assertTrue(0 < reading < runtime.current_progress()["percent"] < 100)


class ManyWebsitesTests(unittest.TestCase):
    def test_hundreds_of_websites_fit_across_settings_rows(self):
        stored = {}

        class Fake:
            def get(self, key):
                return stored.get(key, "")

            def set(self, key, value, *args):
                stored[key] = value
                return True

        many = [sources.parse_source({"name": f"Website {n}", "url": f"https://example.com/{'section-' * 12}{n}",
                                      "category": "Global News"}) for n in range(500)]
        with patch.object(sources, "settings_service", Fake()):
            sources.save(many)
            self.assertGreater(len(stored), 1)
            self.assertTrue(all(len(v) <= 60000 for v in stored.values()))
            loaded = sources.load()
            self.assertEqual([s.url for s in loaded[:500]], [s.url for s in many])
            self.assertEqual(len(loaded), 514)
            self.assertTrue(all(not source.enabled for source in loaded[500:]))
            sources.save(many[:3])
            self.assertEqual(len(sources.load()), 3)


class SafetyTests(unittest.TestCase):
    def test_private_network_addresses_are_blocked(self):
        with patch.dict("os.environ", {"AUTOMATION_ALLOW_PRIVATE_HOSTS": ""}):
            for url in ("http://127.0.0.1/x", "http://169.254.169.254/latest", "http://10.0.0.5/", "file:///etc/passwd"):
                with self.assertRaises(FetchError):
                    assert_public_url(url)

    def test_generated_image_is_original_card(self):
        image = images.render_card(images.Topic(company="Acme Engineering", symbol="ACME", sector="Capital Goods"), "seed")
        self.assertEqual(image.size, (768, 512))
        self.assertTrue(images.FILE_PATTERN.match("news-12-0123abcd.jpg"))
        self.assertFalse(images.FILE_PATTERN.match("../.env"))


class NetAndPollDiagnosticsTests(unittest.TestCase):
    def test_retry_after_and_diag_headers(self):
        from app.automation.net import _extract_diag_headers, _parse_retry_after

        headers = {"Server": "cloudflare", "CF-Ray": "abc123", "Retry-After": "45", "X-Custom": "ignored"}
        self.assertEqual(_parse_retry_after(headers), 45.0)
        diag = _extract_diag_headers(headers)
        self.assertEqual(diag, {"server": "cloudflare", "cf-ray": "abc123", "retry-after": "45"})

    def test_docker_chromium_args_include_sandbox_and_shm(self):
        from app.automation.net import _DOCKER_CHROMIUM_ARGS

        self.assertIn("--no-sandbox", _DOCKER_CHROMIUM_ARGS)
        self.assertIn("--disable-setuid-sandbox", _DOCKER_CHROMIUM_ARGS)
        self.assertIn("--disable-dev-shm-usage", _DOCKER_CHROMIUM_ARGS)

    def test_poll_pauses_after_consecutive_403_and_recovers_on_manual_check(self):
        from unittest.mock import MagicMock
        from app.automation import workflow

        src = sources.Source(id="test-src", name="Test Source", url="https://example.com/news", kind="html", enabled=True)
        recorded = []
        health_state = {}

        def fake_health():
            return dict(health_state)

        def fake_record(updates):
            health_state.update(updates)
            recorded.append(dict(updates))

        ctx = MagicMock()
        ctx.summary = {"found": 0, "new": 0, "source_errors": 0}

        with patch("app.automation.workflow.sources.enabled", return_value=[src]), \
             patch("app.automation.workflow.sources.health", side_effect=fake_health), \
             patch("app.automation.workflow.sources.record_health", side_effect=fake_record), \
             patch("app.automation.workflow.store.log"), \
             patch("app.automation.workflow.runtime.heartbeat"), \
             patch("app.automation.workflow.runtime.progress"), \
             patch("app.automation.workflow.discover", side_effect=FetchError("HTTP 403 from example.com", blocked=True, status_code=403)):
            for _ in range(3):
                workflow._poll(ctx)
            self.assertTrue(health_state["test-src"]["paused_403"])
            self.assertEqual(health_state["test-src"]["status"], "paused_403")
            self.assertEqual(health_state["test-src"]["consecutive_403"], 3)

            # Next automatic poll skips the paused source
            recorded.clear()
            workflow._poll(ctx)
            self.assertEqual(recorded[-1], {})

        # Manual check (only=["test-src"]) still runs and resets health when it succeeds
        with patch("app.automation.workflow.sources.enabled", return_value=[src]), \
             patch("app.automation.workflow.sources.health", side_effect=fake_health), \
             patch("app.automation.workflow.sources.record_health", side_effect=fake_record), \
             patch("app.automation.workflow.store.known_keys", return_value=set()), \
             patch("app.automation.workflow.runtime.heartbeat"), \
             patch("app.automation.workflow.runtime.progress"), \
             patch("app.automation.workflow.discover", return_value=[]):
            workflow._poll(ctx, only=["test-src"])
            self.assertFalse(health_state["test-src"]["paused_403"])
            self.assertEqual(health_state["test-src"]["status"], "ok")
            self.assertEqual(health_state["test-src"]["consecutive_403"], 0)


if __name__ == "__main__":
    unittest.main()
