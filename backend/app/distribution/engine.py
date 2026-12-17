"""
The bot's engine: one publishing cycle, duplicate protection, retries, restart recovery and its own scheduler.

Safety rules
  * A post is CLAIMED (status "sending", saved) before anything is sent, and a platform that is already published,
    or being sent right now, is refused. The same news is therefore never posted twice to the same platform, by the
    schedule, by a manual click, or after a restart.
  * If the service stops while a post is being sent, the claim stays; on the next start it is shown as failed with
    "check the channel" and is NOT sent again by itself (Telegram may already have it).
  * Temporary failures (network, rate limit, Telegram outage) are retried a limited number of times with a growing
    wait; permanent ones (bad token, no permission) wait for a person.
  * Only `news` rows that are published with the configured rating are ever posted. Existing news is never changed.
"""

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.distribution import config, selector, store, telegram, whatsapp
from app.utils.logger import get_logger

logger = get_logger(__name__)

try:
    from apscheduler.executors.pool import ThreadPoolExecutor
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.interval import IntervalTrigger
except Exception as exc:  # pragma: no cover
    logger.warning(f"News Distribution Bot: APScheduler unavailable: {exc}")
    BackgroundScheduler = None

JOB_ID = "dist_run"
STALE_MINUTES = 15
_run_lock = threading.Lock()
_scheduler: Optional["BackgroundScheduler"] = None


class DistributionError(Exception):
    """A refusal with a readable reason (shown to the person using the dashboard)."""


# ── what is still to do ───────────────────────────────────────────────

def due(record: Optional[dict], platform: str) -> bool:
    """Should the automatic run act on this platform for this news?"""
    sub = (record or {}).get(platform) or {}
    status = sub.get("status", "")
    if status == "":
        return True
    if platform == "telegram" and status == "failed" and not sub.get("permanent") and not sub.get("needs_check"):
        return bool(sub.get("next_retry_at")) and sub["next_retry_at"] <= store.now_iso()
    return False


def overall(record: Optional[dict], platforms: list[str]) -> str:
    """published | failed | pending, over the platforms that are switched on."""
    subs = [(record or {}).get(p) or {} for p in platforms]
    if any(s.get("status") == "failed" for s in subs):
        return "failed"
    if platforms and all(store.is_final(record, p) for p in platforms):
        return "published"
    return "pending"


def view(news: dict, record: Optional[dict]) -> dict:
    """A news with its per-platform state, for the dashboard."""
    platforms = config.enabled_platforms()
    out = {k: news[k] for k in ("id", "title", "summary", "url", "image_url", "category", "subcategory", "rating", "symbol", "published_at")}
    for p in config.PLATFORMS:
        sub = (record or {}).get(p) or store.blank_platform()
        out[p] = {k: sub.get(k) for k in ("status", "attempts", "last_error", "message_id", "published_at", "next_retry_at",
                                          "updated_at", "permanent", "needs_check", "log")}
    out["overall"] = overall(record, platforms)
    return out


def in_window(now: Optional[datetime] = None) -> bool:
    """Inside the daily publishing hours (server time)? No hours set means always."""
    start, end = config.get_str("dist_window_start"), config.get_str("dist_window_end")
    if not start or not end:
        return True
    now = now or datetime.now()
    minutes = now.hour * 60 + now.minute
    a, b = (int(start[:2]) * 60 + int(start[3:]), int(end[:2]) * 60 + int(end[3:]))
    return a <= minutes <= b if a <= b else (minutes >= a or minutes <= b)      # also works over midnight


# ── publishing one news ───────────────────────────────────────────────

def _client() -> telegram.Client:
    return telegram.Client(config.telegram_token(), config.get_str("dist_telegram_chat_id"))


def telegram_ready() -> Optional[str]:
    """None when Telegram can be used, else why not."""
    if not config.telegram_token():
        return "no Telegram bot token is saved"
    if not config.get_str("dist_telegram_chat_id"):
        return "no Telegram channel is set"
    return None


