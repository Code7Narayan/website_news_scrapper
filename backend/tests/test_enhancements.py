"""
Unit tests for: duplicate detection by summary meaning, the opinion filter, per-website
intervals and content-based category placement. No database, network or AI calls
(embeddings and the AI referee are replaced by stand-ins; real ones are exercised live).

    cd backend && python -m pytest tests/test_enhancements.py -q
"""

import unittest
from unittest.mock import patch

from app.automation import categories, compare, quality, semantic, sources
from app.automation.categories import Destination
from app.automation.extract import Article

SETTINGS = {"wf1_semantic_duplicates": True, "wf1_summary_similarity": 90, "wf1_filter_opinion": True, "wf1_ai_opinion_check": True,
            "wf1_interval_minutes": 15}


def fake_bool(key):
    return SETTINGS[key]


def fake_int(key):
    return SETTINGS[key]


class DuplicateBySummaryTests(unittest.TestCase):
    REF = compare.Reference(title="IGM names Ashok Gautam head of government relations", origin="website",
                            summary="India Gold Metaverse has appointed former IIBX chief Ashok Gautam to lead its government and corporate relations.")
    NEW_TITLE = "Bullion platform IGM picks ex-exchange chief for policy role"
    NEW_SUMMARY = "IGM, the India Gold Metaverse, has hired Ashok Kumar Gautam, who led IIBX, as managing director for government relations."

    def match(self, near, referee=None, title=None, summary=None):
        with patch.object(compare.config, "get_bool", fake_bool), patch.object(compare.config, "get_int", fake_int), \
                patch.object(compare.semantic, "nearest", return_value=near), \
                patch.object(compare, "ask_json", return_value=referee) as ask:
            return compare.find_match(title or self.NEW_TITLE, summary or self.NEW_SUMMARY, [self.REF], 0.6), ask

    def test_different_headline_same_news_is_skipped_by_meaning(self):
        found, ask = self.match([(0.94, 0)])
        self.assertIsNotNone(found)
        self.assertIn("meaning", found.method)
        ask.assert_not_called()

    def test_close_pair_is_settled_by_the_ai_referee(self):
        found, _ = self.match([(0.78, 0)], {"same": True})
        self.assertIsNotNone(found)
        self.assertIn("AI confirmed", found.method)
        found, _ = self.match([(0.78, 0)], {"same": False})
        self.assertIsNone(found)

    def test_unrelated_story_costs_no_ai_call(self):
        found, ask = self.match([(0.41, 0)], title="Sensex ends lower as banks and IT stocks drag",
                                summary="The Sensex fell 300 points on Friday as banking and technology shares weighed on indices.")
        self.assertIsNone(found)
        ask.assert_not_called()

    def test_without_embeddings_shared_facts_still_find_a_rewording(self):
        ref = compare.Reference(title="Tata Motors Q2 net profit rises 15% to Rs 3,200 crore", origin="website",
                                summary="Tata Motors reported a 15% rise in second quarter net profit to Rs 3,200 crore on strong passenger vehicle sales.")
        with patch.object(compare.config, "get_bool", fake_bool), patch.object(compare.config, "get_int", fake_int), \
                patch.object(compare.semantic, "nearest", return_value=None), patch.object(compare, "ask_json", return_value=None):
            found = compare.find_match("Tata Motors posts Rs 3,200 crore profit for the quarter, up 15%",
                                       "Tata Motors second quarter net profit grew 15% to Rs 3,200 crore as passenger vehicle sales stayed strong.", [ref], 0.6)
        self.assertIsNotNone(found)

    def test_same_company_other_event_is_not_a_duplicate(self):
        ref = compare.Reference(title="Tata Motors Q2 net profit rises 15% to Rs 3,200 crore", origin="website",
                                summary="Tata Motors reported a 15% rise in second quarter net profit to Rs 3,200 crore.")
        with patch.object(compare.config, "get_bool", fake_bool), patch.object(compare.config, "get_int", fake_int), \
                patch.object(compare.semantic, "nearest", return_value=[(0.55, 0)]), patch.object(compare, "ask_json", return_value=None):
            found = compare.find_match("Tata Motors opens new electric bus plant in Pune",
                                       "Tata Motors has opened an assembly plant for electric buses in Pune with 500 jobs.", [ref], 0.6)
        self.assertIsNone(found)

    def test_summary_falls_back_to_the_opening_of_the_article(self):
        self.assertEqual(compare.summary_of("short", "word " * 200)[:9], "word word")
        self.assertEqual(compare.summary_of("x" * 100, "ignored"), "x" * 100)


