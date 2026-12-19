"""
Adding websites: check whether a URL can really be collected, and read a list of
URLs grouped under category headings from a Word document or pasted text.
"""

import io
import re
import zipfile
from typing import Optional
from urllib.parse import urlsplit

from app.automation import config, sources, workflow
from app.automation.extract import looks_like_feed, parse_xml
from app.automation.net import BrowserRenderer, Fetcher, FetchError
from app.automation.textutil import canonical_url, clean_space

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_ARTICLE_PROBES = 10  # Skip a few inaccessible/thin stories before judging a source unusable.
_MAX_XML_BYTES = 5 * 1024 * 1024
_URL = re.compile(r"https?://[^\s<>\"'|]+")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

_PUBLISHERS = {
    "economictimes": "Economic Times", "business-standard": "Business Standard", "cnbctv18": "CNBC TV18",
    "moneycontrol": "Moneycontrol", "bloomberg": "Bloomberg", "livemint": "Mint",
    "thehindubusinessline": "BusinessLine", "financialexpress": "Financial Express",
    "businesstoday": "Business Today", "zeebiz": "Zee Business", "reuters": "Reuters",
    "timesofindia": "Times of India", "hindustantimes": "Hindustan Times",
}


# ── Names ─────────────────────────────────────────────────────────────

def name_for(url: str) -> str:
    """'https://www.moneycontrol.com/news/business/economy/' -> 'Moneycontrol - Economy'."""
    parts = urlsplit(url)
    labels = (parts.hostname or "").lower().split(".")
    publisher = next((_PUBLISHERS[label] for label in labels if label in _PUBLISHERS), "")
    if not publisher:
        core = [label for label in labels if label not in ("www", "m")]
        publisher = core[0].replace("-", " ").title() if core else "Website"
    segments = [re.sub(r"\.(html?|cms|aspx?|php|xml|rss)$", "", s) for s in parts.path.split("/") if s]
    while len(segments) > 1 and segments[-1] in ("news", "index", "latest"):
        segments.pop()
    section = segments[-1].replace("-", " ").replace("_", " ").title() if segments else ""
    return f"{publisher} - {section}"[:100] if section else publisher


def unique_id(name: str, taken: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:55] or "website"
    candidate, number = base, 2
    while candidate in taken:
        candidate, number = f"{base}-{number}", number + 1
    return candidate


# ── Checking a URL ────────────────────────────────────────────────────

def check(source: sources.Source) -> dict:
    """Fetch the listing and probe up to MAX_ARTICLE_PROBES recent articles. Nothing is stored."""
    result = {"reachable": False, "usable": False, "blocked": False, "kind": source.kind, "links": 0,
              "articles_checked": 0, "article": None, "problem": ""}
    try:
        with Fetcher(1) as fetcher, BrowserRenderer(fetcher, config.get_str("wf1_browser_channel")) as browser:
            page = fetcher.get(source.url)
            if looks_like_feed(page.body):
                result["kind"] = "rss"
            elif source.kind == "rss":
                result["kind"] = "html"
            probe = sources.Source(**{**source.to_dict(), "kind": result["kind"]})
            ctx = workflow.Context(fetcher, browser, {})
            links = workflow.discover(ctx, probe)
            result.update(reachable=True, links=len(links))

            # A few newest URLs can be premium, temporarily unavailable or too thin
            # to extract. Probe more than three so one bad article does not reject
            # an otherwise useful source. A 403 on an individual article is never
            # retried with a different identity or treated as permission to bypass it.
            best_article = None
            last_problem = ""
            saw_blocked_article = False
            for link in links[:MAX_ARTICLE_PROBES]:
                result["articles_checked"] += 1
                try:
                    article, verdict = workflow.fetch_article(ctx, probe, link)
                except FetchError as exc:
                    last_problem = str(exc)[:300]
                    saw_blocked_article = saw_blocked_article or exc.blocked
                    continue

                problem = (workflow.validate(article) if verdict.access == "free"
                           else f"{verdict.access}: {verdict.reason}")
                candidate = {
                    "url": article.url, "title": article.title, "summary": article.summary[:300],
                    "characters": len(article.text) if verdict.access == "free" else 0,
                    "image": bool(article.image_url), "access": verdict.access,
                }
                if best_article is None or candidate["characters"] > best_article["characters"]:
                    best_article = candidate
                if problem is None:
                    result.update(usable=True, problem="", article=candidate)
                    break
                last_problem = str(problem)[:300]

            if not result["usable"]:
                result["article"] = best_article
                result["blocked"] = saw_blocked_article
                result["problem"] = (last_problem or
                                     f"No usable article found in the first {result['articles_checked']} candidates")
    except FetchError as exc:
        result.update(problem=str(exc)[:300], blocked=exc.blocked)
    except Exception as exc:
        result["problem"] = f"{type(exc).__name__}: {exc}"[:300]
    return result


# ── Reading a document ────────────────────────────────────────────────

def docx_lines(data: bytes) -> list[str]:
    """Paragraphs of a .docx, with the targets of hyperlinks written out."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            def member(name: str) -> Optional[bytes]:
                if name not in archive.namelist():
                    return None
                if archive.getinfo(name).file_size > _MAX_XML_BYTES:
                    raise ValueError("The document is too large")
                return archive.read(name)

            body = member("word/document.xml")
            relations = member("word/_rels/document.xml.rels")
    except zipfile.BadZipFile:
        raise ValueError("That file is not a Word (.docx) document")
    if body is None:
        raise ValueError("That file is not a Word (.docx) document")
    targets = {}
    if relations:
        targets = {r.get("Id"): r.get("Target", "") for r in parse_xml(relations)}
    lines = []
    for paragraph in parse_xml(body).iter(f"{_W}p"):
        text = "".join(node.text or "" for node in paragraph.iter(f"{_W}t"))
        for hyperlink in paragraph.iter(f"{_W}hyperlink"):
            target = targets.get(hyperlink.get(f"{_R}id"), "")
            if target.startswith("http") and target.rstrip("/") not in text:
                text += " " + target
        lines.extend(text.split("\n"))
    return lines


def _heading(text: str, known: dict) -> str:
    text = clean_space(text).strip(" :-–—•*\t")
    if not text or len(text) > 60:
        return ""
    if text.lower() in known:
        return known[text.lower()]
    words = [w if w.lower() in ("and", "of", "&") else w[:1].upper() + w[1:] for w in text.split()]
    return " ".join(words)


def parse_document(lines: list[str], existing: list) -> list[dict]:
    """
    A line without a URL names the category of the URLs that follow it, and so
    does "Name: https://...". Other text beside a URL is just the link's title.
    """
    known = {s.category.lower(): s.category for s in existing if s.category}
    present = {canonical_url(s.url): s for s in existing}
    rows, seen, category = [], set(), ""
    for line in lines:
        urls = [u.rstrip(".,;)") for u in _URL.findall(line)]
        beside = line[:line.find(urls[0])] if urls else line
        label = _heading(beside, known) if not urls or re.search(r":\s*-?\s*$", beside) else ""
        if label:
            category = label
        for url in urls:
            key = canonical_url(url)
            if key in seen or len(url) > 500:
                continue
            seen.add(key)
            match = present.get(key)
            rows.append({"url": url, "category": category, "name": match.name if match else name_for(url),
                         "exists": bool(match)})
    if len(rows) > sources.MAX_SOURCES:
        raise ValueError(f"The document lists more than {sources.MAX_SOURCES} websites")
    return rows