def publish_telegram(news: dict, trigger: str, client: Optional[telegram.Client] = None) -> dict:
    """Post to Telegram. Refuses a news that is already on the channel or is being sent."""
    max_attempts = config.get_int("dist_max_retries") + 1

    def claim(record: dict) -> None:
        sub = record["telegram"]
        if sub["status"] == "published":
            raise DistributionError("This news is already published on Telegram")
        if sub["status"] == "sending":
            raise DistributionError("This news is being posted to Telegram right now (or was interrupted: wait for the check, then retry)")
        sub.update(status="sending", attempts=sub["attempts"] + 1, trigger=trigger, updated_at=store.now_iso(), next_retry_at=None)

    record = store.mutate(news, claim)
    attempts = record["telegram"]["attempts"]
    try:
        message_id, note = (client or _client()).publish(news, config.get_bool("dist_telegram_send_image"))
    except telegram.TelegramError as exc:
        retry = exc.transient and attempts < max_attempts

        def failed(rec: dict) -> None:
            sub = rec["telegram"]
            wait = max(config.get_int("dist_retry_minutes") * 60 * attempts, exc.retry_after)
            sub.update(status="failed", last_error=str(exc)[:300], permanent=not retry, needs_check=False, updated_at=store.now_iso(),
                       next_retry_at=(datetime.utcnow() + timedelta(seconds=wait)).isoformat(timespec="seconds") + "Z" if retry else None)
            store.attempt(sub, False, str(exc), trigger)

        record = store.mutate(news, failed)
        store.log("WARNING" if retry else "ERROR",
                  f"Telegram failed ({'will retry' if retry else 'needs attention'}): {exc}", news["id"])
        return record

    def done(rec: dict) -> None:
        sub = rec["telegram"]
        sub.update(status="published", message_id=message_id, published_at=store.now_iso(), last_error=note, permanent=False,
                   needs_check=False, next_retry_at=None, updated_at=store.now_iso())
        store.attempt(sub, True, note, trigger)

    record = store.mutate(news, done)
    store.log("INFO", f"Published to Telegram (message {message_id}){f'; {note}' if note else ''}: {news['title'][:90]}", news["id"])
    return record


def queue_whatsapp(news: dict, trigger: str) -> dict:
    """Prepare the WhatsApp post. Refuses one that is already posted or skipped."""
    def change(record: dict) -> None:
        sub = record["whatsapp"]
        if sub["status"] in ("posted", "skipped"):
            raise DistributionError(f"This news is already marked {sub['status']} for WhatsApp")
        if sub["status"] == "queued":
            return
        sub.update(status="queued", attempts=sub["attempts"] + 1, trigger=trigger, updated_at=store.now_iso(), last_error="")
        store.attempt(sub, True, "prepared for posting", trigger)

    record = store.mutate(news, change)
    store.log("INFO", f"WhatsApp post prepared: {news['title'][:90]}", news["id"])
    return record


def mark_whatsapp(news_id: int, status: str, who: str = "operator") -> dict:
    if status not in ("posted", "skipped", "queued"):
        raise DistributionError("Status must be posted, skipped or queued")
    news = selector.get(news_id, require_eligible=False)
    if news is None:
        raise DistributionError("That news no longer exists")

    def change(record: dict) -> None:
        sub = record["whatsapp"]
        if not sub["status"] and status != "queued":
            raise DistributionError("Prepare the WhatsApp post first")
        if sub["status"] == status:
            return
        sub.update(status=status, updated_at=store.now_iso(), trigger=who,
                   published_at=store.now_iso() if status == "posted" else None)
        store.attempt(sub, status != "skipped", f"marked {status}", who)

    record = store.mutate(news, change)
    store.log("INFO", f"WhatsApp post marked {status} by {who}: {news['title'][:90]}", news_id)
    return record


def retry(news_id: int, platform: str, who: str = "operator") -> dict:
    """Manual retry of a failed Telegram post, or put a skipped WhatsApp post back in the queue."""
    news = selector.get(news_id)
    if news is None:
        raise DistributionError("That news is not eligible any more (it must be published with the configured rating)")
    recover_stale()
    record = store.get(news_id)
    if platform == "telegram":
        if not record or record["telegram"]["status"] != "failed":
            raise DistributionError("Only a failed Telegram post can be retried")
        problem = telegram_ready()
        if problem:
            raise DistributionError(f"Telegram is not ready: {problem}")
        store.mutate(news, lambda rec: rec["telegram"].update(status="", permanent=False, needs_check=False))
        return publish_telegram(news, who)
    if platform == "whatsapp":
        store.mutate(news, lambda rec: rec["whatsapp"].update(status="") if rec["whatsapp"]["status"] == "skipped" else None)
        return queue_whatsapp(news, who)
    raise DistributionError("Unknown platform")


