"""
Where a finished article goes on the website.

The website files news by a section (a `categories` row such as India or Global)
and a `subcategory` text on the `news` row (market, economy, ipo, ...). Source
section URLs/categories take precedence when they map to an existing destination;
content-based AI/keyword classification remains the fallback for generic sources.

  1. the configured source URL/category maps to a real website destination: `place_from_source()`
  2. otherwise the category the combined AI request returned is mapped: `place()`
  3. without either, keyword evidence and then AI classification are used
  4. otherwise the configured default destination is used
"""

import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from sqlalchemy import text

from app.automation import config
from app.ai import prompts
from app.automation.ai import ask_json
from app.database import get_db_session
from app.services.settings_service import settings_service
from app.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_SETTING = "wf1_default_destination"
_MIN_USES = 3                      # a (section, subcategory) pair must be used at least this often to count
_TTL = 300
_cache: dict = {"at": 0.0, "items": []}


@dataclass
class Destination:
    category_id: int
    category: str                  # section name, e.g. India
    subcategory: str               # e.g. market ('' when the website files by category only)
    articles: int = 0

    @property
    def label(self) -> str:
        return f"{self.category} › {self.subcategory}" if self.subcategory else self.category

    @property
    def is_global(self) -> bool:
        return bool(re.search(r"global|world|international", self.category, re.IGNORECASE))

    def to_dict(self) -> dict:
        return {"label": self.label, "category_id": self.category_id, "category": self.category,
                "subcategory": self.subcategory, "articles": self.articles}


@dataclass
class Choice:
    destination: Destination
    method: str                    # keywords | ai | default
    detail: str = ""


def _clean_sub(value) -> str:
    return re.sub(r"[\r\n]+", "", str(value or "")).strip().lower()


def destinations(refresh: bool = False) -> list[Destination]:
    """The places the website itself files news under, most used first."""
    if not refresh and _cache["items"] and time.monotonic() - _cache["at"] < _TTL:
        return _cache["items"]
    items: list[Destination] = []
    try:
        with get_db_session() as session:
            rows = session.execute(text(
                "SELECT n.category_id, c.name, n.subcategory, COUNT(*) FROM news n "
                "JOIN categories c ON c.id = n.category_id AND c.status = 'active' GROUP BY n.category_id, c.name, n.subcategory")).fetchall()
            plain = session.execute(text(
                "SELECT c.id, c.name, (SELECT COUNT(*) FROM news n WHERE n.category_id = c.id) FROM categories c "
                "WHERE c.status = 'active' ORDER BY c.id")).fetchall()
        merged: dict[tuple, int] = {}
        for category_id, name, sub, count in rows:
            sub = _clean_sub(sub)
            if sub:
                merged[(category_id, name, sub)] = merged.get((category_id, name, sub), 0) + count
        items = [Destination(i, n, s, c) for (i, n, s), c in merged.items() if c >= _MIN_USES]
        if not items:        # a website that files by category alone: every active category is a place
            seen: dict[str, Destination] = {}
            for category_id, name, count in plain:
                if name not in seen or count > seen[name].articles:
                    seen[name] = Destination(category_id, name, "", int(count or 0))
            items = list(seen.values())
    except Exception as exc:
        logger.warning(f"Could not read how the website files news: {exc}")
        return _cache["items"]
    items.sort(key=lambda d: (-d.articles, d.label))
    _cache.update(at=time.monotonic(), items=items)
    return items


def default_destination(items: Optional[list] = None) -> Optional[Destination]:
    items = destinations() if items is None else items
    chosen = (settings_service.get(DEFAULT_SETTING) or "").strip().lower() if settings_service else ""
    if chosen:
        for item in items:
            if item.label.lower() == chosen:
                return item
    for item in items:
        if not item.is_global and item.subcategory == "general":
            return item
    return items[0] if items else None


# ── keyword evidence ──────────────────────────────────────────────────

_TOPIC_WORDS: dict[str, tuple] = {
    "ipo": ("ipo", "initial public offering", "anchor investor", "anchor investors", "grey market premium", "gmp", "drhp",
            "price band", "listing gains", "allotment", "fpo", "public issue"),
    "commodity": ("gold", "silver", "crude", "brent", "wti", "oil prices", "oil price", "natural gas", "copper", "aluminium",
                  "zinc", "nickel", "mcx", "bullion", "wheat", "cotton", "sugar", "commodity", "commodities", "opec", "metals"),
    "currency": ("rupee", "dollar", "forex", "exchange rate", "yen", "euro", "pound sterling", "currency", "currencies",
                 "dxy", "dollar index", "fx reserves", "foreign exchange"),
    "economy": ("gdp", "inflation", "cpi", "wpi", "repo rate", "rbi", "monetary policy", "fiscal", "budget", "trade deficit",
                "gst", "tax", "unemployment", "pmi", "industrial production", "economy", "economic", "policy", "government",
                "subsidy", "ministry", "growth forecast", "interest rate"),
    "market": ("sensex", "nifty", "stock market", "stocks", "shares", "equity", "equities", "indices", "index", "fii", "dii",
               "rally", "bull run", "market cap", "target price", "brokerage", "sebi", "mutual fund", "trading session"),
    "banking": ("bank", "banks", "nbfc", "lender", "loan", "loans", "deposit", "npa", "credit growth", "banking"),
    "technology": ("artificial intelligence", "software", "semiconductor", "cloud", "startup", "cybersecurity", "chip", "chips",
                   "tech", "technology", "data centre", "gpu"),
    "earnings": ("net profit", "quarterly results", "q1", "q2", "q3", "q4", "revenue", "ebitda", "earnings", "dividend", "results"),
}
_INDIA = ("india", "indian", "rbi", "sebi", "sensex", "nifty", "bse", "nse", "rupee", "rs", "₹", "crore", "lakh", "mumbai",
          "new delhi", "modi", "dalal street", "gift nifty")
