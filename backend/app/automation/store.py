"""
Persistence for web-news items using the existing tables only.

scraped_pdfs column            use for a web item
  pdf_url                      article URL
  url_hash                     sha256("wf1:" + url)
  company_name                 source headline
  announcement_type            "wf1|<source id>"
  announcement_date            publisher's date (UTC)
  status                       wf1_* (below)
  extracted_text               JSON record: content, access, steps, result, history
  content_hash                 fingerprint of the article text
  symbol                       primary mapped stock
  local_path                   generated image
  extract_attempts/ai_attempts retry counters
  final_impact_score/grade     score and A-D grade
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError

from app.automation.textutil import db_safe, sha256
from app.database import ScrapedPDF, ScraperLog, get_db_session
from app.utils.logger import get_logger

logger = get_logger(__name__)

PREFIX = "wf1"


class S:
    EXTRACT_RETRY = "wf1_extract_retry"
    EXTRACT_FAILED = "wf1_extract_failed"
    RESTRICTED = "wf1_restricted"
    INVALID = "wf1_invalid"
    DUPLICATE = "wf1_duplicate"
    UPLOADED = "wf1_already_uploaded"
    PENDING = "wf1_pending"
    APPROVED = "wf1_approved"
    PROCESSING = "wf1_processing"
    RETRY = "wf1_retry"
    FAILED = "wf1_failed"
    LOW_SCORE = "wf1_low_score"            # score below the minimum: website draft, no image
    LEGAL_REVIEW = "wf1_legal_review"      # task 5 answered Yes: website draft, no image
    REJECTED = "wf1_rejected"
    CANCELLED = "wf1_cancelled"
    EXPIRED = "wf1_expired"
    PUBLISHED = "wf1_published"
    DELETED = "wf1_deleted"                # removed by a person; only a small record stays so the story is not collected again


ALL_STATUSES = [v for k, v in vars(S).items() if k.isupper()]
# items in these states are not a valid "we already have this story" reference
NOT_A_REFERENCE = (S.EXTRACT_RETRY, S.EXTRACT_FAILED, S.RESTRICTED, S.INVALID, S.FAILED, S.EXPIRED, S.DELETED)
SKIPPED = (S.RESTRICTED, S.INVALID, S.DUPLICATE, S.UPLOADED, S.LOW_SCORE, S.LEGAL_REVIEW, S.REJECTED, S.CANCELLED, S.EXPIRED)
# uploaded to the website as drafts that wait for a person
WEBSITE_DRAFTS = (S.LOW_SCORE, S.LEGAL_REVIEW)


@dataclass
class Item:
    id: int
    url: str
    status: str
    title: str
    source_id: str
    symbol: str
    record: dict
    error: str
    extract_attempts: int
    ai_attempts: int
    next_retry_at: Optional[datetime]
    local_path: str
    score: Optional[int]
    grade: str
    published: Optional[datetime]
    created_at: Optional[datetime]
    updated_at: Optional[datetime]


def url_key(url: str) -> str:
    return sha256(f"{PREFIX}:{url}")


def _dump(record: dict) -> str:
    return db_safe(json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str))


def _load(raw: Optional[str]) -> dict:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _item(row: ScrapedPDF) -> Item:
    return Item(
        id=row.id, url=row.pdf_url, status=row.status, title=row.company_name or "",
        source_id=(row.announcement_type or "").partition("|")[2], symbol=row.symbol or "",
        record=_load(row.extracted_text), error=row.last_error or "",
        extract_attempts=row.extract_attempts or 0, ai_attempts=row.ai_attempts or 0,
        next_retry_at=row.next_retry_at, local_path=row.local_path or "",
        score=row.final_impact_score, grade=row.final_impact_grade or "",
        published=row.announcement_date, created_at=row.discovered_at, updated_at=row.updated_at,
    )


def note(record: dict, event: str) -> dict:
    history = record.setdefault("history", [])
    history.append({"at": datetime.utcnow().isoformat(timespec="seconds"), "event": event[:300]})
    del history[:-40]
    return record


def known_keys(keys: Iterable[str]) -> set:
    keys = list(keys)
    if not keys:
        return set()
    with get_db_session() as session:
        rows = session.query(ScrapedPDF.url_hash).filter(ScrapedPDF.url_hash.in_(keys)).all()
        return {r[0] for r in rows}


def create(url: str, source_id: str, title: str, status: str, record: dict, *,
           error: str = "", fingerprint: str = "", published: Optional[datetime] = None) -> Optional[int]:
    now = datetime.utcnow()
    row = ScrapedPDF(
        pdf_url=db_safe(url)[:2048], url_hash=url_key(url), company_name=db_safe(title)[:512],
        announcement_type=f"{PREFIX}|{source_id}"[:255], announcement_date=published,
        status=status, extracted_text=_dump(record), content_hash=fingerprint or None,
        last_error=db_safe(error)[:2000] or None, discovered_at=now, updated_at=now,
        download_attempts=0, extract_attempts=0, ai_attempts=0, ocr_used=False,
    )
    try:
        with get_db_session() as session:
            session.add(row)
            session.flush()
            return row.id
    except IntegrityError:
        return None     # another run recorded the same URL first


def get(item_id: int) -> Optional[Item]:
    with get_db_session() as session:
        row = session.get(ScrapedPDF, item_id)
        if row is None or not row.status.startswith(PREFIX):
            return None
        return _item(row)


_COLUMNS = {
    "status": "status", "title": "company_name", "symbol": "symbol", "error": "last_error",
    "local_path": "local_path", "next_retry_at": "next_retry_at", "extract_attempts": "extract_attempts",
    "ai_attempts": "ai_attempts", "score": "final_impact_score", "grade": "final_impact_grade",
    "fingerprint": "content_hash", "published": "announcement_date", "processed_at": "processed_at",
}
_LIMITS = {"title": 512, "symbol": 50, "error": 2000, "local_path": 1024}


def save(item_id: int, record: Optional[dict] = None, **fields) -> None:
    with get_db_session() as session:
        row = session.get(ScrapedPDF, item_id)
        if row is None:
            return
        if record is not None:
            row.extracted_text = _dump(record)
        for name, value in fields.items():
            if isinstance(value, str) and name in _LIMITS:
                value = db_safe(value)[: _LIMITS[name]]
            setattr(row, _COLUMNS[name], value)
        row.updated_at = datetime.utcnow()


def transition(item_id: int, allowed: Iterable[str], target: str) -> bool:
    """Atomic status change; False if the item is no longer in an allowed state."""
    with get_db_session() as session:
        result = session.execute(
            update(ScrapedPDF)
            .where(ScrapedPDF.id == item_id, ScrapedPDF.status.in_(list(allowed)))
            .values(status=target, updated_at=datetime.utcnow())
        )
        return result.rowcount == 1


def due(statuses: Iterable[str], limit: int) -> list[Item]:
    now = datetime.utcnow()
    with get_db_session() as session:
        rows = (
            session.query(ScrapedPDF)
            .filter(ScrapedPDF.status.in_(list(statuses)))
            .filter((ScrapedPDF.next_retry_at.is_(None)) | (ScrapedPDF.next_retry_at <= now))
            .order_by(ScrapedPDF.discovered_at.asc(), ScrapedPDF.id.asc())
            .limit(limit)
            .all()
        )
        return [_item(r) for r in rows]


def older_than(statuses: Iterable[str], cutoff: datetime, limit: int = 500, by_update: bool = False) -> list[Item]:
    column = ScrapedPDF.updated_at if by_update else ScrapedPDF.discovered_at
    with get_db_session() as session:
        rows = (
            session.query(ScrapedPDF)
            .filter(ScrapedPDF.status.in_(list(statuses)), column < cutoff)
            .order_by(ScrapedPDF.id.asc())
            .limit(limit)
            .all()
        )
        return [_item(r) for r in rows]


def trimmable(statuses: Iterable[str], cutoff: datetime, limit: int = 200) -> list[Item]:
    with get_db_session() as session:
        rows = (
            session.query(ScrapedPDF)
            .filter(ScrapedPDF.status.in_(list(statuses)), ScrapedPDF.updated_at < cutoff,
                    ScrapedPDF.processed_at.is_(None))
            .limit(limit)
            .all()
        )
        return [_item(r) for r in rows]


def references(days: int = 7, limit: int = 600, exclude_id: Optional[int] = None) -> list[Item]:
    """Previously scraped or rewritten web items to compare a new story against."""
    cutoff = datetime.utcnow() - timedelta(days=days)
    with get_db_session() as session:
        query = (
            session.query(ScrapedPDF)
            .filter(ScrapedPDF.status.like(f"{PREFIX}%"), ScrapedPDF.status.notin_(list(NOT_A_REFERENCE)),
                    ScrapedPDF.discovered_at >= cutoff)
        )
        if exclude_id:
            query = query.filter(ScrapedPDF.id != exclude_id)
        return [_item(r) for r in query.order_by(ScrapedPDF.id.desc()).limit(limit).all()]


def listing(statuses: Optional[list] = None, search: str = "", source_id: str = "",
            limit: int = 50, offset: int = 0) -> tuple[int, list[Item]]:
    with get_db_session() as session:
        query = session.query(ScrapedPDF).filter(ScrapedPDF.status.like(f"{PREFIX}%"))
        if statuses:
            query = query.filter(ScrapedPDF.status.in_(statuses))
        else:                      # deleted items are not part of "all news"
            query = query.filter(ScrapedPDF.status != S.DELETED)
        if source_id:
            query = query.filter(ScrapedPDF.announcement_type == f"{PREFIX}|{source_id}")
        if search:
            like = f"%{search}%"
            query = query.filter(ScrapedPDF.company_name.ilike(like) | ScrapedPDF.symbol.ilike(like))
        total = query.count()
        rows = query.order_by(ScrapedPDF.id.desc()).offset(offset).limit(limit).all()
        return total, [_item(r) for r in rows]


def created_since(hours: int) -> int:
    """How many web items were first found in the last `hours`."""
    with get_db_session() as session:
        return session.query(func.count(ScrapedPDF.id)).filter(
            ScrapedPDF.status.like(f"{PREFIX}%"), ScrapedPDF.discovered_at >= datetime.utcnow() - timedelta(hours=hours)).scalar() or 0


def counts(since_hours: Optional[int] = None) -> dict:
    with get_db_session() as session:
        query = session.query(ScrapedPDF.status, func.count(ScrapedPDF.id)).filter(ScrapedPDF.status.like(f"{PREFIX}%"))
        if since_hours:
            query = query.filter(ScrapedPDF.updated_at >= datetime.utcnow() - timedelta(hours=since_hours))
        return {status: count for status, count in query.group_by(ScrapedPDF.status).all()}


def log(level: str, message: str, item_id: Optional[int] = None, stage: str = PREFIX,
        extra: Optional[dict] = None) -> None:
    text = db_safe(message)[:4000]
    getattr(logger, level.lower(), logger.info)(f"[{stage}{f' #{item_id}' if item_id else ''}] {text}")
    try:
        with get_db_session() as session:
            session.add(ScraperLog(
                pdf_id=item_id, level=level.upper(), stage=stage[:50], message=text,
                extra_data=db_safe(json.dumps(extra, default=str))[:60000] if extra else None,
                created_at=datetime.utcnow(),
            ))
    except Exception as exc:
        logger.warning(f"Could not write automation log: {exc}")
