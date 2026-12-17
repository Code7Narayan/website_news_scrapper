"""
Delivery log store for WhatsApp Channel Automation.
Uses a dedicated `whatsapp_delivery_logs` table with UNIQUE(news_id, channel_id)
to guarantee each article is published at most once per channel.
"""

import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text

from app.database import get_db_session
from app.utils.logger import get_logger

logger = get_logger(__name__)
_claim_lock = threading.RLock()
_table_ready = False


class DuplicateOrInProgressError(Exception):
    """Raised when an article is already published or currently being sent to the channel."""


def ensure_table() -> None:
    global _table_ready
    if _table_ready:
        return
    sql = """
    CREATE TABLE IF NOT EXISTS whatsapp_delivery_logs (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        news_id INT NOT NULL,
        news_title VARCHAR(512) NOT NULL DEFAULT '',
        news_url VARCHAR(1024) NOT NULL DEFAULT '',
        channel_id VARCHAR(128) NOT NULL,
        channel_name VARCHAR(255) NOT NULL DEFAULT '',
        status ENUM('pending', 'sending', 'published', 'failed') NOT NULL DEFAULT 'pending',
        attempts INT NOT NULL DEFAULT 0,
        message_id VARCHAR(255) NOT NULL DEFAULT '',
        sent_with_image TINYINT(1) NOT NULL DEFAULT 0,
        error_message TEXT NULL,
        next_retry_at DATETIME NULL,
        published_at DATETIME NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        UNIQUE KEY uq_wa_news_channel (news_id, channel_id),
        INDEX idx_wa_status (status),
        INDEX idx_wa_updated (updated_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """
    with get_db_session() as session:
        session.execute(text(sql))
    _table_ready = True


def recover_stale_sending(stale_minutes: int = 10) -> int:
    """
    If the worker crashed mid-send, move stale 'sending' rows to 'failed' with a note
    so an operator can inspect the channel before retrying (prevents blind duplicate sends).
    """
    ensure_table()
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=stale_minutes)
    with get_db_session() as session:
        res = session.execute(
            text(
                "UPDATE whatsapp_delivery_logs "
                "SET status = 'failed', "
                "    error_message = 'Interrupted while sending; check WhatsApp Channel before retrying', "
                "    next_retry_at = NULL "
                "WHERE status = 'sending' AND updated_at < :cutoff"
            ),
            {"cutoff": cutoff},
        )
        return res.rowcount or 0


def claim_article(news_id: int, title: str, url: str, channel_id: str, channel_name: str = "") -> int:
    """
    Atomically claim an article for sending.
    Raises DuplicateOrInProgressError if already published or currently sending.
    Returns the new attempt count.
    """
    ensure_table()
    with _claim_lock, get_db_session() as session:
        existing = session.execute(
            text(
                "SELECT id, status, attempts FROM whatsapp_delivery_logs "
                "WHERE news_id = :nid AND channel_id = :cid FOR UPDATE"
            ),
            {"nid": news_id, "cid": channel_id},
        ).fetchone()

        if existing:
            _, status, attempts = existing
            if status == "published":
                raise DuplicateOrInProgressError("Article is already published to this WhatsApp Channel.")
            if status == "sending":
                raise DuplicateOrInProgressError("Article is currently being sent to this WhatsApp Channel.")
            new_attempts = int(attempts or 0) + 1
            session.execute(
                text(
                    "UPDATE whatsapp_delivery_logs "
                    "SET status = 'sending', attempts = :att, news_title = :title, news_url = :url, "
                    "    channel_name = :cname, error_message = NULL, next_retry_at = NULL "
                    "WHERE news_id = :nid AND channel_id = :cid"
                ),
                {
                    "att": new_attempts,
                    "title": (title or "")[:512],
                    "url": (url or "")[:1024],
                    "cname": (channel_name or "")[:255],
                    "nid": news_id,
                    "cid": channel_id,
                },
            )
            return new_attempts

        session.execute(
            text(
                "INSERT INTO whatsapp_delivery_logs "
                "(news_id, news_title, news_url, channel_id, channel_name, status, attempts) "
                "VALUES (:nid, :title, :url, :cid, :cname, 'sending', 1)"
            ),
            {
                "nid": news_id,
                "title": (title or "")[:512],
                "url": (url or "")[:1024],
                "cid": channel_id,
                "cname": (channel_name or "")[:255],
            },
        )
        return 1


def mark_published(
    news_id: int,
    channel_id: str,
    message_id: str = "",
    sent_with_image: bool = False,
    note: str = "",
) -> None:
    ensure_table()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_db_session() as session:
        session.execute(
            text(
                "UPDATE whatsapp_delivery_logs "
                "SET status = 'published', message_id = :mid, sent_with_image = :img, "
                "    error_message = :note, next_retry_at = NULL, published_at = :pub_at "
                "WHERE news_id = :nid AND channel_id = :cid"
            ),
            {
                "mid": (message_id or "")[:255],
                "img": 1 if sent_with_image else 0,
                "note": (note or "")[:1000] or None,
                "pub_at": now_utc,
                "nid": news_id,
                "cid": channel_id,
            },
        )


