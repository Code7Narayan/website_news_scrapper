"""
News source configuration.

Defaults ship in app/config/news_sources.json. Once edited from the dashboard
(or replaced through the API) the list is stored in scraper_settings and wins.
Websites are added on the dashboard's Websites page, one by one or from a
document; "Reset to defaults" goes back to the file.
"""

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from app.services.settings_service import settings_service
from app.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_FILE = Path(__file__).resolve().parents[1] / "config" / "news_sources.json"
SETTING = "automation_sources_json"
HEALTH_SETTING = "automation_source_health_json"
CANDIDATE_MIGRATION_SETTING = "automation_sources_candidates_v1"
MAX_SOURCES = 600
_CHUNK = 60000        # scraper_settings.value is a TEXT column
_CHUNKS = 5


@dataclass
class Source:
    id: str
    name: str
    url: str
    kind: str = "rss"                 # rss | html
    enabled: bool = True
    link_pattern: str = ""            # optional regex for html listings
    render: str = "auto"              # auto | http | browser
    category: str = ""                # news category (mapped to a website category)
    categories: list = field(default_factory=list)  # optional multi-category & multi-subcategory assignments
    note: str = ""                    # shown in the dashboard
    interval_minutes: int = 0         # how often this website is checked; 0 = the default interval
    image_reference: bool = False     # the operator has the right to use this website's photos as a reference for new pictures

    def to_dict(self) -> dict:
        return asdict(self)


MIN_INTERVAL, MAX_INTERVAL = 5, 1440


def _interval(value, name: str) -> int:
    try:
        minutes = int(value or 0)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: the check interval must be a number of minutes")
    if minutes and not MIN_INTERVAL <= minutes <= MAX_INTERVAL:
        raise ValueError(f"{name}: the check interval must be {MIN_INTERVAL} to {MAX_INTERVAL} minutes")
    return minutes


def interval_of(source: "Source") -> int:
    """Minutes between checks of this website: its own setting, else the default."""
    from app.automation import config
    return source.interval_minutes or config.get_int("wf1_interval_minutes")


def parse_source(raw: dict) -> Source:
    if not isinstance(raw, dict):
        raise ValueError("Each source must be an object")
    name = str(raw.get("name", "")).strip()
    url = str(raw.get("url", "")).strip()
    sid = str(raw.get("id") or "").strip().lower() or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not name or len(name) > 100:
        raise ValueError("Source name is required (max 100 characters)")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,59}", sid):
        raise ValueError(f"Invalid source id: {sid!r}")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(url) > 500:
        raise ValueError(f"{name}: URL must be a full http(s) address")
    kind = str(raw.get("kind", "rss")).lower()
    if kind not in ("rss", "html"):
        raise ValueError(f"{name}: kind must be rss or html")
    render = str(raw.get("render", "auto")).lower()
    if render not in ("auto", "http", "browser"):
        raise ValueError(f"{name}: render must be auto, http or browser")
    pattern = str(raw.get("link_pattern", "")).strip()
    if pattern:
        if len(pattern) > 200:
            raise ValueError(f"{name}: link pattern is too long")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"{name}: invalid link pattern ({exc})")
    raw_cats = raw.get("categories")
    parsed_cats: list[dict] = []
    if isinstance(raw_cats, list):
        seen_cats: set[tuple] = set()
        for idx, entry in enumerate(raw_cats):
            if isinstance(entry, dict):
                cid = entry.get("category_id")
                cname = str(entry.get("category") or "").strip()[:100]
                sub = str(entry.get("subcategory") or "").strip().lower()[:50]
                scid = entry.get("sub_category_id")
                if not cname and cid is None:
                    continue
                key = (int(cid) if cid is not None else cname.lower(), sub)
                if key in seen_cats:
                    continue
                seen_cats.add(key)
                label = f"{cname} › {sub}" if (cname and sub) else (cname or sub)
                parsed_cats.append({
                    **({"category_id": int(cid)} if cid is not None else {}),
                    "category": cname,
                    "subcategory": sub,
                    **({"sub_category_id": int(scid)} if scid is not None else {}),
                    "is_primary": bool(entry.get("is_primary", idx == 0)),
                    "label": str(entry.get("label") or label)[:150],
                })
            elif isinstance(entry, str) and entry.strip():
                cname = entry.strip()[:100]
                key = (cname.lower(), "")
                if key not in seen_cats:
                    seen_cats.add(key)
                    parsed_cats.append({"category": cname, "subcategory": "", "is_primary": idx == 0, "label": cname})
    if parsed_cats and not any(c.get("is_primary") for c in parsed_cats):
        parsed_cats[0]["is_primary"] = True
    primary_cat = str(raw.get("category", "")).strip()[:100]
    if not primary_cat and parsed_cats:
        primary_cat = str(parsed_cats[0].get("category") or parsed_cats[0].get("label") or "")[:100]

    enabled = raw.get("enabled", True)
    return Source(
        id=sid, name=name, url=url, kind=kind,
        enabled=enabled if isinstance(enabled, bool) else str(enabled).lower() == "true",
        link_pattern=pattern, render=render,
        category=primary_cat,
        categories=parsed_cats,
        note=str(raw.get("note", "")).strip()[:200],
        interval_minutes=_interval(raw.get("interval_minutes", 0), name),
        image_reference=str(raw.get("image_reference", False)).lower() == "true",
    )


