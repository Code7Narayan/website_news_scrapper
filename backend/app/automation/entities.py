"""
Stock / company / sector / category assignment from the existing master tables.

Candidates only ever come from the `stocks` table. They are found by strict
name/symbol matching and, when AI is available, confirmed by it; the AI can
only choose from the candidates, never add one. When in doubt nothing is
assigned.
"""

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Optional

from sqlalchemy import text

from app.ai import prompts
from app.automation.ai import ask_json
from app.database import get_db_session
from app.services.stock_sector_mapper import _SECTOR_SYNONYMS, _clean_company_name, stock_sector_mapper
from app.services.settings_service import settings_service
from app.utils.logger import get_logger

logger = get_logger(__name__)

MAX_RELATED = 6

# well-known short names, applied only when the symbol exists in `stocks`
_ALIASES = {
    "RELIANCE": ["RIL"], "SBIN": ["SBI", "State Bank of India"], "HINDUNILVR": ["HUL", "Hindustan Unilever"],
    "LT": ["L&T", "Larsen & Toubro", "Larsen and Toubro"], "INFY": ["Infosys"], "TCS": ["Tata Consultancy"],
    "BHARTIARTL": ["Airtel", "Bharti Airtel"], "MARUTI": ["Maruti Suzuki", "Maruti"], "M&M": ["Mahindra & Mahindra"],
    "HDFCBANK": ["HDFC Bank"], "ICICIBANK": ["ICICI Bank"], "AXISBANK": ["Axis Bank"], "KOTAKBANK": ["Kotak Mahindra Bank"],
    "SUNPHARMA": ["Sun Pharma"], "DRREDDY": ["Dr Reddy's", "Dr. Reddy's"], "HCLTECH": ["HCLTech", "HCL Tech"],
    "ULTRACEMCO": ["UltraTech"], "POWERGRID": ["Power Grid"], "INDIGO": ["IndiGo"], "MEDANTA": ["Medanta"],
    "NYKAA": ["Nykaa"], "ETERNAL": ["Zomato"], "PAYTM": ["Paytm"], "POLICYBZR": ["Policybazaar"],
    "SBILIFE": ["SBI Life"], "SBICARD": ["SBI Card", "SBI Cards"], "HDFCLIFE": ["HDFC Life"], "HDFCAMC": ["HDFC AMC"],
    "ICICIGI": ["ICICI Lombard"], "BSE": ["BSE shares", "BSE stock", "BSE Ltd"], "MCX": ["MCX shares", "MCX stock"],
    "GRASIM": ["Grasim"], "SIGNATURE": ["Signature Global", "Signatureglobal"], "GICRE": ["GIC Re"],
}

# uppercase words that are also listed symbols or finance shorthand
_ACRONYMS = frozenset(
    "NSE BSE IPO FPO OFS GDP CPI WPI RBI SEBI FII FIIS DII CEO CFO CMD USD INR EUR YOY QOQ MOM PAT PBT EBITDA GST "
    "ETF NFO SIP AUM NAV EPS ROE ROCE NPA GNPA NCLT NCD QIP LIC IT AI EV US UK UAE EU FY Q1 Q2 Q3 Q4 MD CAGR MCX "
    "NIFTY SENSEX BANK THE AND FOR NEW ALL INDIA RS CR PSU MSME FDI FPI KEY TOP BUY SELL HOLD CASH GOLD OIL GAS "
    "AGM EGM ESOP TDS ITR UPI NRI HNI MF SME UNDEFINED".split()
)

# single-word company names that are ordinary words in headlines
_COMMON_WORDS = frozenset(
    "focus global capital star prime trend future ideal super national bharat modern orient premium best first "
    "action sun page time value alpha delta apex vision summit crest insight emerald royal info power energy "
    "state market gold silver max shine active bliss grand unique master leader asian".split()
)

# a two-word short form ("Max Healthcare") is only used when neither word is this vague
_VAGUE_FIRST = frozenset(
    "the indian india national global new united central south north east west general premier modern standard "
    "state bharat international universal asian royal life power star capital first".split()
)
_VAGUE_SECOND = frozenset(
    "and of the insurance finance services industries industry india limited bank capital group enterprises holdings "
    "infrastructure technologies engineering energy power products company development investment investments "
    "international exchange mills works".split()
)
# broking houses are usually quoted as the analyst, not the subject
_BROKERS = frozenset(
    ["motilal oswal", "nirmal bang", "anand rathi", "emkay global", "prabhudas lilladher", "systematix corporate",
     "nuvama wealth", "jm financial", "geojit financial", "choice international"]
)