def mark_failed(
    news_id: int,
    channel_id: str,
    error_message: str,
    attempts: int,
    retry_minutes: int,
    max_retries: int,
) -> Optional[datetime]:
    ensure_table()
    next_retry: Optional[datetime] = None
    if attempts <= max_retries:
        wait_mins = max(1, retry_minutes * attempts)
        next_retry = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=wait_mins)
    with get_db_session() as session:
        session.execute(
            text(
                "UPDATE whatsapp_delivery_logs "
                "SET status = 'failed', error_message = :err, next_retry_at = :retry_at "
                "WHERE news_id = :nid AND channel_id = :cid AND status != 'published'"
            ),
            {
                "err": (error_message or "Unknown error")[:2000],
                "retry_at": next_retry,
                "nid": news_id,
                "cid": channel_id,
            },
        )
    return next_retry


def reset_failed_for_retry(news_id: int, channel_id: str) -> bool:
    """Allow immediate retry of a failed article without touching published ones."""
    ensure_table()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_db_session() as session:
        res = session.execute(
            text(
                "UPDATE whatsapp_delivery_logs "
                "SET next_retry_at = :now_utc "
                "WHERE news_id = :nid AND channel_id = :cid AND status = 'failed'"
            ),
            {"now_utc": now_utc, "nid": news_id, "cid": channel_id},
        )
        return (res.rowcount or 0) > 0


def stats(channel_id: str = "", rating: str = "B") -> dict:
    ensure_table()
    rating = (rating or "B").upper()
    if rating == "ALL":
        rating_sql = "n.rating IN ('A', 'B', 'C', 'D')"
        rating_params: dict = {}
    else:
        rating_sql = "n.rating = :rating"
        rating_params = {"rating": rating}

    with get_db_session() as session:
        where_ch = "AND w.channel_id = :cid" if channel_id else ""
        params = {"cid": channel_id} if channel_id else {}

        published_count = session.execute(
            text(f"SELECT COUNT(*) FROM whatsapp_delivery_logs w WHERE w.status = 'published' {where_ch}"),
            params,
        ).scalar() or 0

        failed_count = session.execute(
            text(f"SELECT COUNT(*) FROM whatsapp_delivery_logs w WHERE w.status = 'failed' {where_ch}"),
            params,
        ).scalar() or 0

        last_pub = session.execute(
            text(f"SELECT MAX(w.published_at) FROM whatsapp_delivery_logs w WHERE w.status = 'published' {where_ch}"),
            params,
        ).scalar()

        if channel_id:
            pending_count = session.execute(
                text(
                    "SELECT COUNT(*) FROM news n "
                    f"WHERE n.status = 'published' AND {rating_sql} "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM whatsapp_delivery_logs w "
                    "  WHERE w.news_id = n.id AND w.channel_id = :cid AND w.status IN ('published', 'failed', 'sending')"
                    ")"
                ),
                {"cid": channel_id, **rating_params},
            ).scalar() or 0
        else:
            pending_count = session.execute(
                text(f"SELECT COUNT(*) FROM news n WHERE n.status = 'published' AND {rating_sql}"),
                rating_params,
            ).scalar() or 0

    return {
        "pending_count": int(pending_count),
        "published_count": int(published_count),
        "failed_count": int(failed_count),
        "last_published_at": (last_pub.isoformat() + "Z") if last_pub else None,
    }


def list_logs(status: Optional[str] = None, channel_id: str = "", limit: int = 50, offset: int = 0) -> list[dict]:
    ensure_table()
    clauses = []
    params: dict = {"limit": int(limit), "offset": int(offset)}
    if status and status in ("pending", "sending", "published", "failed"):
        clauses.append("status = :status")
        params["status"] = status
    if channel_id:
        clauses.append("channel_id = :cid")
        params["cid"] = channel_id
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        "SELECT id, news_id, news_title, news_url, channel_id, channel_name, status, attempts, "
        "       message_id, sent_with_image, error_message, next_retry_at, published_at, created_at, updated_at "
        f"FROM whatsapp_delivery_logs {where} "
        "ORDER BY updated_at DESC, id DESC LIMIT :limit OFFSET :offset"
    )
    with get_db_session() as session:
        rows = session.execute(text(sql), params).fetchall()
    out = []
    for r in rows:
        m = r._mapping
        out.append({
            "id": m["id"],
            "news_id": m["news_id"],
            "news_title": m["news_title"],
            "news_url": m["news_url"],
            "channel_id": m["channel_id"],
            "channel_name": m["channel_name"],
            "status": m["status"],
            "attempts": m["attempts"],
            "message_id": m["message_id"],
            "sent_with_image": bool(m["sent_with_image"]),
            "error_message": m["error_message"] or "",
            "next_retry_at": (m["next_retry_at"].isoformat() + "Z") if m["next_retry_at"] else None,
            "published_at": (m["published_at"].isoformat() + "Z") if m["published_at"] else None,
            "created_at": (m["created_at"].isoformat() + "Z") if m["created_at"] else None,
            "updated_at": (m["updated_at"].isoformat() + "Z") if m["updated_at"] else None,
        })
    return out
