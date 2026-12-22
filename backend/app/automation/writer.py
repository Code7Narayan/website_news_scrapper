"""
Write + judge in one request.

One call to the central prompt (`app.ai.prompts`, tasks 1-5) returns the original
article, its relevance score, its category, the stock and sector, and whether it is
investigative / analysis / advice. Guard rails against copied wording and invented
figures run on the article; a rejected draft is asked for once more. The grade is
derived from the score here, never decided by the AI.
"""

from dataclasses import dataclass, field
from typing import Optional

from app.ai.article_generator import ArticleGenerator
from app.automation.textutil import copy_overlap, similarity, unsupported_numbers
from app.services.final_impact_scorer import score_to_grade
from app.utils.logger import get_logger

logger = get_logger(__name__)
_generator = ArticleGenerator()


class WriteError(Exception):
    def __init__(self, message: str, transient: bool = True):
        super().__init__(message)
        self.transient = transient


@dataclass
class Draft:
    title: str
    summary: str
    body: str
    category: str
    model: str
    tokens: int
    elapsed_ms: int
    copy_overlap: float

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Analysis:
    """Everything one request produced about a story."""
    draft: Draft
    score: int
    grade: str
    category: str            # one of prompts.CATEGORIES
    stock: str               # company name as the AI gave it, "" when none
    sector: str
    legal_review: bool       # task 5 answered "Yes"
    categories: list = field(default_factory=list)

    def record(self) -> dict:
        return {"score": self.score, "grade": self.grade, "category": self.category,
                "categories": self.categories, "stock": self.stock,
                "sector": self.sector, "article_type": "Yes" if self.legal_review else "No"}


def _problems(draft_title: str, summary: str, body: str, source_title: str, source: str,
              max_overlap: float) -> tuple[float, list[str]]:
    issues = []
    overlap = copy_overlap(source, f"{summary}\n{body}")
    if overlap > max_overlap:
        issues.append(f"{overlap:.0%} of the wording is copied from the source; rephrase everything in new sentences")
    if source_title and similarity(source_title, draft_title) >= 0.95:
        issues.append("the headline repeats the source headline; write a different one")
    invented = unsupported_numbers(source, f"{draft_title}\n{summary}\n{body}")
    if invented:
        issues.append(f"these figures are not in the source and must be removed: {', '.join(invented[:8])}")
    return overlap, issues


def analyse(title: str, summary: str, text: str, max_overlap_percent: int, companies: tuple = ()) -> Analysis:
    """Article + score + category + stock/sector + article type, from a single AI request.

    `companies` are listed companies already found in the text; they only help the model name the stock.
    """
    source = f"{title}\n{summary}\n{text}"
    instruction = ""
    tokens = elapsed = 0
    issues: list[str] = []
    for attempt in range(2):
        result = _generator.analyse_news(title, summary, text, companies, instruction)
        tokens += result.tokens_used
        elapsed += result.generation_time_ms
        if not result.success:
            if attempt == 0 and result.transient_error and result.error.startswith("Validation failed"):
                # e.g. a body of 247 words: say what was wrong and ask once more, right away
                instruction = f"Your previous reply was rejected: {result.error}. Return all fields again with this fixed."
                logger.info(f"Reply rejected, asking once more: {result.error}")
                continue
            raise WriteError(f"AI rewrite failed: {result.error}", transient=result.transient_error)
        overlap, issues = _problems(result.article_title, result.article_summary, result.article_body,
                                    title, source, max_overlap_percent / 100)
        if not issues:
            draft = Draft(result.article_title, result.article_summary, result.article_body,
                          result.category, result.model_used, tokens, elapsed, round(overlap, 3))
            return Analysis(draft, result.score, score_to_grade(result.score), result.category,
                            result.stock, result.sector, bool(result.article_type), list(result.categories or []))
        instruction = "Your previous draft was rejected: " + "; ".join(issues) + "."
        logger.info(f"Rewrite rejected, retrying once: {'; '.join(issues)}")
    raise WriteError("Rewrite failed originality/accuracy checks: " + "; ".join(issues))


def rating_for(grade: str) -> str:
    """`news.rating` is enum(A,B,C,D); anything publishable below D is shown as D."""
    return grade if grade in ("A", "B", "C", "D") else "D"