def publish_now(news_id: int, platforms: list[str], who: str = "operator") -> dict:
    """Manual publish of one news to the chosen platforms. Returns the saved record."""
    news = selector.get(news_id)
    if news is None:
        raise DistributionError("That news is not eligible: it must be published with the configured rating")
    recover_stale()
    record = store.get(news_id)
    wanted = [p for p in platforms if p in config.PLATFORMS]
    if not wanted:
        raise DistributionError("Choose Telegram, WhatsApp or both")
    if "telegram" in wanted:
        problem = telegram_ready()
        if problem:
            raise DistributionError(f"Telegram is not ready: {problem}")
        if record and record["telegram"]["status"] == "failed":
            store.mutate(news, lambda rec: rec["telegram"].update(status="", permanent=False, needs_check=False))
        record = publish_telegram(news, who)
    if "whatsapp" in wanted:
        record = queue_whatsapp(news, who)
    return record


# ── a cycle ───────────────────────────────────────────────────────────

def _ago(minutes: int) -> str:
    return (datetime.utcnow() - timedelta(minutes=minutes)).isoformat(timespec="seconds") + "Z"


def recover_stale(minutes: int = STALE_MINUTES) -> int:
    """A post stuck as 'sending' (the service stopped, or a thread died) may or may not have reached Telegram.
    It is shown as failed for a manual check and never resent by itself."""
    fixed = 0
    for record in store.all_records():
        sub = record.get("telegram") or {}
        if sub.get("status") == "sending" and (sub.get("updated_at") or "") <= _ago(minutes):
            news = {"id": record["news_id"], "title": record.get("title", ""), "slug": record.get("slug", ""), "rating": record.get("rating", "")}

            def change(rec: dict) -> None:
                s = rec["telegram"]
                s.update(status="failed", last_error="Interrupted while posting (the service stopped). Check the channel; retry only if the post is missing.",
                         permanent=False, needs_check=True, next_retry_at=None, updated_at=store.now_iso())
                store.attempt(s, False, "interrupted", "recovery")

            store.mutate(news, change)
            store.log("WARNING", f"Post #{record['news_id']} was interrupted; marked failed for a manual check", record["news_id"])
            fixed += 1
    return fixed


def run_once(trigger: str = "auto", force: bool = False) -> dict:
    """One publishing cycle. `force` (Run now) ignores pause, the automatic switch and the daily hours."""
    if not _run_lock.acquire(blocking=False):
        return {"skipped": True, "reason": "already_running"}
    summary = {"trigger": trigger, "considered": 0, "published": 0, "failed": 0, "queued": 0, "skipped_reason": ""}
    try:
        if not force:
            if not config.get_bool("dist_running"):
                summary["skipped_reason"] = "bot_stopped"
            elif config.get_bool("dist_paused"):
                summary["skipped_reason"] = "paused"
            elif not config.get_bool("dist_auto_publish"):
                summary["skipped_reason"] = "automatic_publishing_off"
            elif not in_window():
                summary["skipped_reason"] = "outside_publishing_hours"
        if summary["skipped_reason"]:
            return {**summary, "skipped": True}
        recover_stale()
        platforms = config.enabled_platforms()
        if not platforms:
            summary["skipped_reason"] = "no_platform_enabled"
            return {**summary, "skipped": True}
        problem = telegram_ready() if "telegram" in platforms else None
        if problem:
            store.log("WARNING", f"Telegram skipped: {problem}")
            platforms = [p for p in platforms if p != "telegram"]
        records = {r["news_id"]: r for r in store.all_records()}
        work = []
        for news in selector.eligible(limit=300, since_hours=config.get_int("dist_max_age_hours"), newest_first=False):
            rec = records.get(news["id"])
            if any(due(rec, p) for p in platforms):
                work.append((news, rec))
            if len(work) >= config.get_int("dist_max_per_run"):
                break
        summary["considered"] = len(work)
        for index, (news, rec) in enumerate(work):
            if index and config.get_int("dist_delay_seconds"):
                time.sleep(config.get_int("dist_delay_seconds"))
            if "telegram" in platforms and due(rec, "telegram"):
                try:
                    result = publish_telegram(news, trigger)
                    summary["published" if result["telegram"]["status"] == "published" else "failed"] += 1
                except DistributionError as exc:
                    store.log("INFO", f"Telegram skipped: {exc}", news["id"])
            if "whatsapp" in platforms and due(rec, "whatsapp"):
                try:
                    queue_whatsapp(news, trigger)
                    summary["queued"] += 1
                except DistributionError as exc:
                    store.log("INFO", f"WhatsApp skipped: {exc}", news["id"])
        store.log("INFO", f"Run ({trigger}): {summary['considered']} news, {summary['published']} published, "
                          f"{summary['failed']} failed, {summary['queued']} prepared for WhatsApp")
    except Exception as exc:
        logger.error(f"Distribution run failed: {exc}", exc_info=True)
        summary["error"] = f"{type(exc).__name__}: {exc}"[:300]
        store.log("ERROR", f"Run failed: {summary['error']}")
    finally:
        _run_lock.release()
    if not summary["skipped_reason"]:
        try:
            store.set_state(last_run_at=store.now_iso(), last_run=summary)
        except Exception as exc:
            logger.warning(f"Could not save the last run: {exc}")
    return summary


