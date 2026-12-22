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
from dataclasses import dataclass, field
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
    "banking": ("bank", "banks", "nbfc", "lender", "loan", "loans", "deposit", "npa", "credit growth", "banking",
                "rbi", "monetary policy", "repo rate", "financial services", "interest rate", "interest rates"),
    "corporate": ("acquisition", "merger", "joint venture", "order win", "contract", "partnership", "expansion",
                  "plant", "factory", "board", "ceo", "md", "stake", "subsidiary", "corporate", "capex", "launch"),
    "technology": ("artificial intelligence", "software", "semiconductor", "cloud", "startup", "cybersecurity", "chip", "chips",
                   "tech", "technology", "data centre", "gpu", "it services", "saas"),
    "earnings": ("net profit", "quarterly results", "q1", "q2", "q3", "q4", "revenue", "ebitda", "earnings", "dividend", "results"),
    "business": ("company", "business", "revenue", "sales", "deal", "layoffs", "restructuring", "supply chain"),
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


# ══════════════════════════════════════════════════════════════════════
# Multi-category & multi-subcategory classification + NSE default logic
# ══════════════════════════════════════════════════════════════════════

@dataclass
class CategoryRow:
    id: int
    name: str
    slug: str
    parent_id: int = 0


@dataclass
class CategoryAssignment:
    category_id: int
    category: str
    subcategory: str = ""
    sub_category_id: Optional[int] = None
    is_primary: bool = False
    assignment_source: str = "auto"

    @property
    def label(self) -> str:
        return f"{self.category} › {self.subcategory}" if self.subcategory else self.category

    def key(self) -> tuple[int, str]:
        return (self.category_id, _clean_sub(self.subcategory))

    def to_dict(self) -> dict:
        return {
            "category_id": self.category_id,
            "category": self.category,
            "subcategory": self.subcategory,
            "sub_category_id": self.sub_category_id,
            "is_primary": self.is_primary,
            "assignment_source": self.assignment_source,
            "label": self.label,
        }


@dataclass
class ClassificationResult:
    assignments: list[CategoryAssignment] = field(default_factory=list)
    status: str = "classified"       # classified | fallback | nse_default | uncertain
    error: str = ""
    method: str = "ai"               # ai | deterministic | nse_default | hybrid

    def primary(self) -> Optional[CategoryAssignment]:
        return next((a for a in self.assignments if a.is_primary), self.assignments[0] if self.assignments else None)


_NSE_SOURCES = ("nse", "nse_pdf", "nse-filings", "nse_filings", "nseindia")


def is_nse_source(source_id: str = "", source_name: str = "", source_url: str = "",
                  announcement_type: str = "") -> bool:
    """Identify NSE-originated news using the project's actual source signals."""
    sid = (source_id or "").strip().lower()
    sname = (source_name or "").strip().lower()
    surl = (source_url or "").strip().lower()
    atype = (announcement_type or "").strip().lower()
    if sid in _NSE_SOURCES or sid.startswith("nse"):
        return True
    if "nseindia.com" in surl:
        return True
    if sname.startswith("nse") or "national stock exchange" in sname:
        return True
    # Legacy/NSE PDF pipeline rows in scraped_pdfs do not use the 'wf1|' prefix
    if atype and not atype.startswith("wf1|"):
        return True
    return False


def load_taxonomy() -> list[CategoryRow]:
    """Read active categories from the database without inventing or modifying rows."""
    try:
        with get_db_session() as session:
            rows = session.execute(
                text("SELECT id, name, slug, COALESCE(parent_id, 0) FROM categories WHERE status = 'active' ORDER BY id")
            ).fetchall()
        return [CategoryRow(int(r[0]), str(r[1] or "").strip(), str(r[2] or "").strip().lower(), int(r[3] or 0))
                for r in rows if r[1]]
    except Exception as exc:
        logger.warning(f"Could not load categories taxonomy: {exc}")
        return []


def _norm_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _find_category(taxonomy: list[CategoryRow], *, category_id: Optional[int] = None,
                   name: str = "", slug: str = "") -> Optional[CategoryRow]:
    if category_id is not None:
        match = next((c for c in taxonomy if c.id == int(category_id)), None)
        if match:
            return match
        return None
    if slug:
        s = slug.strip().lower()
        match = next((c for c in taxonomy if c.slug == s), None)
        if match:
            return match
    n = _norm_name(name)
    if not n:
        return None
    for c in taxonomy:
        if _norm_name(c.name) == n or _norm_name(c.slug) == n:
            return c
    return None