def parse_list(items) -> list[Source]:
    if not isinstance(items, list):
        raise ValueError("Sources must be a list")
    if len(items) > MAX_SOURCES:
        raise ValueError(f"At most {MAX_SOURCES} sources")
    result = [parse_source(item) for item in items]
    ids = [s.id for s in result]
    if len(ids) != len(set(ids)):
        raise ValueError("Source ids must be unique")
    return result


def file_defaults() -> list[Source]:
    data = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    return parse_list(data["sources"])


def _read(setting: str) -> str:
    parts = [settings_service.get(setting) or ""]
    for number in range(2, _CHUNKS + 1):
        part = settings_service.get(f"{setting}_{number}") or ""
        if not part:
            break
        parts.append(part)
    return "".join(parts)


def _write(setting: str, payload: str, description: str, user_id: Optional[int] = None) -> bool:
    if len(payload) > _CHUNK * _CHUNKS:
        raise ValueError("The list is too large to store")
    parts = [payload[i:i + _CHUNK] for i in range(0, len(payload), _CHUNK)] or [""]
    saved = True
    for number in range(1, _CHUNKS + 1):
        key = setting if number == 1 else f"{setting}_{number}"
        value = parts[number - 1] if number <= len(parts) else ""
        if value or number == 1 or settings_service.get(key):
            saved = settings_service.set(key, value, description, user_id) and saved
    return saved


def _merge_new_candidates(stored: list[Source]) -> list[Source]:
    """Add newly shipped disabled alternatives without resetting operator settings.

    Existing rows always win by source ID or normalized URL. Only entries marked
    as candidates or suggested substitutes in the defaults are auto-added;
    intentionally removed legacy or blocked publishers are not resurrected.
    """
    defaults = [s for s in file_defaults()
                if s.note.startswith(("Candidate source.", "Suggested substitute"))]
    known_ids = {s.id for s in stored}
    known_urls = {s.url.rstrip("/").casefold() for s in stored}
    added = [s for s in defaults
             if s.id not in known_ids and s.url.rstrip("/").casefold() not in known_urls]
    if added:
        logger.info(f"Added {len(added)} new disabled news-source candidates from defaults")
    return stored + added


def load() -> list[Source]:
    raw = _read(SETTING)
    if raw:
        try:
            stored = parse_list(json.loads(raw))
            if settings_service.get(CANDIDATE_MIGRATION_SETTING) != "done":
                merged = _merge_new_candidates(stored)
                if len(merged) > len(stored):
                    save(merged)  # Persist once so a later operator deletion remains deleted.
                if not settings_service.set(CANDIDATE_MIGRATION_SETTING, "done",
                                            "One-time migration of disabled news-source candidates"):
                    logger.warning("Could not mark the source-candidate migration complete; it may be retried")
                return merged
            return stored
        except ValueError as exc:
            logger.error(f"Stored source list is invalid, using file defaults: {exc}")
    return file_defaults()


def save(sources: list[Source], user_id: Optional[int] = None) -> None:
    # default values are left out to keep the stored list small
    blank = Source(id="", name="", url="").to_dict()
    rows = [{k: v for k, v in s.to_dict().items() if k in ("id", "name", "url") or v != blank[k]} for s in sources]
    payload = json.dumps(rows, ensure_ascii=True, separators=(",", ":"))
    if not _write(SETTING, payload, "Automation news sources", user_id):
        raise RuntimeError("Failed to save sources")


def reset(user_id: Optional[int] = None) -> list[Source]:
    if not _write(SETTING, "", "Automation news sources", user_id):
        raise RuntimeError("Failed to reset sources")
    return file_defaults()


def get(source_id: str) -> Optional[Source]:
    return next((s for s in load() if s.id == source_id), None)


def enabled() -> list[Source]:
    return [s for s in load() if s.enabled]


def health() -> dict:
    try:
        return json.loads(_read(HEALTH_SETTING) or "{}")
    except ValueError:
        return {}


def record_health(updates: dict) -> None:
    if not updates:
        return
    current = health()
    current.update(updates)
    known = {s.id for s in load()}
    current = {k: v for k, v in current.items() if k in known}
    payload = json.dumps(current, ensure_ascii=True, separators=(",", ":"))
    if len(payload) <= _CHUNK * _CHUNKS:
        _write(HEALTH_SETTING, payload, "Automation source health")