# ── the bot's own scheduler ───────────────────────────────────────────

def _tick() -> None:
    try:
        run_once("auto")
    except Exception as exc:
        logger.error(f"Distribution tick failed: {exc}", exc_info=True)


def _schedule(first_in_seconds: int = 20) -> None:
    if _scheduler is None or not _scheduler.running:
        return
    _scheduler.add_job(_tick, IntervalTrigger(minutes=config.get_int("dist_interval_minutes"), timezone=timezone.utc), id=JOB_ID,
                       name="News Distribution Bot", replace_existing=True,
                       next_run_time=datetime.now(timezone.utc) + timedelta(seconds=first_in_seconds))


def init() -> None:
    """At application start. Resumes automatically if the bot was running before the restart."""
    global _scheduler
    if BackgroundScheduler is None or (_scheduler and _scheduler.running):
        return
    try:
        _scheduler = BackgroundScheduler(timezone=timezone.utc, executors={"default": ThreadPoolExecutor(1)},
                                         job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 600})
        _scheduler.start()
        recover_stale(0)                  # a fresh process has nothing in flight
        if config.get_bool("dist_running"):
            _schedule()
        logger.info(f"News Distribution Bot ready ({'running' if config.get_bool('dist_running') else 'stopped'})")
    except Exception as exc:
        logger.error(f"News Distribution Bot could not start: {exc}")


def shutdown() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None


def start(user_id: Optional[int] = None) -> None:
    config.save({"dist_running": "true", "dist_paused": "false"}, user_id)
    init()
    _schedule()
    store.log("INFO", "Bot started")


def stop(user_id: Optional[int] = None) -> None:
    config.save({"dist_running": "false"}, user_id)
    if _scheduler and _scheduler.get_job(JOB_ID):
        _scheduler.remove_job(JOB_ID)
    store.log("INFO", "Bot stopped")


def set_paused(paused: bool, user_id: Optional[int] = None) -> None:
    config.save({"dist_paused": str(paused).lower()}, user_id)
    store.log("INFO", "Bot paused" if paused else "Bot resumed")


def set_auto(enabled: bool, user_id: Optional[int] = None) -> None:
    config.save({"dist_auto_publish": str(enabled).lower()}, user_id)
    store.log("INFO", "Automatic publishing " + ("enabled" if enabled else "disabled"))


def reschedule() -> None:
    """After a settings change: use the new interval."""
    if config.get_bool("dist_running"):
        job = _scheduler.get_job(JOB_ID) if _scheduler else None
        _schedule(first_in_seconds=20 if job is None else 5)


def status() -> dict:
    job = _scheduler.get_job(JOB_ID) if _scheduler else None
    nxt = job.next_run_time if job and job.next_run_time else None
    state = store.get_state()
    return {
        "running": config.get_bool("dist_running"), "paused": config.get_bool("dist_paused"),
        "auto_publish": config.get_bool("dist_auto_publish"), "scheduler_alive": bool(_scheduler and _scheduler.running),
        "in_window": in_window(), "busy": _run_lock.locked(),
        "next_run": nxt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if nxt and config.get_bool("dist_running") else None,
        "last_run_at": state.get("last_run_at"), "last_run": state.get("last_run"),
        "interval_minutes": config.get_int("dist_interval_minutes"),
    }