def _find_sub_category_id(taxonomy: list[CategoryRow], subcategory: str,
                          parent_id: Optional[int] = None) -> Optional[int]:
    sub = _norm_name(subcategory)
    if not sub:
        return None
    # Prefer child row under parent_id, then exact topic row
    if parent_id:
        child = next((c for c in taxonomy if c.parent_id == parent_id and _norm_name(c.name) == sub), None)
        if child:
            return child.id
    exact = next((c for c in taxonomy if _norm_name(c.name) == sub), None)
    if exact:
        return exact.id
    aliases = {
        "banking and finance": ("banking", "banking finance"),
        "corporate": ("earnings", "corporate"),
        "business": ("market", "economy", "business"),
    }
    for alias in aliases.get(sub, ()):
        found = next((c for c in taxonomy if _norm_name(c.name) == alias), None)
        if found:
            return found.id
    return None


def resolve_assignment(taxonomy: list[CategoryRow], *, category_id: Optional[int] = None,
                       category_name: str = "", subcategory: str = "",
                       sub_category_id: Optional[int] = None,
                       is_primary: bool = False, source: str = "auto") -> Optional[CategoryAssignment]:
    """Resolve and validate a (category, subcategory) pair against the database taxonomy."""
    if not taxonomy:
        return None
    sub_clean = _clean_sub(subcategory)
    cat_row: Optional[CategoryRow] = None

    if category_id is not None:
        cat_row = _find_category(taxonomy, category_id=category_id)
        if cat_row is None:
            return None
    else:
        norm_cat = _norm_name(category_name)
        cat_row = _find_category(taxonomy, name=category_name)
        if cat_row is None:
            # Map canonical labels to existing DB categories without creating new ones
            canonical_slugs = {
                "india market": ("india-market", "india", "market"),
                "indian market": ("india-market", "india", "market"),
                "india": ("india", "india-market"),
                "india economy": ("india-economy", "economy", "india"),
                "indian economics": ("india-economy", "economy", "india"),
                "indian economy": ("india-economy", "economy", "india"),
                "indian ipo": ("india-ipo", "ipo"),
                "india ipo": ("india-ipo", "ipo"),
                "global": ("global", "global-all-news"),
                "global market": ("global", "global-all-news"),
                "commodity": ("india-commodity", "commodity"),
                "commodities": ("india-commodity", "commodity"),
                "currency": ("india-currency", "currency"),
            }
            for candidate_slug in canonical_slugs.get(norm_cat, ()):
                cat_row = _find_category(taxonomy, slug=candidate_slug)
                if cat_row:
                    break
        if cat_row is None:
            return None

    # Validate sub_category_id if explicitly provided
    resolved_sub_id: Optional[int] = None
    if sub_category_id is not None:
        sub_row = _find_category(taxonomy, category_id=sub_category_id)
        if sub_row is None:
            return None
        resolved_sub_id = sub_row.id
        if not sub_clean:
            sub_clean = _clean_sub(sub_row.name)
    elif sub_clean:
        resolved_sub_id = _find_sub_category_id(taxonomy, sub_clean, parent_id=cat_row.id)

    return CategoryAssignment(
        category_id=cat_row.id,
        category=cat_row.name,
        subcategory=sub_clean,
        sub_category_id=resolved_sub_id,
        is_primary=is_primary,
        assignment_source=source,
    )


def deduplicate_assignments(assignments: list[CategoryAssignment]) -> list[CategoryAssignment]:
    """Deduplicate by (category_id, subcategory) while preserving order and primary flag."""
    seen: dict[tuple[int, str], CategoryAssignment] = {}
    for item in assignments:
        k = item.key()
        if k not in seen:
            seen[k] = item
        elif item.is_primary:
            seen[k].is_primary = True
    result = list(seen.values())
    if result and not any(a.is_primary for a in result):
        result[0].is_primary = True
    return result


def nse_default_assignment(taxonomy: list[CategoryRow]) -> Optional[CategoryAssignment]:
    """Mandatory default for NSE-originated news: India Market -> Market (never Global)."""
    for cat_name, sub_name in (
        ("India Market", "market"),
        ("India", "market"),
        ("Market", "market"),
    ):
        found = resolve_assignment(taxonomy, category_name=cat_name, subcategory=sub_name,
                                   is_primary=True, source="nse_default")
        if found and not re.search(r"global|world|international", found.category, re.IGNORECASE):
            return found
    return None


