"""
Independent background worker for WhatsApp Channel Automation.
Runs on its own APScheduler instance; never blocks or touches Telegram or the scraper.
"""

import threading
import time
from datetime import datetime, timezone
from typing import Optional

from app.utils.logger import get_logger
from app.utils.media import resolve_image_bytes
from app.whatsapp_automation import client, config, formatter, selector, store

logger = get_logger(__name__)

try:
    from apscheduler.executors.pool import ThreadPoolExecutor
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.interval import IntervalTrigger
except Exception as exc:  # pragma: no cover
    logger.warning(f"WhatsApp Automation: APScheduler unavailable: {exc}")
    BackgroundScheduler = None

JOB_ID = "wa_auto_publish"
_run_lock = threading.Lock()
_scheduler: Optional["BackgroundScheduler"] = None
_state = {
    "busy": False,
    "last_run_at": None,
    "last_run_summary": None,
}


def init() -> None:
    """Initialize table, recover stale claims, start local Node service if session exists, and start scheduler."""
    store.ensure_table()
    recovered = store.recover_stale_sending()
    if recovered:
        logger.warning(f"WhatsApp Automation: moved {recovered} interrupted 'sending' record(s) to 'failed'")
    client.start_service()
    _start_scheduler()


def shutdown() -> None:
    global _scheduler
    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            pass
        _scheduler = None
    client.stop_service()


def _start_scheduler() -> None:
    global _scheduler
    if BackgroundScheduler is None or _scheduler is not None:
        return
    _scheduler = BackgroundScheduler(
        executors={"default": ThreadPoolExecutor(1)},
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 120},
    )
    _scheduler.start()
    reschedule()


def reschedule() -> None:
    if _scheduler is None:
        return
    minutes = config.get_int("wa_interval_minutes")
    _scheduler.add_job(
        run_once,
        trigger=IntervalTrigger(minutes=minutes),
        id=JOB_ID,
        kwargs={"trigger": "scheduler", "manual": False},
        replace_existing=True,
    )


def worker_status() -> dict:
    next_run = None
    if _scheduler is not None:
        job = _scheduler.get_job(JOB_ID)
        if job and job.next_run_time:
            next_run = job.next_run_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "enabled": config.get_bool("wa_enabled"),
        "busy": _state["busy"],
        "interval_minutes": config.get_int("wa_interval_minutes"),
        "next_run": next_run,
        "last_run_at": _state["last_run_at"],
        "last_run_summary": _state["last_run_summary"],
    }


def publish_article(news: dict, channel_id: str, channel_name: str = "") -> dict:
    """Claim and publish a single article to the selected WhatsApp Channel."""
    attempts = store.claim_article(
        news_id=news["id"],
        title=news.get("title", ""),
        url=news.get("url", ""),
        channel_id=channel_id,
        channel_name=channel_name,
    )
    text_body = formatter.format_news_post(news)
    send_img = config.get_bool("wa_send_image")
    img_url = news.get("image_url", "") if send_img else ""
    img_thumb = news.get("thumbnail", "") if send_img else ""
    img_b64 = ""
    img_mime = ""
    img_name = ""
    if send_img and (img_url or img_thumb):
        resolved = resolve_image_bytes(image_url=img_url, thumbnail=img_thumb)
        if resolved:
            import base64
            raw_bytes, img_name, img_mime = resolved
            img_b64 = base64.b64encode(raw_bytes).decode("ascii")
    try:
        result = client.publish(
            channel_id=channel_id,
            text=text_body,
            image_url=img_url,
            fallback_to_text=True,
            image_base64=img_b64,
            image_mime=img_mime,
            image_filename=img_name,
        )
        if not result.get("ok"):
            raise client.WhatsAppServiceError(result.get("error") or "Publishing did not report success")
        store.mark_published(
            news_id=news["id"],
            channel_id=channel_id,
            message_id=result.get("message_id", ""),
            sent_with_image=bool(result.get("sent_with_image")),
            note=result.get("note", ""),
        )
        return {"ok": True, "news_id": news["id"], "message_id": result.get("message_id", "")}
    except Exception as exc:
        store.mark_failed(
            news_id=news["id"],
            channel_id=channel_id,
            error_message=str(exc),
            attempts=attempts,
            retry_minutes=config.get_int("wa_retry_minutes"),
            max_retries=config.get_int("wa_max_retries"),
        )
        return {"ok": False, "news_id": news["id"], "error": str(exc)}


def run_once(trigger: str = "scheduler", manual: bool = False) -> dict:
    """Execute one publishing cycle."""
    if not _run_lock.acquire(blocking=False):
        return {"skipped": True, "reason": "already_running"}

    _state["busy"] = True
    summary = {"trigger": trigger, "published": 0, "failed": 0, "skipped_reason": ""}
    try:
        if not manual and not config.get_bool("wa_enabled"):
            summary["skipped_reason"] = "automation_disabled"
            return summary

        channel_id = config.get_str("wa_channel_id")
        channel_name = config.get_str("wa_channel_name")
        if not channel_id or not channel_id.endswith("@newsletter"):
            summary["skipped_reason"] = "no_channel_selected"
            return summary

        wa_status = client.get_status()
        if not wa_status.get("connected"):
            summary["skipped_reason"] = "whatsapp_not_connected"
            return summary

        articles = selector.fetch_due_articles(
            channel_id=channel_id,
            limit=config.get_int("wa_max_per_run"),
            since_hours=config.get_int("wa_max_age_hours"),
            rating=config.get_str("wa_rating"),
        )
        delay = config.get_int("wa_delay_seconds")

        for idx, article in enumerate(articles):
            try:
                res = publish_article(article, channel_id, channel_name)
                if res.get("ok"):
                    summary["published"] += 1
                else:
                    summary["failed"] += 1
            except store.DuplicateOrInProgressError:
                continue
            if idx < len(articles) - 1 and delay > 0:
                time.sleep(delay)

        return summary
    finally:
        _state["busy"] = False
        _state["last_run_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        _state["last_run_summary"] = summary
        _run_lock.release()
