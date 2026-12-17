"""Link discovery (RSS/Atom/HTML listing) and article extraction. Pure parsing."""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from lxml import etree

from app.automation import source_image
from app.automation.textutil import canonical_url, clean_space

_ARTICLE_TYPES = {"newsarticle", "article", "reportagenewsarticle", "blogposting", "analysisnewsarticle", "liveblogposting",
                  "opinionnewsarticle", "reviewnewsarticle", "backgroundnewsarticle"}
_SKIP_PATH = re.compile(
    r"/(tag|tags|topic|topics|author|authors|videos?|photos?|gallery|podcasts?|login|signin|register|subscribe|"
    r"subscription|search|about|contact|privacy|terms|advertise|careers|web-stories|webstories|newslist|ms)(/|$)",
    re.IGNORECASE,
)
_SKIP_EXT = re.compile(r"\.(jpg|jpeg|png|gif|webp|svg|pdf|mp4|mp3|zip|css|js|xml|rss)$", re.IGNORECASE)
_NOISE_ATTR = re.compile(
    r"(related|recommend|advert|(^|[-_ ])ads?([-_ ]|$)|newsletter|share|social|comment|breadcrumb|sidebar|promo|outbrain|taboola|footer|header|menu|nav|"
    r"rhsstor|trending|popular|more[-_]?stor|also[-_]?read|storiescontainer)",
    re.IGNORECASE,
)
_NOISE_LINE = re.compile(
    r"^(also read|read also|read more|recommended|related news|download (the|our) app|follow us|subscribe to|"
    r"disclaimer|catch all|click here|join (our )?(whatsapp|telegram)|first published|published on)\b",
    re.IGNORECASE,
)


# publishers' own adverts printed after the last paragraph of a story
_AFTER_STORY = re.compile(
    r"^\(?\s*you can now subscribe to our .{0,60}(whatsapp|telegram) channel|^\d+ days free: unlock|"
    r"^uh-oh! this is an exclusive story",
    re.IGNORECASE,
)


def story_only(text: str) -> str:
    """Cut the advert block that follows an openly readable story. Call only after the access check."""
    lines = text.split("\n")
    end = next((n for n, line in enumerate(lines) if n >= 3 and _AFTER_STORY.search(line.strip())), len(lines))
    return "\n".join(lines[:end])


@dataclass
class Link:
    url: str
    title: str = ""
    summary: str = ""
    image_url: str = ""
    published: Optional[datetime] = None


@dataclass
class Article:
    url: str
    title: str = ""
    summary: str = ""
    text: str = ""
    image_url: str = ""
    image_candidates: list = field(default_factory=list)   # metadata and in-article pictures (reference only)
    published: Optional[datetime] = None
    accessible_flag: Optional[bool] = None   # schema.org isAccessibleForFree
    content_tier: str = ""
    schema_type: str = ""        # schema.org type, e.g. OpinionNewsArticle
    section: str = ""
    markers: list = field(default_factory=list)
    via: str = "http"


