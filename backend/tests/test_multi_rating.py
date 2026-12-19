"""Regression tests for multi-rating selection in both news distribution bots."""

import unittest
from unittest.mock import patch

from app.distribution import config as dist_config
from app.distribution import selector as dist_selector
from app.whatsapp_automation import config as wa_config
from app.whatsapp_automation import selector as wa_selector


class MultiRatingConfigTests(unittest.TestCase):
    def test_distribution_accepts_one_or_more_ratings_and_normalizes_order(self):
        self.assertEqual(
            dist_config.validate({"dist_rating": "d, b, A, b"})["dist_rating"],
            "A,B,D",
        )

    def test_distribution_rejects_empty_or_unknown_ratings(self):
        for value in ("", "A,X", "unknown"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dist_config.validate({"dist_rating": value})

    def test_distribution_reads_legacy_single_saved_rating(self):
        with patch.object(dist_config.settings_service, "get", return_value="C"):
            self.assertEqual(dist_config.get_ratings(), ["C"])

    def test_whatsapp_accepts_multiple_ratings_and_normalizes_order(self):
        self.assertEqual(
            wa_config.validate({"wa_rating": "d, b, A, b"})["wa_rating"],
            "A,B,D",
        )

    def test_whatsapp_keeps_legacy_single_rating_and_all_option(self):
        self.assertEqual(wa_config.validate({"wa_rating": "C"})["wa_rating"], "C")
        self.assertEqual(wa_config.validate({"wa_rating": "ALL"})["wa_rating"], "A,B,C,D")
        self.assertEqual(wa_config.get_ratings("ALL"), ["A", "B", "C", "D"])

    def test_whatsapp_rejects_empty_or_unknown_ratings(self):
        for value in ("", "A,X", "none"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                wa_config.validate({"wa_rating": value})


class MultiRatingSelectorTests(unittest.TestCase):
    def test_distribution_query_uses_parameterized_in_clause(self):
        with patch.object(dist_config, "get_ratings", return_value=["A", "C"]):
            where, params = dist_selector._rating_where()
        self.assertEqual(where, "WHERE n.status = 'published' AND n.rating IN (:rating_0, :rating_1)")
        self.assertEqual(params, {"rating_0": "A", "rating_1": "C"})

    def test_whatsapp_query_uses_parameterized_in_clause(self):
        with patch.object(wa_config, "get_ratings", return_value=["B", "D"]):
            where, params = wa_selector._rating_clause()
        self.assertEqual(where, "n.status = 'published' AND n.rating IN (:rating_0, :rating_1)")
        self.assertEqual(params, {"rating_0": "B", "rating_1": "D"})

    def test_whatsapp_query_still_supports_single_rating_test_override(self):
        with patch.object(wa_config, "get_ratings", return_value=["D"]) as ratings:
            where, params = wa_selector._rating_clause("D")
        ratings.assert_called_once_with("D")
        self.assertEqual(where, "n.status = 'published' AND n.rating IN (:rating_0)")
        self.assertEqual(params, {"rating_0": "D"})


if __name__ == "__main__":
    unittest.main()