def _taxonomy_prompt_text(taxonomy: list[CategoryRow]) -> str:
    lines = [f"- {c.name} (slug: {c.slug})" for c in taxonomy]
    lines.append("Common subcategories: market, banking, economy, corporate, earnings, ipo, commodity, currency, technology, business")
    return "\n".join(lines)


def _deterministic_assignments(taxonomy: list[CategoryRow], title: str, summary: str, body: str,
                               source_url: str = "", category_hint: str = "") -> list[CategoryAssignment]:
    """Content-first deterministic multi-category classifier (supporting context from source only)."""
    ev = evidence(title, summary, body, category_hint)
    topics = ev["topics"]
    g, i = ev["global"], ev["india"]
    is_global_story = g >= 2 and g > i
    is_india_story = i >= 1 and i >= g

    # Supporting source signal (only when content geography is ambiguous)
    hint_topic = _source_topic(source_url, category_hint)
    if not is_india_story and not is_global_story and hint_topic == "global":
        is_global_story = True

    ranked = sorted(((score, name) for name, score in topics.items() if score >= 2.0), reverse=True)
    # Also allow strong source hint to contribute a topic when content has zero topic hits
    if not ranked and hint_topic and hint_topic != "global":
        ranked = [(2.0, hint_topic)]

    candidates: list[CategoryAssignment] = []
    for idx, (score, topic) in enumerate(ranked[:4]):
        is_primary = idx == 0
        if topic == "commodity":
            a = resolve_assignment(taxonomy, category_name="Commodity", subcategory="commodity",
                                   is_primary=is_primary, source="deterministic")
        elif topic == "currency":
            a = resolve_assignment(taxonomy, category_name="Currency", subcategory="currency",
                                   is_primary=is_primary, source="deterministic")
        elif topic == "ipo":
            cat_name = "Global" if is_global_story else "Indian IPO"
            a = resolve_assignment(taxonomy, category_name=cat_name, subcategory="ipo",
                                   is_primary=is_primary, source="deterministic")
        elif is_global_story:
            sub = "economy" if topic == "economy" else ("business" if topic in ("corporate", "earnings", "business") else "market")
            a = resolve_assignment(taxonomy, category_name="Global", subcategory=sub,
                                   is_primary=is_primary, source="deterministic")
        else:
            if topic in ("economy",):
                a = resolve_assignment(taxonomy, category_name="Indian Economy", subcategory="economy",
                                       is_primary=is_primary, source="deterministic")
            else:
                sub = "banking" if topic == "banking" else ("corporate" if topic in ("corporate", "earnings") else topic)
                a = resolve_assignment(taxonomy, category_name="India Market", subcategory=sub,
                                       is_primary=is_primary, source="deterministic")
        if a:
            candidates.append(a)

    if not candidates and is_global_story and g >= 3:
        a = resolve_assignment(taxonomy, category_name="Global", subcategory="general",
                               is_primary=True, source="deterministic")
        if a:
            candidates.append(a)

    return deduplicate_assignments(candidates)


