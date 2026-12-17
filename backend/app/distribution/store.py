"""
Records of the News Distribution Bot, kept as JSON in the existing `scraper_settings` table (no new tables).

  dist_p_<n>   publish records for news ids n*15 .. n*15+14 (one record per news, one sub-record per platform)
  dist_logs    the bot's recent activity (a capped list)
  dist_state   last run summary

Records are read and written with plain SQL on that one table, under a lock, so the bot's thread and the dashboard
never overwrite each other. Only `dist_*` rows are touched.

Per-platform statuses
  telegram   ""(not tried) | sending | published | failed
  whatsapp   ""(not prepared) | queued | posted | skipped
"""

import json
import threading
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy import text

from app.database import get_db_session
from app.utils.logger import get_logger

logger = get_logger(__name__)

PREFIX = "dist_p_"
BUCKET = 15
LOG_KEY, STATE_KEY = "dist_logs", "dist_state"
MAX_LOGS = 250
MAX_ATTEMPTS_KEPT = 8
_MAX_BYTES = 58000            # the column is TEXT (65,535 bytes)
_lock = threading.RLock()

FINAL = {"telegram": ("published",), "whatsapp": ("posted", "skipped")}


def now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _key(news_id: int) -> str:
    return f"{PREFIX}{news_id // BUCKET}"


# ── raw access to the one table ───────────────────────────────────────

def _read(session, key: str) -> dict:
    row = session.execute(text("SELECT `value` FROM scraper_settings WHERE `key` = :k"), {"k": key}).fetchone()
    if not row or not row[0]:
        return {}
    try:
        data = json.loads(row[0])
        return data if isinstance(data, (dict, list)) else {}
    except ValueError:
        return {}


def _fit(data):
    """Serialise, trimming old attempt history if a bucket would not fit the column."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) <= _MAX_BYTES or not isinstance(data, dict):
        return raw
    for rec in data.values():
        for platform in ("telegram", "whatsapp"):
            (rec.get(platform) or {})["log"] = []
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _write(session, key: str, data, description: str = "News Distribution Bot data") -> None:
    session.execute(
        text("INSERT INTO scraper_settings (`key`, `value`, description, is_encrypted, updated_at) "
             "VALUES (:k, :v, :d, 0, NOW()) ON DUPLICATE KEY UPDATE `value` = VALUES(`value`), updated_at = NOW()"),
        {"k": key, "v": _fit(data), "d": description})


# ── publish records ───────────────────────────────────────────────────

def blank_platform() -> dict:
    return {"status": "", "attempts": 0, "last_error": "", "message_id": "", "published_at": None, "next_retry_at": None,
            "updated_at": None, "permanent": False, "needs_check": False, "trigger": "", "log": []}


def new_record(news: dict) -> dict:
    return {"news_id": news["id"], "title": news.get("title", "")[:200], "slug": news.get("slug", ""),
            "rating": news.get("rating", ""), "first_seen": now_iso(),
            "telegram": blank_platform(), "whatsapp": blank_platform()}


def get(news_id: int) -> Optional[dict]:
    with get_db_session() as session:
        return _read(session, _key(news_id)).get(str(news_id))


def mutate(news: dict, change: Callable[[dict], None]) -> dict:
    """Read the news's record (created if missing), apply `change`, save, and return the saved record."""
    with _lock, get_db_session() as session:
        key = _key(news["id"])
        bucket = _read(session, key)
        record = bucket.get(str(news["id"])) or new_record(news)
        for platform in ("telegram", "whatsapp"):
            record.setdefault(platform, blank_platform())
        change(record)
        bucket[str(news["id"])] = record
        _write(session, key, bucket)
        return record


def all_records() -> list[dict]:
    with get_db_session() as session:
        rows = session.execute(text("SELECT `value` FROM scraper_settings WHERE `key` LIKE :p"),
                               {"p": PREFIX.replace("_", "\\_") + "%"}).fetchall()
    records = []
    for (raw,) in rows:
        try:
            records.extend(json.loads(raw).values())
        except (ValueError, AttributeError):
            continue
    return records


def attempt(platform_record: dict, ok: bool, error: str, trigger: str) -> None:
    platform_record["log"].append({"at": now_iso(), "ok": ok, "error": (error or "")[:160], "trigger": trigger})
    del platform_record["log"][:-MAX_ATTEMPTS_KEPT]


def is_final(record: Optional[dict], platform: str) -> bool:
    return bool(record) and (record.get(platform) or {}).get("status") in FINAL[platform]


# ── activity log and last run ─────────────────────────────────────────

def log(level: str, message: str, news_id: Optional[int] = None) -> None:
    getattr(logger, level.lower(), logger.info)(f"[dist{f' #{news_id}' if news_id else ''}] {message}")
    try:
        with _lock, get_db_session() as session:
            entries = _read(session, LOG_KEY)
            entries = entries if isinstance(entries, list) else []
            entries.append({"at": now_iso(), "level": level.upper(), "message": message[:300], "news_id": news_id})
            _write(session, LOG_KEY, entries[-MAX_LOGS:], "News Distribution Bot activity")
    except Exception as exc:      # the log must never stop the bot
        logger.warning(f"Could not save the bot activity log: {exc}")


def recent_logs(limit: int = 100, level: str = "") -> list[dict]:
    with get_db_session() as session:
        entries = _read(session, LOG_KEY)
    entries = entries if isinstance(entries, list) else []
    if level:
        entries = [e for e in entries if e.get("level") == level.upper()]
    return list(reversed(entries))[:limit]


def get_state() -> dict:
    with get_db_session() as session:
        state = _read(session, STATE_KEY)
    return state if isinstance(state, dict) else {}


def set_state(**fields) -> None:
    with _lock, get_db_session() as session:
        state = _read(session, STATE_KEY)
        state = state if isinstance(state, dict) else {}
        state.update(fields)
        _write(session, STATE_KEY, state, "News Distribution Bot last run")