_GLOBAL = ("wall street", "federal reserve", "fed", "u.s.", "us", "china", "chinese", "europe", "european", "euro zone", "eurozone",
           "japan", "britain", "uk", "london", "trump", "white house", "opec", "ukraine", "russia", "israel", "gaza", "iran",
           "middle east", "nasdaq", "dow jones", "s&p 500", "ecb", "boj", "imf", "world bank", "global", "brussels", "beijing")


def _count(words: tuple, haystack: str) -> int:
    return sum(len(re.findall(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", haystack)) for w in words)


def evidence(title: str, summary: str, body: str, hint: str = "") -> dict:
    """Weighted keyword hits per topic, plus how India-like and how global the story reads."""
    parts = ((title or "").lower(), 3.0), ((summary or "").lower(), 2.0), ((body or "")[:1500].lower(), 1.0)
    topics = {name: sum(weight * min(_count(words, part), 3) for part, weight in parts) for name, words in _TOPIC_WORDS.items()}
    for name in topics:           # the website was listed under this subject: a small nudge, never the decision
        if name in (hint or "").lower() or (name == "commodity" and "commodit" in (hint or "").lower()):
            topics[name] += 1.5
    joined = " ".join(p for p, _ in parts)
    return {"topics": topics, "india": _count(_INDIA, joined), "global": _count(_GLOBAL, joined)}


def _pick(items: list, scope_global: bool, topic: str) -> Optional[Destination]:
    scoped = [d for d in items if d.is_global == scope_global]
    exact = next((d for d in scoped if d.subcategory == topic), None)
    if exact:
        return exact
    general = next((d for d in scoped if d.subcategory in ("general", "")), None)
    return general or (scoped[0] if scoped else None)


def _by_keywords(items: list, ev: dict) -> tuple[Optional[Destination], bool, str]:
    """(destination, confident, why)."""
    available = {d.subcategory for d in items if d.subcategory}
    ranked = sorted(((score, name) for name, score in ev["topics"].items() if name in available and score > 0), reverse=True)
    g, i = ev["global"], ev["india"]
    global_story = g >= 2 and g > i
    mixed = g >= 1 and i >= 1 and not (g >= 2 * i or i >= 2 * g)
    if global_story:
        chosen = _pick(items, True, ranked[0][1] if ranked else "general")
    else:
        chosen = _pick(items, False, ranked[0][1] if ranked else "general")
    if chosen is None:
        return None, False, "no matching place"
    top = ranked[0] if ranked else (0, "")
    second = ranked[1][0] if len(ranked) > 1 else 0
    clear_topic = bool(ranked) and top[0] >= 4 and top[0] >= 1.5 * second
    clear_scope = global_story and g >= 3 or (not global_story and not mixed)
    why = f"topic {top[1] or 'none'} ({top[0]:.0f}), India {i} / world {g}"
    # a global story only needs a clear scope: the Global section has few subcategories
    confident = clear_scope and (clear_topic or (global_story and chosen.is_global))
    return chosen, confident, why


def classify(title: str, summary: str, body: str, hint: str = "", use_ai: bool = True) -> Optional[Choice]:
    """The place for this article, or None when the website has no places we can use."""
    items = destinations()
    if not items:
        return None
    ev = evidence(title, summary, body, hint)
    chosen, confident, why = _by_keywords(items, ev)
    if chosen is not None and confident:
        return Choice(chosen, "keywords", why)
    if use_ai and len(items) > 1:
        listed = "\n".join(f"- {d.label}" for d in items)
        answer = ask_json(prompts.DESTINATION_SYSTEM, prompts.destination_user(listed, title, summary, body, hint), 60)
        label = str((answer or {}).get("destination", "")).strip().lower()
        picked = next((d for d in items if d.label.lower() == label), None)
        if picked:
            return Choice(picked, "ai", f"AI chose it; evidence: {why}")
    if chosen is not None:
        return Choice(chosen, "keywords", f"best evidence; {why}")
    fallback = default_destination(items)
    return Choice(fallback, "default", "no clear evidence") if fallback else None


_LABEL_TOPIC = {"indian market": "market", "indian economics": "economy", "indian ipo": "ipo",
                "commodity": "commodity", "currency": "currency", "global": ""}

_SOURCE_HINT_TOPIC = {
    "stocks sector": "market", "stock sector": "market", "stock and sector": "market",
    "indian market": "market", "market": "market",
    "indian economics": "economy", "indian economics and policy": "economy",
    "economics": "economy", "economy": "economy", "economy and policy": "economy",
    "commodity": "commodity", "commodities": "commodity",
    "currency": "currency", "forex": "currency", "indian rupee": "currency",
    "indian ipo": "ipo", "ipo": "ipo",
    "global news": "global", "world news": "global", "global": "global", "world": "global",
}


def _source_topic(source_url: str, category_hint: str = "") -> str:
    """Infer a source section from its configured listing URL, then its configured category label.

    More specific URL paths (commodities, forex, IPO) win over broad market/economy
    paths. Global/world sections remain global even when their path says economy/market.
    """
    path = urlsplit((source_url or "").strip()).path.lower()
    segments = [segment for segment in path.split("/") if segment]
    path_text = " ".join(segments)
    hint = re.sub(r"[^a-z0-9]+", " ", (category_hint or "").lower()).strip()
    hint_topic = _SOURCE_HINT_TOPIC.get(hint, "")

    if any("commodit" in segment for segment in segments):
        return "commodity"
    if any(term in path_text for term in ("forex", "currency", "indian rupee", "rupee")):
        return "currency"
    if any("ipo" in segment for segment in segments):
        return "ipo"
    if any(term in segments for term in ("world", "global", "international")) or hint_topic == "global":
        return "global"
    if any(term in path_text for term in ("economy", "economics", "policy")):
        return "global" if hint_topic == "global" else "economy"
    if any(term in path_text for term in ("market", "markets", "stock", "stocks", "company", "companies",
                                           "corporate-trends", "sector", "equity", "equities")):
        return "global" if hint_topic == "global" else "market"
    return hint_topic


def place_from_source(source_url: str, category_hint: str, title: str = "", summary: str = "",
                      body: str = "") -> Optional[Choice]:
    """Place news according to the source section URL/category before content-based analysis.

    Only an existing destination is selected. If the website has no matching destination,
    return None so the normal AI/content-based classifier can remain the fallback.
    """
    topic = _source_topic(source_url, category_hint)
    if not topic:
        return None
    items = destinations()
    if not items:
        return None

    if topic == "global":
        chosen = _pick(items, True, "general")
    else:
        chosen = next((d for d in items if not d.is_global and d.subcategory == topic), None)
        if chosen is None:
            # Support installations whose category table uses a direct category name
            # rather than India + a subcategory.
            aliases = {
                "market": ("market", "indian market", "stocks sector", "stock sector", "stocks and sector"),
                "economy": ("economy", "economics", "indian economics", "indian economics and policy"),
                "commodity": ("commodity", "commodities"),
                "currency": ("currency", "forex"),
                "ipo": ("ipo", "indian ipo"),
            }
            accepted = aliases.get(topic, ())
            chosen = next((d for d in items if not d.subcategory and
                           re.sub(r"[^a-z0-9]+", " ", d.category.lower()).strip() in accepted), None)
    if chosen is None:
        return None

    detail = f"source URL/category mapped to {topic}"
    if source_url:
        detail += f" from {source_url[:180]}"
    return Choice(chosen, "source_url", detail)


def place(label: str, title: str, summary: str, body: str, hint: str = "") -> Optional[Choice]:
    """The place for the category the combined AI request returned (task 3): no extra AI call.

    Global is the world section; the three Indian categories are the India section with that topic;
    Commodity and Currency go where the story's own geography points. With no usable label the
    keyword / AI classification above decides.
    """
    items = destinations()
    if not items:
        return None
    key = (label or "").strip().lower()
    if key not in _LABEL_TOPIC:
        return classify(title, summary, body, hint)
    ev = evidence(title, summary, body, hint)
    if key == "global":
        scope_global = True
    elif key in ("commodity", "currency"):
        # "Rupee … despite a hawkish Fed" is an Indian story; only clearly foreign ones go to the world section
        scope_global = ev["global"] >= 2 and ev["global"] >= 3 * ev["india"]
    else:
        scope_global = False
    topic = _LABEL_TOPIC[key]
    if not topic:       # Global: the story's own subject when the world section has such a subcategory
        available = {d.subcategory for d in items if d.is_global}
        ranked = sorted(((score, name) for name, score in ev["topics"].items() if name in available and score > 0), reverse=True)
        topic = ranked[0][1] if ranked else "general"
    chosen = _pick(items, scope_global, topic)
    if chosen is None:
        return classify(title, summary, body, hint)
    return Choice(chosen, "analysis", f"AI category: {label.strip()}")


def save_default(label: str, user_id: Optional[int] = None) -> None:
    if label and label.lower() not in {d.label.lower() for d in destinations(refresh=True)}:
        raise ValueError("That is not a place the website files news under")
    if not settings_service.set(DEFAULT_SETTING, label or "", "Default place for news that cannot be placed", user_id):
        raise RuntimeError("Failed to save the default place")
