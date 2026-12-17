"""
The central prompt library (app/ai/prompts.py): every task of the reference document is in it,
nothing else defines prompt text, and the combined answer is read and used correctly.
"""

import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ai import prompts
from app.ai.article_generator import ArticleGenerator, ArticleResult
from app.automation import categories, entities, writer

APP = Path(__file__).resolve().parents[1] / "app"

STOCKS = [entities.Stock(i, s, n, sec, entities._clean_company_name(n)) for i, (s, n, sec) in enumerate([
    ("RELIANCE", "Reliance Industries Limited", "Energy"), ("INFY", "Infosys Limited", "IT"),
    ("TCS", "Tata Consultancy Services Limited", "IT")], start=1)]


class PromptContent(unittest.TestCase):
    def test_all_five_tasks_and_the_output_rules_are_present(self):
        system = prompts.ANALYSIS_SYSTEM
        for heading in ("TASK 1 — ARTICLE WRITING", "TASK 2 — RELEVANCE SCORE", "TASK 3 — CATEGORY",
                        "TASK 4 — STOCK AND SECTOR", "TASK 5 — ARTICLE TYPE", "OUTPUT RULES"):
            self.assertIn(heading, system)
        order = [system.index(h) for h in ("TASK 1", "TASK 2", "TASK 3", "TASK 4", "TASK 5", "OUTPUT RULES")]
        self.assertEqual(order, sorted(order))
        # the exact key order of the document
        keys = re.findall(r'^\s+"([a-z_ ]+)":', system[system.index("OUTPUT RULES"):], re.M)
        self.assertEqual(keys, ["article_title", "article_summary", "article_body", "score", "category", "stock", "sector", "article type"])
        for phrase in ("Global, Indian Market, Indian Economics, Indian IPO, Commodity, Currency", "rating from 0 to 100",
                       "You are a legal advisor", "answer ONLY with 'Yes'", "answer ONLY with 'No'", "investigative reporting",
                       "'Buy/Sell' recommendations", 'set both "stock" and "sector" to an empty string', "no code fences",
                       "must be a number (not a string)", "Do not add trailing commas", "continuous plain text without paragraph breaks",
                       "at least two hundred and fifty words", "fifty to sixty words", "one hundred and sixty characters",
                       "fifty to hundred characters", "simple Indian English", "simple English for better understanding",
                       "inverted pyramid"):
            self.assertIn(phrase, system, phrase)

    def test_existing_writer_scorer_and_originality_rules_are_kept(self):
        system = prompts.ANALYSIS_SYSTEM
        for phrase in ("NO speculation", "Do NOT calculate or derive", "Never return a title longer than 100 characters",
                       "Self-verification", "REWRITING ANOTHER PUBLISHER", "more than six consecutive words",
                       "Do not reuse the source headline", "Category A: 90-100", "Category B: 80-89", "Category C: (70-79)",
                       "Category D: (60-69)", "Financial Head", "ensuring everything rated 60 or above is actionable"):
            self.assertIn(phrase, system, phrase)
        # the filing writer keeps its paragraph format; the web writer is continuous
        self.assertIn("2 to 4 flowing paragraphs", prompts.FILING_SYSTEM)
        self.assertNotIn("2 to 4 flowing paragraphs", system)
        self.assertIn("Categories: Corporate Announcements", prompts.FILING_SYSTEM)
        self.assertIn('{"score": 85}', prompts.SCORE_SYSTEM)

    def test_the_request_carries_only_the_news_it_needs(self):
        user = prompts.analysis_user("Title here", "Short summary of the story.", "Body text of the story.", ("Infosys Limited",))
        self.assertIn("News Title:\nTitle here", user)
        self.assertIn("Full News Article:\nBody text of the story.", user)
        self.assertIn("Infosys Limited", user)
        self.assertNotIn("TASK", user, "task text is sent once, as the system prompt")
        # a summary the article already opens with adds nothing
        same = prompts.analysis_user("T", "The company said profit rose.", "The company said profit rose. More text follows.")
        self.assertNotIn("News Summary", same)
        self.assertIn("IMPORTANT CORRECTION: fix it", prompts.analysis_user("T", "", "B", correction="fix it"))
        long = prompts.analysis_user("T", "", "word " * 5000, max_chars=1000)
        self.assertLess(len(long), 1400)

    def test_no_other_module_defines_prompt_text(self):
        fingerprints = ("You classify whether a news web page", "Decide whether two stock-market news items",
                        "Decide whether a web article is NEWS", "You assign listed Indian companies",
                        "Place a finished news article", "Act as a Financial Head", "Act as a professional financial news writer",
                        "You are an SEO specialist", "Original editorial illustration", "professional financial news editor")
        for path in APP.rglob("*.py"):
            if path.name == "prompts.py" or "__pycache__" in path.parts:
                continue
            source = path.read_text(encoding="utf-8")
            for text in fingerprints:
                self.assertNotIn(text, source, f"{path.relative_to(APP)} defines prompt text: {text}")

    def test_repair_request_names_only_the_fields_that_need_repair(self):
        both = prompts.repair_system(True, True)
        self.assertIn("article_title", both)
        self.assertIn("article_summary", both)
        only_title = prompts.repair_system(True, False)
        self.assertNotIn("article_summary", only_title)