def classify_multi(
    title: str,
    summary: str,
    body: str,
    *,
    source_id: str = "",
    source_name: str = "",
    source_url: str = "",
    category_hint: str = "",
    source_categories: Optional[list] = None,
    announcement_type: str = "",
    ai_category: str = "",
    ai_categories: Optional[list] = None,
    companies: tuple = (),
    use_ai: bool = True,
) -> ClassificationResult:
    """Automatic multi-category & multi-subcategory classification.

    - NSE-originated news always receives India Market -> Market by default (never Global),
      while preserving any additional valid categories identified by content/AI analysis.
    - Non-NSE news is classified by full content (title, summary, body, entities), with
      AI multi-category classification and deterministic content fallback.
    - Never silently falls back to Global when uncertain; records explicit status & error.
    """
    taxonomy = load_taxonomy()
    if not taxonomy:
        return ClassificationResult([], "uncertain", "No active categories found in database", "none")

    nse = is_nse_source(source_id, source_name, source_url, announcement_type)
    ev = evidence(title, summary, body, category_hint)
    india_clear = nse or (ev["india"] >= 2 and ev["india"] > ev["global"])

    assignments: list[CategoryAssignment] = []
    method = "ai"
    ai_error = ""

    # 1. Use pre-supplied AI multi-categories if available
    if ai_categories:
        for idx, entry in enumerate(ai_categories):
            if isinstance(entry, dict):
                c_name = str(entry.get("category") or "").strip()
                s_name = str(entry.get("subcategory") or "").strip()
                is_prim = bool(entry.get("primary", idx == 0))
            else:
                c_name, s_name, is_prim = str(entry).strip(), "", idx == 0
            resolved = resolve_assignment(taxonomy, category_name=c_name, subcategory=s_name,
                                          is_primary=is_prim, source="ai")
            if resolved:
                if india_clear and re.search(r"global|world|international", resolved.category, re.IGNORECASE):
                    continue
                assignments.append(resolved)

    # 2. Otherwise call AI multi-category classifier if enabled
    if not assignments and use_ai:
        try:
            source_hint_text = category_hint
            if source_categories:
                sc_labels = ", ".join(
                    str(c.get("label") or c.get("category") or "")
                    for c in source_categories if isinstance(c, dict)
                ).strip(", ")
                if sc_labels and sc_labels not in source_hint_text:
                    source_hint_text = f"{source_hint_text} ({sc_labels})".strip() if source_hint_text else sc_labels
            answer = ask_json(
                prompts.MULTI_CATEGORY_SYSTEM,
                prompts.multi_category_user(
                    _taxonomy_prompt_text(taxonomy), title, summary, body,
                    source_name=source_name, source_url=source_url, hint=source_hint_text, companies=companies,
                ),
                max_tokens=220,
            )
            raw_list = (answer or {}).get("assignments") if isinstance(answer, dict) else None
            if isinstance(raw_list, list):
                for idx, entry in enumerate(raw_list):
                    if not isinstance(entry, dict):
                        continue
                    c_name = str(entry.get("category") or "").strip()
                    s_name = str(entry.get("subcategory") or "").strip()
                    is_prim = bool(entry.get("primary", idx == 0))
                    resolved = resolve_assignment(taxonomy, category_name=c_name, subcategory=s_name,
                                                  is_primary=is_prim, source="ai")
                    if resolved:
                        if india_clear and re.search(r"global|world|international", resolved.category, re.IGNORECASE):
                            continue
                        assignments.append(resolved)
            elif answer is None:
                ai_error = "AI multi-category classifier returned no response"
        except Exception as exc:
            ai_error = f"AI classification failed: {exc}"
            logger.warning(ai_error)

    # 3. Also incorporate single ai_category from the 5-in-1 analysis if still empty (unless it's blind Global on Indian content)
    if not assignments and ai_category:
        key = ai_category.strip().lower()
        if not (key == "global" and india_clear):
            if key in _LABEL_TOPIC:
                topic = _LABEL_TOPIC[key] or "general"
                cat_name = "Global" if key == "global" else ai_category
                resolved = resolve_assignment(taxonomy, category_name=cat_name, subcategory=topic,
                                              is_primary=True, source="ai")
                if resolved:
                    assignments.append(resolved)

    # 4. Deterministic content fallback if AI failed or returned nothing valid
    status = "classified"
    if not assignments:
        assignments = _deterministic_assignments(taxonomy, title, summary, body, source_url, category_hint)
        if assignments:
            method = "deterministic"
            status = "fallback"
        elif source_categories:
            for idx, entry in enumerate(source_categories):
                if not isinstance(entry, dict):
                    continue
                resolved = resolve_assignment(
                    taxonomy,
                    category_id=entry.get("category_id"),
                    category_name=entry.get("category", ""),
                    subcategory=entry.get("subcategory", ""),
                    sub_category_id=entry.get("sub_category_id"),
                    is_primary=bool(entry.get("is_primary", idx == 0)),
                    source="source_fallback",
                )
                if resolved:
                    if india_clear and re.search(r"global|world|international", resolved.category, re.IGNORECASE):
                        continue
                    assignments.append(resolved)
            if assignments:
                method = "source_fallback"
                status = "fallback"

    # 5. Enforce NSE mandatory default: India Market -> Market (never Global by default)
    if nse:
        default_nse = nse_default_assignment(taxonomy)
        if default_nse:
            # Remove any accidental Global assignment on NSE unless content is strongly global
            if ev["global"] <= ev["india"]:
                assignments = [a for a in assignments
                               if not re.search(r"global|world|international", a.category, re.IGNORECASE)]
            assignments = deduplicate_assignments([default_nse, *assignments])
            if not any(a.assignment_source != "nse_default" for a in assignments):
                method = "nse_default"
                status = "nse_default"
            else:
                method = "hybrid"

    assignments = deduplicate_assignments(assignments)
    if not assignments:
        reason = ai_error or "Classification uncertain: insufficient content/taxonomy match (not assigned to Global)"
        return ClassificationResult([], "uncertain", reason, "none")

    return ClassificationResult(assignments, status, ai_error if status == "fallback" else "", method)
