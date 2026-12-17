"""
The article's own photo, used only as a visual reference for a new picture, and only for websites the operator has
marked as permitting it (`Source.image_reference`). Publisher photos are never stored or published.

  candidates()  the addresses an article page offers, most reliable first
  fetch()       download one and check it really is a usable photograph
"""

import io
import re
from typing import Optional
from urllib.parse import urljoin, urlsplit

from PIL import Image, ImageStat

from app.automation.net import Fetcher
from app.utils.logger import get_logger

logger = get_logger(__name__)

MAX_BYTES = 8 * 1024 * 1024
MIN_WIDTH, MIN_HEIGHT = 400, 250
MAX_CANDIDATES = 6
_FORMATS = ("JPEG", "PNG", "WEBP")
# names that mean "site furniture", not the story's photo
_REJECT = re.compile(r"(logo|favicon|sprite|icon[-_./]|avatar|author|placeholder|default[-_.]|blank|spacer|pixel|1x1|tracking|"
                     r"banner|advert|doubleclick|/ads?/|[-_]ads?[-_.]|promo|share[-_]?image|social[-_]?share|fallback|no[-_]?image|loading)",
                     re.IGNORECASE)
_FURNITURE = re.compile(r"(^|[-_ ])(ad|ads|advert|promo|sidebar|related|recommend|widget|nav|menu|footer|header|author|comment|share|logo)([-_ ]|$)",
                        re.IGNORECASE)


class ImageRejected(Exception):
    pass


def acceptable_url(url: str) -> bool:
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    path = parts.path.lower()
    return not (path.endswith((".svg", ".gif", ".ico")) or _REJECT.search(path))


def _inside_furniture(tag) -> bool:
    for parent in tag.parents:
        if parent.name in ("nav", "header", "footer", "aside"):
            return True
        label = " ".join(parent.get("class") or []) + " " + str(parent.get("id") or "")
        if parent.name not in ("body", "html", "main", "article") and _FURNITURE.search(label):
            return True
    return False


def _best_srcset(value: str) -> str:
    """Pick the highest-resolution URL from a responsive srcset attribute."""
    best_url, best_score = "", -1.0
    for item in (value or "").split(","):
        parts = item.strip().split()
        if not parts:
            continue
        url = parts[0]
        if not url or url.startswith("data:"):
            continue
        score = 1.0
        if len(parts) > 1:
            desc = parts[1].lower()
            if desc.endswith("w") and desc[:-1].isdigit():
                score = float(desc[:-1])
            elif desc.endswith("x"):
                try:
                    score = float(desc[:-1]) * 1000.0
                except ValueError:
                    pass
        if score > best_score:
            best_url, best_score = url, score
    return best_url


def from_page(soup, base_url: str, meta_images: list) -> list[str]:
    """Image addresses of one article page: its metadata first, then pictures inside the article itself."""
    found = [urljoin(base_url, value) for value in meta_images if value]
    for img in soup.select("article img, [itemprop=articleBody] img, main figure img, figure img"):
        candidates_attr = (
            img.get("data-src"),
            img.get("data-lazy-src"),
            img.get("data-original"),
            _best_srcset(img.get("data-srcset") or img.get("srcset") or ""),
            img.get("src"),
        )
        source = next((str(v).strip() for v in candidates_attr if v and not str(v).strip().startswith("data:")), "")
        width = str(img.get("width") or "").strip()
        height = str(img.get("height") or "").strip()
        if (not source or (width.isdigit() and int(width) < 300)
                or (height.isdigit() and int(height) < 150) or _inside_furniture(img)):
            continue
        found.append(urljoin(base_url, source))
    return [u for u in dict.fromkeys(found) if acceptable_url(u)][:MAX_CANDIDATES]


def candidates(record: dict) -> list[str]:
    """Everything stored for an item: feed thumbnail / enclosure, page metadata, article body."""
    listed = [record.get("image_url", "")] + list(record.get("image_candidates") or [])
    return [u for u in dict.fromkeys(listed) if acceptable_url(u)][:MAX_CANDIDATES]


def check(data: bytes) -> Image.Image:
    """The picture in `data`, or ImageRejected: wrong format, broken file, too small, odd shape or blank."""
    try:
        Image.open(io.BytesIO(data)).verify()              # catches truncated and corrupted files
        image = Image.open(io.BytesIO(data))
        kind = image.format
        image = image.convert("RGB")
    except Exception as exc:
        raise ImageRejected(f"not a readable picture ({type(exc).__name__})")
    if kind not in _FORMATS:
        raise ImageRejected(f"unsupported format {kind}")
    width, height = image.size
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        raise ImageRejected(f"too small ({width}x{height})")
    if not 0.6 <= width / height <= 2.6:
        raise ImageRejected(f"not a photo shape ({width}x{height})")
    if max(ImageStat.Stat(image.resize((64, 64))).stddev) < 6:
        raise ImageRejected("almost a single colour")
    return image


def fetch(url: str, fetcher: Optional[Fetcher] = None) -> Image.Image:
    """Download one candidate politely (robots.txt, public addresses only) and validate it."""
    own = fetcher is None
    fetcher = fetcher or Fetcher(0, timeout=20)
    try:
        page = fetcher.get(url, max_bytes=MAX_BYTES)
    finally:
        if own:
            fetcher.close()
    if not page.content_type.lower().startswith("image/"):
        raise ImageRejected(f"not an image ({page.content_type.split(';')[0] or 'no content type'})")
    return check(page.body)


def reference_for(record: dict) -> tuple[Optional[Image.Image], str, str]:
    """(photo, its address, why not). The first candidate that passes wins."""
    reasons = []
    for url in candidates(record):
        try:
            return fetch(url), url, ""
        except Exception as exc:
            reasons.append(f"{str(exc)[:80]}")
            logger.info(f"Article image rejected ({exc}): {url[:200]}")
    return None, "", "; ".join(reasons[:2]) or "the article offers no usable image"