class CombinedAnswer(unittest.TestCase):
    def raw(self, **changes):
        data = {"article_title": "Infosys wins a cloud deal", "article_summary": " ".join(["summary"] * 55),
                "article_body": " ".join(["body"] * 260), "score": 82, "category": "Indian Market",
                "stock": "Infosys Limited", "sector": "IT", "article type": "No"}
        data.update(changes)
        return json.dumps(data)

    def parse(self, raw):
        return ArticleGenerator._parse_response(raw, 10, 5, "m", flat=True)

    def test_every_answer_is_read(self):
        result = self.parse(self.raw())
        self.assertTrue(result.success, result.error)
        self.assertEqual((result.score, result.category, result.stock, result.sector, result.article_type),
                         (82, "Indian Market", "Infosys Limited", "IT", False))
        self.assertIsNone(ArticleGenerator._check_analysis(result))
        self.assertTrue(self.parse(self.raw(**{"article type": "Yes"})).article_type)
        self.assertTrue(self.parse(self.raw(**{"article type": "yes."})).article_type)

    def test_number_in_a_string_and_literal_escapes_are_cleaned(self):
        result = self.parse(self.raw(score="85", article_body=" ".join(["body"] * 130) + r" \n\n " + " ".join(["body"] * 130)))
        self.assertEqual(result.score, 85)
        self.assertNotIn("\\n", result.article_body)
        self.assertNotIn("\n", result.article_body)

    def test_title_between_50_and_100_characters_is_accepted_and_over_100_is_rejected(self):
        title_85 = "Infosys wins a major multi-year cloud transformation deal with European banking group"
        self.assertTrue(50 <= len(title_85) <= 100)
        ok = self.parse(self.raw(article_title=title_85))
        self.assertTrue(ok.success, ok.error)
        self.assertEqual(ok.article_title, title_85)

        title_105 = "A" * 105
        with patch.object(ArticleGenerator, "_call_repair", side_effect=RuntimeError("skip")):
            bad = self.parse(self.raw(article_title=title_105))
        self.assertFalse(bad.success)
        self.assertIn("100 characters", bad.error)

    def test_unusable_answers_are_rejected_so_the_item_is_retried(self):
        for change, fragment in (({"score": "high"}, "score"), ({"score": 140}, "score"), ({"category": "Sports"}, "category"),
                                 ({"article type": "maybe"}, "article type"), ({"category": ""}, "category")):
            result = self.parse(self.raw(**change))
            problem = ArticleGenerator._check_analysis(result)
            self.assertIsNotNone(problem, change)
            self.assertIn(fragment, problem)

    def test_writer_returns_one_analysis_and_derives_the_grade(self):
        sample = ArticleResult(article_title="Infosys wins a new cloud deal", article_summary="s", article_body="b",
                               score=92, category="Indian Market", stock="Infosys Limited", sector="IT", article_type=False,
                               tokens_used=900, generation_time_ms=10, model_used="m", success=True)
        with patch.object(writer._generator, "analyse_news", return_value=sample) as call:
            analysis = writer.analyse("Source headline about something else", "", "The source text. " * 20, 12, ("Infosys Limited",))
        self.assertEqual(call.call_count, 1)
        self.assertEqual((analysis.score, analysis.grade, analysis.category, analysis.legal_review), (92, "A", "Indian Market", False))
        self.assertEqual(analysis.record()["article_type"], "No")
        self.assertEqual(analysis.draft.tokens, 900)

    def test_a_reply_that_fails_validation_is_corrected_in_the_same_step(self):
        short = ArticleResult(success=False, error="Validation failed: Article body too short (247 words, minimum 250 required)",
                              transient_error=True, tokens_used=3000)
        good = ArticleResult(article_title="Infosys wins a new cloud deal", article_summary="s", article_body="b", score=70,
                             category="Indian Market", article_type=False, tokens_used=3100, success=True)
        with patch.object(writer._generator, "analyse_news", side_effect=[short, good]) as call:
            analysis = writer.analyse("Source headline", "", "The source text. " * 20, 12)
        self.assertEqual(call.call_count, 2)
        self.assertIn("247 words", call.call_args_list[1].args[4], "the second request says what was wrong")
        self.assertEqual(analysis.draft.tokens, 6100, "both requests are counted")
        with patch.object(writer._generator, "analyse_news", return_value=short) as call:
            with self.assertRaises(writer.WriteError) as caught:
                writer.analyse("Source headline", "", "The source text. " * 20, 12)
        self.assertEqual(call.call_count, 2)
        self.assertTrue(caught.exception.transient, "still retried later by the queue")

    def test_a_copied_draft_is_asked_for_once_more_then_refused(self):
        source = " ".join(f"word{i}" for i in range(80))
        copied = ArticleResult(article_title="A different headline entirely", article_summary=" ".join(source.split()[:30]),
                               article_body=source, score=80, category="Global", article_type=False, success=True)
        with patch.object(writer._generator, "analyse_news", return_value=copied) as call:
            with self.assertRaises(writer.WriteError):
                writer.analyse("Source headline", "", source, 12)
        self.assertEqual(call.call_count, 2)