def parse_date(value) -> Optional[datetime]:
    """Return naive UTC, or None."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    parsed = None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
    if parsed is None:
        return None
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _plain(fragment: str) -> str:
    if not fragment:
        return ""
    if "<" not in fragment and "&" not in fragment:
        return clean_space(fragment)
    return clean_space(BeautifulSoup(fragment, "lxml").get_text(" "))


def parse_xml(body: bytes):
    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=False)
    return etree.fromstring(body.lstrip(), parser=parser)


def _local(element) -> str:
    return etree.QName(element).localname.lower() if isinstance(element.tag, str) else ""


def looks_like_feed(body: bytes) -> bool:
    head = body.lstrip()[:600].lower()
    return head.startswith((b"<?xml", b"<rss", b"<feed", b"<rdf")) and (b"<rss" in head or b"<feed" in head or b"<rdf" in head)


def parse_feed(body: bytes, base_url: str) -> list[Link]:
    root = parse_xml(body)
    if root is None:
        return []
    links: list[Link] = []
    for node in root.iter():
        if _local(node) not in ("item", "entry"):
            continue
        link = Link(url="")
        for child in node:
            name = _local(child)
            value = (child.text or "").strip()
            if name == "title":
                link.title = _plain(value)
            elif name == "link":
                href = child.get("href") or value
                if href and child.get("rel", "alternate") == "alternate":
                    link.url = urljoin(base_url, href.strip())
            elif name in ("description", "summary") and not link.summary:
                link.summary = _plain(value)
                if not link.image_url and "<img" in value:
                    img = BeautifulSoup(value, "lxml").find("img", src=True)
                    link.image_url = urljoin(base_url, img["src"]) if img else ""
            elif name in ("pubdate", "published", "updated", "date") and not link.published:
                link.published = parse_date(value)
            elif name in ("content", "thumbnail", "enclosure") and child.get("url") and not link.image_url:
                if "video" not in (child.get("type") or "") and "audio" not in (child.get("type") or ""):
                    link.image_url = urljoin(base_url, child.get("url"))
            elif name in ("image", "storyimage", "fullimage") and value.startswith("http") and not link.image_url:
                link.image_url = value
        if link.url.startswith(("http://", "https://")):
            link.url = canonical_url(link.url)
            links.append(link)
    return links


def _site(host: str) -> str:
    parts = (host or "").lower().split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def parse_listing(html: str, base_url: str, link_pattern: str = "") -> list[Link]:
    soup = BeautifulSoup(html, "lxml")
    base_site = _site(urlsplit(base_url).hostname or "")
    pattern = re.compile(link_pattern) if link_pattern else None
    seen: dict[str, Link] = {}
    base_canonical = canonical_url(base_url)
    for anchor in soup.find_all("a", href=True):
        url = canonical_url(urljoin(base_url, anchor["href"].strip()))
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or _site(parts.hostname or "") != base_site or url == base_canonical:
            continue
        if _SKIP_EXT.search(parts.path) or _SKIP_PATH.search(parts.path):
            continue
        title = clean_space(anchor.get_text(" ")) or clean_space(anchor.get("title", ""))
        if pattern:
            if not pattern.search(url):
                continue
        else:
            slug = parts.path.rstrip("/").rsplit("/", 1)[-1]
            article_like = slug.count("-") >= 3 or re.search(r"\d{6,}", parts.path)
            if not article_like or (title and len(title) < 15):
                continue
        existing = seen.get(url)
        if existing is None:
            seen[url] = Link(url=url, title=title)
        elif len(title) > len(existing.title):
            existing.title = title
    links = list(seen.values())
    return links if pattern else _prefer_section(links, base_url)


def _prefer_section(links: list, base_url: str) -> list:
    """
    A section page also links to other sections and promotions. When enough links
    sit under the section that was asked for (/markets/forex/...), keep only
    those; otherwise try its parent, and finally keep everything.
    """
    parts = [p for p in urlsplit(base_url).path.split("/") if p]
    for depth in range(len(parts), 0, -1):
        prefix = "/" + "/".join(parts[:depth]) + "/"
        inside = [l for l in links if urlsplit(l.url).path.startswith(prefix)]
        if len(inside) >= 5:
            numbered = [l for l in inside if re.search(r"\d{6,}", urlsplit(l.url).path)]
            return numbered if len(numbered) >= 5 else inside
    return links


def _jsonld_nodes(soup: BeautifulSoup):
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw.strip(), strict=False)
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                yield node
                stack.extend(v for v in node.values() if isinstance(v, (list, dict)))


def _is_article(node: dict) -> bool:
    kind = node.get("@type", "")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(str(k).lower() in _ARTICLE_TYPES for k in kinds)


def _meta(soup: BeautifulSoup, *names: str) -> str:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            return clean_space(tag["content"])
    return ""


def _image_from(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        return _image_from(value[0])
    if isinstance(value, dict):
        return str(value.get("url") or value.get("contentUrl") or "")
    return ""


_PAYWALL_ATTR = re.compile(r"(paywall|pay-wall|premium-?wall|subscribe-?wall|subscription-?wall|regwall|meteredcontent|tp-modal|piano-)", re.IGNORECASE)


_BREAK = "⁣"     # invisible separator that news text does not use
_BLOCK_TAGS = ["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "tr", "table", "section",
               "article", "blockquote"]


_INVISIBLE = re.compile("[​⁠﻿]")


def _visible(line: str) -> str:
    """Strip invisible characters; a line padded with many of them is promo filler."""
    if len(_INVISIBLE.findall(line)) >= 10:
        return ""
    return clean_space(_INVISIBLE.sub("", line))


def _drop_teasers(soup: BeautifulSoup) -> None:
    """Remove blocks that are mostly link text: 'also read' lines and story lists."""
    for tag in soup.find_all(["p", "li", "h2", "h3", "h4", "ul", "ol", "div", "section"]):
        if tag.decomposed:
            continue
        anchors = tag.find_all("a", href=True)
        if not anchors:
            continue
        total = len(tag.get_text(" ", strip=True))
        linked = sum(len(a.get_text(" ", strip=True)) for a in anchors)
        if 25 <= total < 4000 and linked >= 0.75 * total:
            tag.decompose()


def _body_text(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "nav", "aside", "footer", "header", "form", "iframe", "svg", "button", "figcaption"]):
        tag.decompose()
    _drop_teasers(soup)
    for tag in soup.find_all(True):
        if tag.attrs is None or tag.name in ("html", "body", "main", "article"):
            continue
        marker = " ".join(tag.get("class", [])) + " " + (tag.get("id") or "")
        # content that is hidden from readers is not "accessible" content
        style = (tag.get("style") or "").replace(" ", "").lower()
        if tag.has_attr("hidden") or "display:none" in style or (_NOISE_ATTR.search(marker) and len(tag.get_text()) < 1500):
            tag.decompose()

    candidates = soup.select('[itemprop="articleBody"], article, [class*="article-body"], [class*="articlebody"], '
                             '[class*="story-content"], [class*="story_details"], [class*="content_wrapper"], '
                             '[class*="artText"], [class*="post-content"], [class*="entry-content"], main')
    if not candidates:
        candidates = [soup.body or soup]

    # mark real line breaks, so that inline links never split a sentence
    for tag in soup.find_all("br"):
        tag.replace_with(_BREAK)
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert(0, _BREAK)
        tag.append(_BREAK)

    best = ""
    for node in candidates:
        blocks = node.find_all(["p", "h2", "h3", "li"]) or []
        lines = [_visible(b.get_text(" ").replace(_BREAK, " ")) for b in blocks]
        lines = [l for l in lines if len(l) >= 40 and not _NOISE_LINE.search(l)]
        # some sites separate paragraphs with <br> only, outside any <p>
        broken = [_visible(part) for part in node.get_text("").split(_BREAK)]
        broken = [l for l in broken if len(l) >= 60 and not _NOISE_LINE.search(l)]
        length = sum(map(len, lines))
        if length < 300 or sum(map(len, broken)) > 2 * length:
            lines = broken
        text = "\n".join(dict.fromkeys(lines))
        if len(text) > len(best):
            best = text
    return best[:30000]


def extract_article(html: str, url: str, via: str = "http") -> Article:
    soup = BeautifulSoup(html, "lxml")
    article = Article(url=url, via=via)
    ld: dict = {}
    for node in _jsonld_nodes(soup):
        if _is_article(node) and (not ld or len(str(node.get("headline", ""))) > len(str(ld.get("headline", "")))):
            ld = node
        flag = node.get("isAccessibleForFree")
        if flag is not None and (_is_article(node) or "WebPage" in str(node.get("@type", ""))):
            if str(flag).strip().lower() in ("false", "no", "0"):
                article.accessible_flag = False
            elif article.accessible_flag is None:
                article.accessible_flag = True

    h1 = soup.find("h1")
    article.title = clean_space(
        _meta(soup, "og:title", "twitter:title")
        or _plain(str(ld.get("headline", "")))
        or (h1.get_text(" ") if h1 else "")
        or (soup.title.get_text() if soup.title else "")
    )
    article.summary = _plain(_meta(soup, "og:description", "description", "twitter:description") or str(ld.get("description", "")))
    image = _meta(soup, "og:image", "og:image:url", "twitter:image") or _image_from(ld.get("image"))
    article.image_url = urljoin(url, image) if image else ""
    article.image_candidates = source_image.from_page(
        soup, url, [_meta(soup, "og:image", "og:image:url"), _meta(soup, "twitter:image", "twitter:image:src"), _image_from(ld.get("image"))])
    time_tag = soup.find("time", datetime=True)
    article.published = parse_date(
        str(ld.get("datePublished") or "")
        or _meta(soup, "article:published_time", "publish-date", "date", "pubdate")
        or (time_tag["datetime"] if time_tag else "")
    )
    if article.published is None:
        dated = re.search(r"(20\d{2}-\d{2}-\d{2})(?!\d)", urlsplit(url).path)
        if dated:
            end_of_day = parse_date(dated.group(1) + "T23:59:00")
            article.published = min(end_of_day, datetime.utcnow()) if end_of_day else None
    canonical = soup.find("link", rel="canonical", href=True)
    if canonical:
        candidate = urljoin(url, canonical["href"])
        if urlsplit(candidate).path not in ("", "/") and _site(urlsplit(candidate).hostname or "") == _site(urlsplit(url).hostname or ""):
            article.url = candidate
    article.url = canonical_url(article.url)
    article.content_tier = _meta(soup, "article:content_tier").lower()
    kind = ld.get("@type", "")
    article.schema_type = str((kind[0] if isinstance(kind, list) and kind else kind) or "")
    article.section = _meta(soup, "article:section", "section") or str(ld.get("articleSection") or "")[:80]

    for tag in soup.find_all(True):
        marker = " ".join(tag.get("class", [])) + " " + (tag.get("id") or "")
        match = _PAYWALL_ATTR.search(marker)
        if match:
            article.markers.append(match.group(0).lower())
    article.markers = sorted(set(article.markers))[:8]

    visible = _body_text(soup)
    ld_body = _plain(str(ld.get("articleBody", ""))) if article.accessible_flag is not False else ""
    article.text = visible if len(visible) >= len(ld_body) * 0.6 else ld_body
    if not article.summary and article.text:
        article.summary = article.text.split("\n")[0][:400]
    return article