# unlisted institutions whose names contain a listed company's name
_NOT_COMPANIES = re.compile(
    r"\b(reserve bank of india|securities and exchange board of india|national stock exchange of india|"
    r"insurance regulatory and development authority of india|competition commission of india|"
    r"government of india|supreme court of india|export[- ]import bank of india)\b",
    re.IGNORECASE,
)
# a fund house named before a fund ("ITI Flexi Cap", "SBI Funds") is not the listed company
_FUND_HOUSE = re.compile(
    r"(?:\b[A-Z][\w&]*\s+){1,2}(?=(?:[Mm]utual [Ff]unds?\b|MF\b|Funds\b|[Ff]lexi[- ]?[Cc]ap\b|"
    r"(?:[Ss]mall|[Mm]id|[Ll]arge|[Mm]ulti)[- ]?[Cc]ap [Ff]und))"
)
# headlines about the market or a basket of shares have no single subject
_ROUNDUP = re.compile(
    r"\b(sensex|nifty\w*|d-street|market wrap|closing bell|market pulse|market today|stock market (today|live)|"
    r"stocks? to (buy|watch|trade)|top (gainers|losers|picks|stocks)|gainers and losers|\d+ stocks)\b",
    re.IGNORECASE,
)
# "Canara Bank Securities said ..." quotes the broking arm, not the listed company
_BROKING_ARM = re.compile(r"\s+(Securities|Institutional Equities|Broking)\b")
_LINKING = re.compile(r"\b(from|in|with|to|of|for|by)\s+(the\s+)?$", re.IGNORECASE)

@dataclass
class Stock:
    id: int
    symbol: str
    name: str
    sector: str
    clean: str
    variants: tuple = ()      # cleaned name forms searched for
    terms: tuple = ()         # exact-case symbol and aliases


@dataclass
class Candidate:
    symbol: str
    name: str
    sector: str
    score: int
    in_title: bool
    position: int = -1        # where the headline first names it
    linked: bool = False      # named as the other party ("... from X")


@dataclass
class Mapping:
    primary: Optional[dict] = None
    related: list = field(default_factory=list)
    sector: str = ""
    method: str = "none"

    def to_dict(self) -> dict:
        return asdict(self)

    def all_stocks(self) -> list[dict]:
        return ([self.primary] if self.primary else []) + list(self.related)


def _prepare(stocks: list[Stock]) -> list[Stock]:
    """Work out, once per stock list, how each company may be written."""
    bases = [s.clean[4:] if s.clean.startswith("the ") else s.clean for s in stocks]
    prefixes = Counter(" ".join(b.split()[:2]) for b in bases)
    for stock, base in zip(stocks, bases):
        names = [stock.clean, base]
        words = base.split()
        if len(words) >= 3:
            if words[-1] in ("company", "india") and words[-2] not in ("of", "and"):
                names.append(" ".join(words[:-1]))
            prefix = " ".join(words[:2])
            if (words[0] not in _VAGUE_FIRST and words[1] not in _VAGUE_SECOND and len(prefix) >= 8
                    and prefixes[prefix] == 1 and prefix not in _BROKERS):
                names.append(prefix)
        stock.variants = tuple(dict.fromkeys(n for n in names if len(n) >= 4))
        terms = list(_ALIASES.get(stock.symbol, []))
        symbol = stock.symbol
        # "APEX" alone does not identify "Apex Frozen Foods"
        generic = len(words) > 1 and symbol.lower() == words[0]
        if len(symbol) >= 3 and symbol.isupper() and symbol not in _ACRONYMS and not generic:
            terms.append(symbol)
        stock.terms = tuple(terms)
    return stocks


def load_stocks() -> list[Stock]:
    with get_db_session() as session:
        rows = session.execute(text("SELECT id, Symbol, name, Sector FROM stocks WHERE status = 'active'")).fetchall()
    return _prepare([
        Stock(r[0], r[1].strip(), (r[2] or "").strip(), (r[3] or "").strip(), _clean_company_name(r[2] or ""))
        for r in rows if r[1] and r[1].strip().upper() != "UNDEFINED"
    ])


