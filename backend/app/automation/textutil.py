"""Pure text/URL helpers (no I/O)."""

import hashlib
import re
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING = re.compile(
    r"^(utm_.*|fbclid|gclid|igshid|mc_cid|mc_eid|cmpid|ref|ref_src|from|source|ito|ns_.*)$",
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in into is it its of on or that the "
    "this to was were will with after before over under says said today news live update updates".split()
)


def db_safe(value: str) -> str:
    """Existing tables use utf8 (3-byte); drop NULs and 4-byte characters."""
    if not value:
        return ""
    return "".join(c for c in value if c != "\x00" and ord(c) <= 0xFFFF and not 0xD800 <= ord(c) <= 0xDFFF)


def clean_space(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def canonical_url(url: str) -> str:
    parts = urlsplit((url or "").strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)])
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "ignore")).hexdigest()


def content_fingerprint(text: str) -> str:
    return sha256(re.sub(r"[^a-z0-9]+", "", (text or "").lower()))


def tokens(value: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", (value or "").lower())
    return [w for w in words if w not in _STOPWORDS]


def similarity(a: str, b: str) -> float:
    """0..1 similarity of two headlines/summaries."""
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return 0.0
    common = len(ta & tb)
    jaccard = common / len(ta | tb)
    containment = common / min(len(ta), len(tb)) if min(len(ta), len(tb)) >= 5 else 0.0
    sequence = SequenceMatcher(None, " ".join(tokens(a)), " ".join(tokens(b)), autojunk=False).ratio()
    return max(jaccard, 0.85 * containment, sequence if common >= 3 else sequence * 0.5)


_GENERIC_CAPS = frozenset(
    "q1 q2 q3 q4 fy profit loss revenue sales net gross result results share shares stock stocks market markets "
    "price target buy sell hold ipo india indian nifty sensex bse nse today live update news up down rises rise "
    "falls fall gains gain jumps jump drops drop surges surge slips slip crore lakh rs inr usd percent order "
    "deal board dividend bonus split fund raise yoy qoq december january february march april may june july "
    "august september october november monday tuesday wednesday thursday friday here why how what check "
    "should you your this these that company companies ltd limited bank sector investors analysts".split()
)


def _entities(headline: str) -> set:
    return {
        w.lower() for w in re.findall(r"\b[A-Z][A-Za-z&]{1,}\b", headline or "")
        if w.lower() not in _GENERIC_CAPS and w.lower() not in _STOPWORDS
    }


def key_facts(text: str) -> set:
    """Figures and proper names: what stays the same when two outlets word one story differently."""
    flat = (text or "").replace(",", "")
    numbers = {n for n in re.findall(r"\d+(?:\.\d+)?", flat) if not (n.isdigit() and int(n) <= 12)}
    return numbers | _entities(text)


def fact_overlap(a: str, b: str) -> float:
    """Share of the smaller fact set that the other text also has (0 when either has too few facts)."""
    fa, fb = key_facts(a), key_facts(b)
    if min(len(fa), len(fb)) < 3:
        return 0.0
    return len(fa & fb) / min(len(fa), len(fb))


def headline_similarity(a: str, b: str) -> float:
    """`similarity`, discounted when two templated headlines name different subjects or figures."""
    # a shared column title ("Broker's Call: ...") says nothing about the story
    head_a, colon_a, rest_a = (a or "").partition(":")
    head_b, colon_b, rest_b = (b or "").partition(":")
    if colon_a and colon_b and len(head_a) <= 40 and rest_a.strip() and rest_b.strip() \
            and tokens(head_a) == tokens(head_b) and tokens(rest_a) != tokens(rest_b):
        a, b = rest_a.strip(), rest_b.strip()
    score = similarity(a, b)
    if score >= 0.97:
        return score
    ea, eb = _entities(a), _entities(b)
    if ea and eb and not (ea & eb):
        score *= 0.6
    na = set(re.findall(r"\d+(?:\.\d+)?", (a or "").replace(",", "")))
    nb = set(re.findall(r"\d+(?:\.\d+)?", (b or "").replace(",", "")))
    if na and nb and not (na & nb):
        score *= 0.8
    return score


def unsupported_numbers(source: str, output: str) -> list[str]:
    """Figures in `output` that do not occur anywhere in `source` (invented or derived)."""
    def numbers(value: str) -> set:
        found = re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d)", "", value or ""))
        return {n.rstrip("0").rstrip(".") if "." in n else n.lstrip("0") or "0" for n in found}

    known = numbers(source)
    return sorted(n for n in numbers(output) - known if not (n.isdigit() and int(n) <= 12))


def copy_overlap(source: str, output: str, size: int = 8) -> float:
    """Share of `size`-word runs in `output` that appear verbatim in `source`."""
    def shingles(value: str) -> list[tuple]:
        words = re.findall(r"[a-z0-9]+", (value or "").lower())
        return [tuple(words[i:i + size]) for i in range(len(words) - size + 1)]

    produced = shingles(output)
    if not produced:
        return 0.0
    original = set(shingles(source))
    return sum(1 for s in produced if s in original) / len(produced)


def truncate_words(value: str, limit: int) -> str:
    value = clean_space(value)
    if len(value) <= limit:
        return value
    cut = value[: max(0, limit - 1)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"
