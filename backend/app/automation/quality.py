"""
Is this a news report, or one person's opinion or analysis?

Cheap signals first (page type, address, headline style, how the writer speaks).
Only when they disagree is the AI asked, so genuine news that contains some
analysis is not thrown away and tokens are not spent on clear cases.
"""

import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

from app.automation import config
from app.ai import prompts
from app.automation.ai import ask_json
from app.automation.extract import Article

OPINION_SEGMENTS = frozenset(
    "opinion opinions views view columns column columnists editorial editorials blogs blog viewpoint viewpoints "
    "commentary commentaries perspective perspectives op-ed oped analysis analyses expert-view expert-opinion "
    "letters leader leaders".split()
)
_OPINION_SCHEMA = frozenset({"opinionnewsarticle", "analysisnewsarticle", "reviewnewsarticle", "blogposting"})
_SECTION_WORDS = re.compile(r"\b(opinion|views?|column(s|ist)?|editorial|commentary|analysis|blog|viewpoint|op-?ed)\b", re.IGNORECASE)
_HEADLINE_LABEL = re.compile(
    r"^\s*(opinion|view|views|column|editorial|analysis|commentary|expert view|my take|viewpoint|perspective|decoded|explained)\s*[:|\-–—]", re.IGNORECASE)
_HEADLINE_STYLE = re.compile(r"^(why i |why we |what i |what we |how i |i |we |my |should you |is it time to |here'?s what i )", re.IGNORECASE)
_VOICE = re.compile(r"\b(in my view|in my opinion|i think|i believe|i feel|we believe|in our view|my take|in my experience|it seems to me)\b", re.IGNORECASE)
_FIRST_PERSON = re.compile(r"\b(i|me|my|mine|we|our|ours|us)\b", re.IGNORECASE)
_QUOTED = re.compile(r"[“\"‘][^”\"’]{8,}[”\"’]")

@dataclass
class Assessment:
    score: float = 0.0
    reasons: list = field(default_factory=list)


def _noisy_or(weights: list[float]) -> float:
    remaining = 1.0
    for w in weights:
        remaining *= 1 - w
    return round(1 - remaining, 3)


def url_signal(url: str) -> Optional[str]:
    for segment in urlsplit(url or "").path.lower().split("/"):
        if segment in OPINION_SEGMENTS:
            return segment
    return None


def assess(article: Article) -> Assessment:
    """Signals that this page is an opinion or analysis piece, as a 0..1 likelihood."""
    weights, reasons = [], []

    def add(weight: float, reason: str) -> None:
        weights.append(weight)
        reasons.append(reason)

    segment = url_signal(article.url)
    if segment:
        add(0.9, f"address contains /{segment}/")
    if article.schema_type.lower() in _OPINION_SCHEMA:
        add(0.9, f"page type {article.schema_type}")
    if article.section and _SECTION_WORDS.search(article.section):
        add(0.8, f"section '{article.section[:40]}'")
    title = article.title or ""
    if _HEADLINE_LABEL.search(title):
        add(0.8, "headline label")
    elif _HEADLINE_STYLE.search(title):
        add(0.45, "first-person or advice headline")
    elif title.rstrip().endswith("?"):
        add(0.25, "question headline")

    spoken = _QUOTED.sub(" ", article.text or "")       # quotes in a report are other people's voice
    words = max(1, len(spoken.split()))
    if _VOICE.search(spoken):
        add(0.6, "writer states own view ('I think', 'in my view')")
    density = len(_FIRST_PERSON.findall(spoken)) * 1000 / words
    if density >= 12:
        add(0.5, f"first-person voice ({density:.0f} per 1000 words)")
    elif density >= 6:
        add(0.25, f"some first-person voice ({density:.0f} per 1000 words)")
    return Assessment(_noisy_or(weights), reasons)


def judge(article: Article, use_ai: bool = True) -> Optional[str]:
    """None when the article is news; otherwise the reason to skip it."""
    if not config.get_bool("wf1_filter_opinion"):
        return None
    result = assess(article)
    if result.score >= 0.85:
        return "opinion or analysis (" + "; ".join(result.reasons[:2]) + ")"
    if result.score < 0.3 or not use_ai or not config.get_bool("wf1_ai_opinion_check"):
        return None
    text = article.text or ""
    answer = ask_json(prompts.OPINION_SYSTEM,
                      prompts.opinion_user(article.title, article.summary, text, "; ".join(result.reasons)), 40)
    if answer and str(answer.get("type", "")).lower() == "opinion":
        return "opinion or analysis (AI: personal viewpoint; " + "; ".join(result.reasons[:2]) + ")"
    return None
