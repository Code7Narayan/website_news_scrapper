"""
Where a finished article goes on the website.

The website files news by a section (a `categories` row such as India or Global)
and a `subcategory` text on the `news` row (market, economy, ipo, ...). The valid
places are read from how the website already files its own news, so nothing new
is created and no category is guessed. Every article is placed from its own
content; the website it came from is only a hint.

  1. the category the combined AI request already returned (Global, Indian Market,
     Indian Economics, Indian IPO, Commodity, Currency) is mapped to a real place: `place()`
  2. without it (older items): keyword evidence in the headline, summary and opening
  3. when that is not clear enough, the AI chooses from the real list of places
  4. otherwise the default place (a setting; India > general unless changed)
"""

import re
import time
from dataclasses import dataclass
from typing import Optional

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