class FakeEmbeddingsTests(unittest.TestCase):
    def test_unit_vectors_and_cosine(self):
        a, b = semantic._unit([3.0, 4.0]), semantic._unit([4.0, 3.0])
        self.assertAlmostEqual(semantic.cosine(a, a), 1.0, places=5)
        self.assertAlmostEqual(semantic.cosine(a, b), 0.96, places=2)

    def test_nothing_to_compare(self):
        self.assertEqual(semantic.nearest("text", []), [])


def article(title, text, url="https://news.example.com/markets/story-123456", **kw):
    return Article(url=url, title=title, text=text, summary=kw.pop("summary", ""), **kw)


class OpinionFilterTests(unittest.TestCase):
    NEWS = ("Infosys said on Thursday that it won a large contract from a European retailer. The company said the deal runs for five years. "
            "“We are pleased to partner with them and I am excited about the work ahead,” the chief executive said. " * 6)

    def judge(self, art, referee=None):
        with patch.object(quality.config, "get_bool", fake_bool), patch.object(quality, "ask_json", return_value=referee) as ask:
            return quality.judge(art), ask

    def test_opinion_page_is_skipped(self):
        reason, ask = self.judge(article("Opinion | Why I think the rally is over", "I think this is risky. In my view we should sell. " * 30,
                                         url="https://news.example.com/opinion/rally-over-123456"))
        self.assertIn("opinion", reason)
        ask.assert_not_called()

    def test_schema_type_and_section_count(self):
        reason, _ = self.judge(article("The market this week", "Plain text. " * 50, schema_type="OpinionNewsArticle", section="Views"))
        self.assertIsNotNone(reason)

    def test_news_with_quoted_first_person_is_kept(self):
        reason, ask = self.judge(article("Infosys wins large contract from European retailer", self.NEWS))
        self.assertIsNone(reason)
        ask.assert_not_called()          # clear news does not cost an AI call

    def test_unclear_page_is_decided_by_the_ai(self):
        unclear = article("Is it time to buy banks?", "Banks have rallied this year. We think valuations look full. " * 20)
        self.assertIsNotNone(self.judge(unclear, {"type": "opinion"})[0])
        self.assertIsNone(self.judge(unclear, {"type": "news"})[0])
        self.assertIsNone(self.judge(unclear, None)[0])        # AI unavailable: never reject genuine news on doubt

    def test_can_be_switched_off(self):
        with patch.dict(SETTINGS, {"wf1_filter_opinion": False}):
            self.assertIsNone(self.judge(article("Opinion | x", "I think. " * 50, url="https://x.com/opinion/a-123456"))[0])


