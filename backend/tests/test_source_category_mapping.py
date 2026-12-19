"""Regression tests for assigning website news categories from the source section URL."""

import unittest
from unittest.mock import patch

from app.automation import categories
from app.automation.categories import Destination


DESTINATIONS = [
    Destination(4, "India", "market", 60),
    Destination(4, "India", "economy", 40),
    Destination(4, "India", "ipo", 30),
    Destination(4, "India", "currency", 30),
    Destination(4, "India", "commodity", 25),
    Destination(4, "India", "general", 28),
    Destination(5, "Global", "general", 24),
]


class SourceUrlCategoryTests(unittest.TestCase):
    def place(self, url, hint=""):
        with patch.object(categories, "destinations", return_value=DESTINATIONS):
            return categories.place_from_source(
                url, hint,
                "A story headline that deliberately conflicts with the source category",
                "Article summary", "Article body",
            )

    def test_stock_and_sector_listing_maps_to_market(self):
        choice = self.place("https://www.cnbctv18.com/market/news/", "Stocks & Sector")
        self.assertEqual((choice.destination.label, choice.method), ("India › market", "source_url"))

    def test_indian_economics_listing_maps_to_economy(self):
        choice = self.place("https://www.financialexpress.com/policy/economy/", "Indian Economics and Policy")
        self.assertEqual((choice.destination.label, choice.destination.subcategory), ("India › economy", "economy"))

    def test_commodity_path_wins_over_a_broad_market_hint(self):
        choice = self.place("https://www.financialexpress.com/market/commodities/", "Stocks & Sector")
        self.assertEqual(choice.destination.label, "India › commodity")

    def test_forex_and_rupee_path_maps_to_currency(self):
        choice = self.place("https://economictimes.indiatimes.com/markets/forex/indian-rupee", "")
        self.assertEqual(choice.destination.label, "India › currency")

    def test_world_source_maps_to_global_even_for_economics_content(self):
        choice = self.place("https://www.cnbctv18.com/world/", "Global News")
        self.assertEqual(choice.destination.label, "Global › general")

    def test_global_category_hint_wins_over_ambiguous_economics_path(self):
        choice = self.place("https://www.bloomberg.com/economics", "Global News")
        self.assertEqual(choice.destination.label, "Global › general")

    def test_configured_category_is_fallback_when_url_has_no_section_signal(self):
        choice = self.place("https://news.example.com/latest/", "Indian Economics and Policy")
        self.assertEqual(choice.destination.label, "India › economy")

    def test_stock_sector_category_label_is_normalized_when_url_is_generic(self):
        choice = self.place("https://news.example.com/latest/", "Stocks & Sector")
        self.assertEqual(choice.destination.label, "India › market")

    def test_unmapped_source_returns_none_for_existing_content_classifier_fallback(self):
        self.assertIsNone(self.place("https://news.example.com/latest/", ""))


if __name__ == "__main__":
    unittest.main()