def _normalise(value: str) -> str:
    value = (value or "").lower().replace("&", " and ")
    value = re.sub(r"[^\w\s]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return f" {value} "


def _exact(value: str, term: str) -> list[tuple[int, int]]:
    return [m.span() for m in re.finditer(rf"(?<![\w&-]){re.escape(term)}(?![\w&-])", value)]


def _name_spans(value: str, normalised: str, name: str) -> list[tuple[int, int]]:
    if f" {name} " not in normalised:
        return []
    if " " not in name:
        if name in _COMMON_WORDS:
            return []
        # one-word names must appear capitalised, as a proper noun
        return _exact(value, name.capitalize()) + _exact(value, name.upper())
    words = [w for w in name.split() if w != "and"]
    pattern = r"(?<!\w)" + r"(?:\s+(?:and|And)\s+|[\s\-.&'’]+)".join(re.escape(w) for w in words) + r"(?!\w)"
    spans = []
    for match in re.finditer(pattern, value, re.IGNORECASE):
        parts = re.findall(r"[A-Za-z0-9]+", match.group())
        if all(p[0].isupper() or p[0].isdigit() or p.lower() in ("of", "and", "the", "s") for p in parts):
            spans.append(match.span())
    return spans


def _mentions(value: str, stocks: list[Stock]) -> list[tuple[int, int, str]]:
    """Company mentions in a text; where they overlap, the longest name wins."""
    normalised = _normalise(value)
    found: dict[tuple[int, int], set] = {}
    for stock in stocks:
        for name in stock.variants:
            for span in _name_spans(value, normalised, name):
                found.setdefault(span, set()).add(stock.symbol)
        for term in stock.terms:
            if term in value:
                for span in _exact(value, term):
                    found.setdefault(span, set()).add(stock.symbol)
    taken: list[tuple[int, int, str]] = []
    for (start, end), symbols in sorted(found.items(), key=lambda kv: (kv[0][0] - kv[0][1], kv[0][0])):
        if any(start < b and a < end for a, b, _ in taken):
            continue
        # the same words naming two companies identify neither
        taken.append((start, end, next(iter(symbols)) if len(symbols) == 1 else ""))
    return sorted(t for t in taken if t[2] and not _BROKING_ARM.match(value, t[1]))


def find_candidates(title: str, summary: str, body: str, stocks: list[Stock]) -> list[Candidate]:
    if stocks and not stocks[0].variants:
        _prepare(stocks)
    fields = [_FUND_HOUSE.sub(" | ", _NOT_COMPANIES.sub(" | ", v or "")) for v in (title, summary, (body or "")[:6000])]
    mentions = [_mentions(value, stocks) for value in fields]
    by_symbol = {s.symbol: s for s in stocks}
    candidates = []
    for symbol in {m[2] for group in mentions for m in group}:
        in_title, in_summary, in_body = (sum(1 for m in group if m[2] == symbol) for group in mentions)
        if not (in_title or in_summary or in_body >= 2):
            continue
        position = next((m[0] for m in mentions[0] if m[2] == symbol), -1)
        stock = by_symbol[symbol]
        candidates.append(Candidate(
            symbol, stock.name, stock.sector, (10 if in_title else 0) + (4 if in_summary else 0) + min(in_body, 5),
            bool(in_title), position, position > 0 and bool(_LINKING.search(fields[0][:position])),
        ))
    return sorted(candidates, key=lambda c: (-c.score, c.symbol))[:15]


def _entry(c: Candidate) -> dict:
    return {"symbol": c.symbol, "name": c.name, "sector": c.sector}


def _pick_primary(title: str, candidates: list[Candidate]) -> Optional[Candidate]:
    """The one company a headline is about, or None when that is not clear."""
    titled = sorted((c for c in candidates if c.in_title), key=lambda c: c.position)
    if not titled:
        return None
    leads = titled[0].position <= 3
    if len(titled) == 1:
        broad = bool(_ROUNDUP.search(title) or len(re.findall(r",\s", title)) >= 2 or re.search(r"\bstocks\b", title, re.I))
        return titled[0] if leads or not broad else None
    # "X bags order from Y": X is the subject
    return titled[0] if leads and all(c.linked for c in titled[1:]) else None


_GENERIC_SECTOR_WORDS = frozenset({"industries", "industry", "others", "products", "services", "derived materials"})


def _sector_from_text(title: str) -> str:
    try:
        with get_db_session() as session:
            sectors = [r[0] for r in session.execute(text("SELECT name FROM sectors WHERE status = 'active'")).fetchall()]
    except Exception as exc:
        logger.warning(f"Could not read sectors: {exc}")
        return ""
    haystack = _normalise(title)
    hits = []
    for name in sectors:
        if name.strip().lower() in _GENERIC_SECTOR_WORDS:
            continue
        words = {_normalise(name)} | {_normalise(s) for s in _SECTOR_SYNONYMS.get(name.lower(), [])}
        if any(len(w.strip()) >= 4 and w.strip() not in _GENERIC_SECTOR_WORDS and w in haystack for w in words):
            hits.append(name)
    return hits[0] if len(hits) == 1 else ""


def identify(title: str, summary: str, body: str, use_ai: bool = True,
             stocks: Optional[list[Stock]] = None) -> Mapping:
    stocks = load_stocks() if stocks is None else stocks
    candidates = find_candidates(title, summary, body, stocks)
    mapping = Mapping()
    by_symbol = {c.symbol: c for c in candidates}
    answer = None
    if candidates and use_ai:
        listed = "\n".join(f"{c.symbol} - {c.name}" for c in candidates)
        answer = ask_json(prompts.ENTITY_SYSTEM, prompts.entity_user(title, summary, body, listed), 300)
    if answer is not None and "related" in answer:
        primary = str(answer.get("primary") or "").upper()
        if primary in by_symbol:
            mapping.primary = _entry(by_symbol[primary])
        related = [str(s).upper() for s in answer.get("related") or []]
        mapping.related = [_entry(by_symbol[s]) for s in dict.fromkeys(related) if s in by_symbol and s != primary][:MAX_RELATED]
        mapping.method = "ai-confirmed"
    elif candidates:
        chosen = _pick_primary(title, candidates)
        if chosen:
            mapping.primary = _entry(chosen)
        mapping.related = [_entry(c) for c in candidates
                           if (c.in_title or c.score >= 6) and c is not chosen][:MAX_RELATED]
        mapping.method = "strict-match"
    if mapping.primary:
        mapping.sector = mapping.primary["sector"]
    else:
        shared = {s["sector"] for s in mapping.related if s["sector"]}
        if len(shared) == 1 and len(mapping.related) > 1:
            mapping.sector = shared.pop()
        elif not _ROUNDUP.search(title) and len(mapping.related) <= 1:
            # a stray word in a summary or a market wrap is not a sector story
            mapping.sector = _sector_from_text(title)
    return mapping


def _resolve_stock(name: str, stocks: list[Stock], candidates: list[Candidate]) -> Optional[Stock]:
    """The listed stock a company name from the AI refers to, or None. The AI can never add a stock."""
    wanted = _normalise(_clean_company_name(name or ""))
    raw = (name or "").strip()
    if not wanted.strip():
        return None
    if stocks and not stocks[0].variants:
        _prepare(stocks)
    by_symbol = {s.symbol.upper(): s for s in stocks}
    if raw.upper() in by_symbol:
        return by_symbol[raw.upper()]
    exact = [s for s in stocks if any(_normalise(v) == wanted for v in (s.clean, *s.variants))
             or raw in s.terms]
    if len(exact) == 1:
        return exact[0]
    # a company already found in the text whose name contains, or is contained in, the answer
    listed = {c.symbol for c in candidates}
    def related(stock: Stock) -> bool:
        for form in (stock.clean, *stock.variants):
            form = _normalise(form).strip()
            if len(form) >= 4 and (f" {form} " in wanted or wanted.strip() in form):
                return True
        return False

    loose = [s for s in stocks if s.symbol in listed and related(s)]
    return loose[0] if len(loose) == 1 else None


def _sector_name(label: str) -> str:
    """The `sectors` table name a sector label from the AI means, or ''."""
    label = (label or "").strip().lower()
    if not label:
        return ""
    try:
        with get_db_session() as session:
            names = [r[0] for r in session.execute(text("SELECT name FROM sectors WHERE status = 'active'")).fetchall()]
    except Exception as exc:
        logger.warning(f"Could not read sectors: {exc}")
        return ""
    for name in names:
        words = {name.lower(), *(w.lower() for w in _SECTOR_SYNONYMS.get(name.lower(), []))}
        if label in words or any(len(w) >= 4 and (w in label or label in w) for w in words):
            return name
    return ""


def from_analysis(category: str, stock: str, sector: str, title: str, summary: str, body: str,
                  stocks: Optional[list[Stock]] = None, *, allow_all_indian: bool = False) -> Mapping:
    """Stock and sector from the combined AI answer.

    When `allow_all_indian` is False (legacy mode), only "Indian Market" is mapped.
    When `allow_all_indian` is True, Indian IPO, Economics, Commodity, and Currency stories
    also resolve explicitly mentioned listed companies (excluding general index/macro wraps).
    """
    mapping = Mapping(method="analysis")
    allowed = (
        ("Indian Market", "Indian IPO", "Indian Economics", "Commodity", "Currency", "India")
        if allow_all_indian
        else ("Indian Market",)
    )
    if category not in allowed:
        return mapping
    stocks = load_stocks() if stocks is None else stocks
    candidates = find_candidates(title, summary, body, stocks)
    chosen = _resolve_stock(stock, stocks, candidates)
    if not chosen and allow_all_indian and candidates and not _ROUNDUP.search(title):
        picked = _pick_primary(title, candidates)
        if picked:
            chosen = next((s for s in stocks if s.symbol == picked.symbol), None)
    if chosen:
        mapping.primary = {"symbol": chosen.symbol, "name": chosen.name, "sector": chosen.sector}
    mapping.related = [_entry(c) for c in candidates
                       if (c.in_title or c.score >= 6) and (not chosen or c.symbol != chosen.symbol)][:MAX_RELATED]
    if mapping.primary:
        mapping.sector = mapping.primary["sector"]
    else:
        mapping.sector = _sector_name(sector)
        if not mapping.sector:
            shared = {r["sector"] for r in mapping.related if r["sector"]}
            if len(shared) == 1 and len(mapping.related) > 1:
                mapping.sector = shared.pop()
    return mapping


def from_symbols(primary: str, related: list[str], sector: str = "") -> Mapping:
    """A mapping chosen by the operator. Unknown symbols are rejected."""
    stocks = {s.symbol.upper(): s for s in load_stocks()}
    def lookup(symbol: str) -> dict:
        stock = stocks.get(symbol.strip().upper())
        if not stock:
            raise ValueError(f"Unknown or inactive stock symbol: {symbol}")
        return {"symbol": stock.symbol, "name": stock.name, "sector": stock.sector}
    mapping = Mapping(method="manual")
    if primary.strip():
        mapping.primary = lookup(primary)
    mapping.related = [lookup(s) for s in related if s.strip() and s.strip().upper() != primary.strip().upper()][:MAX_RELATED]
    mapping.sector = sector.strip() or (mapping.primary or {}).get("sector", "")
    return mapping


def _sector_id(session, label: str) -> Optional[int]:
    if not label:
        return None
    for name in [label, *_SECTOR_SYNONYMS.get(label.lower(), [])]:
        row = session.execute(
            text("SELECT id FROM sectors WHERE LOWER(name) = LOWER(:n) AND status = 'active' LIMIT 1"), {"n": name}
        ).fetchone()
        if row:
            return row[0]
    return None


def apply(slug: str, mapping: Mapping, replace: bool = False) -> dict:
    """Write stock_id / sector_id / stock_symbol on the website row (existing columns)."""
    if not replace and not settings_service.get_bool("stock_sector_auto_assign", True):
        return {"stock_id": None, "sector_id": None, "disabled": True}
    if replace:
        with get_db_session() as session:
            session.execute(text("UPDATE news SET stock_id = NULL, sector_id = NULL, stock_symbol = NULL WHERE slug = :s"),
                            {"s": slug})
    stock_id = sector_id = None
    if mapping.primary:
        stock_id, sector_id = stock_sector_mapper.assign(
            symbol=mapping.primary["symbol"], company_name=mapping.primary["name"], news_slug=slug)
    if mapping.sector and (sector_id is None or replace):
        with get_db_session() as session:
            resolved = _sector_id(session, mapping.sector)
            if resolved:
                session.execute(text("UPDATE news SET sector_id = :i WHERE slug = :s"), {"i": resolved, "s": slug})
                sector_id = resolved
    return {"stock_id": stock_id, "sector_id": sector_id}


def related_line(mapping: Mapping) -> str:
    stocks = mapping.all_stocks()
    if not stocks:
        return ""
    return "Stocks in focus: " + ", ".join(f"{s['name']} ({s['symbol']})" for s in stocks) + "."


def search_stocks(query: str, limit: int = 20) -> list[dict]:
    like = f"%{query.strip()}%"
    with get_db_session() as session:
        rows = session.execute(
            text("SELECT Symbol, name, Sector FROM stocks WHERE status = 'active' AND (Symbol LIKE :q OR name LIKE :q) "
                 "ORDER BY (Symbol = :exact) DESC, name LIMIT :n"),
            {"q": like, "exact": query.strip(), "n": int(limit)},
        ).fetchall()
    return [{"symbol": r[0], "name": r[1], "sector": r[2]} for r in rows]