class WebsiteIntervalTests(unittest.TestCase):
    def test_interval_rules(self):
        base = {"name": "Site", "url": "https://example.com/news"}
        self.assertEqual(sources.parse_source({**base, "interval_minutes": 30}).interval_minutes, 30)
        self.assertEqual(sources.parse_source({**base, "interval_minutes": "60"}).interval_minutes, 60)
        self.assertEqual(sources.parse_source(base).interval_minutes, 0)
        for bad in (3, 1441, "soon", -5):
            with self.assertRaises(ValueError):
                sources.parse_source({**base, "interval_minutes": bad})

    def test_default_interval_is_used_when_none_is_set(self):
        with patch("app.automation.config.get_int", return_value=15):
            plain = sources.parse_source({"name": "A", "url": "https://a.example.com/x"})
            slow = sources.parse_source({"name": "B", "url": "https://b.example.com/x", "interval_minutes": 60})
            self.assertEqual((sources.interval_of(plain), sources.interval_of(slow)), (15, 60))

    def test_the_interval_is_saved_with_the_website_and_defaults_stay_out_of_storage(self):
        stored = {}

        class Fake:
            def get(self, key):
                return stored.get(key, "")

            def set(self, key, value, *args):
                stored[key] = value
                return True

        with patch.object(sources, "settings_service", Fake()):
            sources.save([sources.parse_source({"name": "A", "url": "https://a.example.com/x", "interval_minutes": 30}),
                          sources.parse_source({"name": "B", "url": "https://b.example.com/x"})])
            loaded = {s.name: s.interval_minutes for s in sources.load()}
        self.assertEqual({name: loaded[name] for name in ("A", "B")}, {"A": 30, "B": 0})
        self.assertEqual(len(loaded), 16)  # Two operator sources plus 14 disabled candidates.
        self.assertEqual(stored[sources.SETTING].count("interval_minutes"), 1)


PLACES = [Destination(4, "India", "market", 60), Destination(4, "India", "economy", 40), Destination(4, "India", "ipo", 30),
          Destination(4, "India", "currency", 30), Destination(4, "India", "commodity", 25), Destination(4, "India", "general", 28),
          Destination(5, "Global", "general", 24)]


class ContentBasedCategoryTests(unittest.TestCase):
    def place(self, title, summary, body, hint="", referee=None):
        with patch.object(categories, "destinations", return_value=PLACES), patch.object(categories, "ask_json", return_value=referee) as ask, \
                patch.object(categories.settings_service, "get", return_value=""):
            return categories.classify(title, summary, body, hint), ask

    def test_market_news_goes_to_the_market_page(self):
        choice, ask = self.place("Sensex and Nifty rally as banks lead gains on Dalal Street",
                                 "Sensex rose 400 points and Nifty ended higher; shares of banks led the rally.", "Stocks in India rose across the board.")
        self.assertEqual(choice.destination.label, "India › market")
        self.assertEqual(choice.method, "keywords")
        ask.assert_not_called()

    def test_world_markets_story_goes_to_the_global_page(self):
        choice, _ = self.place("Wall Street falls as Fed signals rates stay high and China data disappoints",
                               "US stocks dropped after the Federal Reserve warned; Europe and Japan followed.", "Trump tariffs on China weighed on global markets.")
        self.assertEqual(choice.destination.label, "Global › general")

    def test_subject_decides_not_the_website(self):
        choice, _ = self.place("Company files for IPO, price band fixed", "The IPO opens next week with anchor investors lined up.",
                               "The public issue price band is Rs 300 to 320 per share in India.", hint="Currency")
        self.assertEqual(choice.destination.label, "India › ipo")

    def test_other_subjects(self):
        cases = {"Rupee slips to a record low against the dollar in India": "India › currency",
                 "Gold and silver prices jump on MCX as crude oil rises": "India › commodity",
                 "India GDP growth forecast raised as inflation eases, RBI holds repo rate": "India › economy"}
        for title, label in cases.items():
            self.assertEqual(self.place(title, title + ".", "India")[0].destination.label, label, title)

    def test_unclear_article_goes_to_the_ai_with_the_real_list(self):
        choice, ask = self.place("A quiet week", "Little happened.", "Nothing notable.", referee={"destination": "India › economy"})
        self.assertEqual((choice.destination.label, choice.method), ("India › economy", "ai"))
        self.assertIn("India › market", ask.call_args[0][1])
        self.assertIn("Global › general", ask.call_args[0][1])

    def test_an_answer_outside_the_list_is_ignored(self):
        choice, _ = self.place("A quiet week", "Little happened.", "Nothing notable.", referee={"destination": "Sports"})
        self.assertEqual(choice.destination.label, "India › general")

    def test_no_places_means_no_choice(self):
        with patch.object(categories, "destinations", return_value=[]):
            self.assertIsNone(categories.classify("x", "y", "z"))


if __name__ == "__main__":
    unittest.main()
