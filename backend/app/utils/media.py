"""
Shared image resolution and normalization for Telegram and WhatsApp publishing.

Resolves local generated images from disk first (so Docker/local setups work even
before files are synced to a public website), or fetches remote image URLs with
browser-like headers, and normalizes them into standard JPEG/PNG bytes.
"""

import io
import os
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlsplit

import httpx
from PIL import Image

from app.utils.logger import get_logger

logger = get_logger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_DEFAULT_GENERATED_DIR = _BACKEND_DIR / "app" / "storage" / "generated_images"
_MAX_DIMENSION = 2048
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _generated_dir() -> Path:
    try:
        from app.automation import images
        return images.image_dir()
    except Exception:
        return _DEFAULT_GENERATED_DIR


def _candidate_local_paths(image_url: str = "", thumbnail: str = "") -> list[Path]:
    candidates: list[Path] = []
    gen_dir = _generated_dir()

    for raw in (thumbnail, image_url):
        val = (raw or "").strip()
        if not val:
            continue
        parsed_path = unquote(urlsplit(val).path if "://" in val else val.split("?", 1)[0])
        basename = Path(parsed_path).name
        if basename:
            candidates.append(gen_dir / basename)
            candidates.append(_DEFAULT_GENERATED_DIR / basename)
        rel = parsed_path.lstrip("/")
        if rel:
            candidates.append(_BACKEND_DIR / rel)
            candidates.append(_BACKEND_DIR / "app" / rel)

    seen: set[Path] = set()
    unique: list[Path] = []
    for p in candidates:
        try:
            rp = p.resolve()
        except Exception:
            rp = p
        if rp not in seen:
            seen.add(rp)
            unique.append(p)
    return unique


def _normalize_image(raw_bytes: bytes, fallback_name: str = "news-image.jpg") -> Optional[tuple[bytes, str, str]]:
    if not raw_bytes:
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if max(img.size) > _MAX_DIMENSION:
                img.thumbnail((_MAX_DIMENSION, _MAX_DIMENSION), Image.Resampling.LANCZOS)

            # Convert WebP/AVIF/GIF/RGBA/CMYK to clean RGB JPEG for universal Telegram & WhatsApp compatibility
            if fmt == "PNG" and img.mode in ("RGB", "RGBA"):
                out = io.BytesIO()
                img.save(out, format="PNG", optimize=True)
                stem = Path(fallback_name).stem or "news-image"
                return out.getvalue(), f"{stem}.png", "image/png"

            if img.mode != "RGB":
                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    rgba = img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    img = bg
                else:
                    img = img.convert("RGB")

            out = io.BytesIO()
            img.save(out, format="JPEG", quality=88, optimize=True)
            stem = Path(fallback_name).stem or "news-image"
            return out.getvalue(), f"{stem}.jpg", "image/jpeg"
    except Exception as exc:
        logger.warning(f"Image validation/normalization failed: {exc}")
        return None


def resolve_image_bytes(
    image_url: str = "",
    thumbnail: str = "",
    timeout: int = 20,
) -> Optional[tuple[bytes, str, str]]:
    """
    Resolve an article image to `(bytes, filename, mime_type)`.
    Checks local storage first, then downloads `image_url` if HTTP(S).
    Returns None if no valid image could be loaded.
    """
    for path in _candidate_local_paths(image_url=image_url, thumbnail=thumbnail):
        try:
            if path.is_file() and os.path.getsize(path) > 0:
                normalized = _normalize_image(path.read_bytes(), fallback_name=path.name)
                if normalized:
                    return normalized
        except Exception as exc:
            logger.debug(f"Could not read local image {path}: {exc}")

    url = (image_url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return None

    try:
        resp = httpx.get(
            url,
            follow_redirects=True,
            timeout=timeout,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
        )
        if resp.status_code >= 400 or not resp.content:
            logger.warning(f"Image fetch failed ({resp.status_code}) for {url}")
            return None
        ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ctype.startswith("text/"):
            logger.warning(f"Image URL returned non-image content-type '{ctype}': {url}")
            return None
        basename = Path(unquote(urlsplit(url).path)).name or "news-image.jpg"
        return _normalize_image(resp.content, fallback_name=basename)
    except Exception as exc:
        logger.warning(f"Failed to download image from {url}: {exc}")
        return None