class StockFromAnswer(unittest.TestCase):
    def test_only_indian_market_news_gets_a_stock_and_it_must_be_listed(self):
        args = ("Infosys wins deal", "", "Infosys Limited said it won a deal.", STOCKS)
        mapped = entities.from_analysis("Indian Market", "Infosys Limited", "IT", *args)
        self.assertEqual((mapped.primary["symbol"], mapped.sector, mapped.method), ("INFY", "IT", "analysis"))
        self.assertEqual(entities.from_analysis("Indian Market", "INFY", "", *args).primary["symbol"], "INFY")
        self.assertIsNone(entities.from_analysis("Indian Market", "Imaginary Corp", "", *args).primary,
                          "the AI can never add a company that is not in the stocks table")
        for category in ("Global", "Indian Economics", "Indian IPO", "Commodity", "Currency"):
            empty = entities.from_analysis(category, "Infosys Limited", "IT", *args)
            self.assertEqual((empty.primary, empty.related, empty.sector), (None, [], ""), category)

    def test_two_companies_are_not_confused(self):
        args = ("Reliance Industries and TCS shares rise", "", "", STOCKS)
        mapped = entities.from_analysis("Indian Market", "Reliance Industries", "", *args)
        self.assertEqual(mapped.primary["symbol"], "RELIANCE")
        self.assertEqual([r["symbol"] for r in mapped.related], ["TCS"])


class PlaceFromCategory(unittest.TestCase):
    ITEMS = [categories.Destination(4, "India", "market", 50), categories.Destination(4, "India", "economy", 20),
             categories.Destination(4, "India", "ipo", 9), categories.Destination(4, "India", "currency", 9),
             categories.Destination(4, "India", "commodity", 9), categories.Destination(4, "India", "general", 9),
             categories.Destination(5, "Global", "general", 15), categories.Destination(5, "Global", "economy", 5)]

    def place(self, label, title="", body=""):
        with patch.object(categories, "destinations", return_value=self.ITEMS):
            return categories.place(label, title, "", body)

    def test_each_category_maps_to_a_real_place_without_another_ai_call(self):
        with patch.object(categories, "ask_json", side_effect=AssertionError("no AI call expected")):
            self.assertEqual(self.place("Indian Market").destination.label, "India › market")
            self.assertEqual(self.place("Indian Economics").destination.label, "India › economy")
            self.assertEqual(self.place("Indian IPO").destination.label, "India › ipo")
            self.assertEqual(self.place("Global").destination.label, "Global › general")
            self.assertEqual(self.place("Currency", "Rupee gains against dollar in Mumbai").destination.label, "India › currency")
            self.assertEqual(self.place("Currency", "Rupee gains as US yields retreat after hawkish Fed",
                                        "The rupee firmed in Mumbai as the RBI watched dollar flows, while the Federal Reserve stayed hawkish").destination.label, "India › currency")
            self.assertEqual(self.place("Commodity", "Wall Street oil prices rise as OPEC and China meet",
                                        "Federal Reserve and Europe watch crude").destination.is_global, True)
        self.assertEqual(self.place("Global").method, "analysis")


if __name__ == "__main__":
    unittest.main()
