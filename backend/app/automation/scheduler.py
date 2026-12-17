"""
24/7 scheduler for the news workflow. Separate from the NSE-era settings, so
starting or stopping it never touches anything else.

  one job per website   checks that website on its own interval
  one writing job       writes and publishes approved news, retries, housekeeping

Jobs run on a single worker thread, one at a time, so the workflow lock is never
contested and the same website can never run twice at once (an overdue job is
merged into one run). Changing one website's interval reschedules only that
website. The jobs always exist; `wf1_enabled` decides whether a tick does
anything, so the on/off state survives restarts.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

from app.automation import config, runtime, sources, workflow
from app.utils.logger import get_logger

logger = get_logger(__name__)

try:
    from apscheduler.executors.pool import ThreadPoolExecutor
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.interval import IntervalTrigger
except Exception as exc:  # pragma: no cover
    logger.warning(f"News automation: APScheduler unavailable: {exc}")
    BackgroundScheduler = None
    IntervalTrigger = None

JOB_ID = "wf1_news"                 # writing, retries and housekeeping
SOURCE_PREFIX = "wf1_src_"
_scheduler: Optional["BackgroundScheduler"] = None
_interval = 0
_scheduled: dict[str, int] = {}     # website id -> minutes it is currently scheduled with
_STAGGER_SECONDS = 4


def _tick() -> None:
    """Writing / retries / housekeeping.

    Stopping the scheduler stops collecting news; it never strands what a person already approved,
    so approved articles are still written, given their image and published.
    """
    try:
        _apply_interval()
        if config.get_bool("wf1_enabled"):
            result = workflow.run("schedule", collect=False)
        else:
            result = workflow.process_approved()
        if result.get("reason") == "already_running":      # a run is winding down: look again shortly
            _writer_in(60)
    except Exception as exc:
        logger.error(f"News automation tick failed: {exc}", exc_info=True)


def _writer_in(seconds: int) -> None:
    if _scheduler and _scheduler.running and _scheduler.get_job(JOB_ID):
        _scheduler.modify_job(JOB_ID, next_run_time=datetime.now(timezone.utc) + timedelta(seconds=seconds))


def _check_website(source_id: str) -> None:
    try:
        if config.get_bool("wf1_enabled"):
            workflow.collect_source(source_id, "schedule")
    except Exception as exc:
        logger.error(f"Scheduled check of {source_id} failed: {exc}", exc_info=True)


def _apply_interval() -> None:
    global _interval
    wanted = config.get_int("wf1_interval_minutes")
    if _scheduler and wanted != _interval:
        _scheduler.reschedule_job(JOB_ID, trigger=IntervalTrigger(minutes=wanted, timezone=timezone.utc))
        _interval = wanted


def _first_run(source_id: str, minutes: int, position: int) -> datetime:
    """Carry on from the last check when it was recent; otherwise start soon, one website after another."""
    now = datetime.now(timezone.utc)
    soon = now + timedelta(seconds=5 + position * _STAGGER_SECONDS)
    checked = sources.health().get(source_id, {}).get("checked_at")
    if checked:
        try:
            due = datetime.fromisoformat(checked.replace("Z", "+00:00")) + timedelta(minutes=minutes)
            if due > soon:
                return due
        except ValueError:
            pass
    return soon


def sync_jobs() -> None:
    """Make the jobs match the websites that are on. Only a website whose interval changed is touched."""
    if _scheduler is None or not _scheduler.running:
        return
    wanted = {s.id: sources.interval_of(s) for s in sources.enabled()}
    for job in _scheduler.get_jobs():
        if job.id.startswith(SOURCE_PREFIX) and job.id[len(SOURCE_PREFIX):] not in wanted:
            _scheduler.remove_job(job.id)
            _scheduled.pop(job.id[len(SOURCE_PREFIX):], None)
    for position, (source_id, minutes) in enumerate(wanted.items()):
        if _scheduled.get(source_id) == minutes and _scheduler.get_job(SOURCE_PREFIX + source_id):
            continue
        trigger = IntervalTrigger(minutes=minutes, timezone=timezone.utc)
        first = _first_run(source_id, minutes, position)
        if _scheduler.get_job(SOURCE_PREFIX + source_id):
            _scheduler.reschedule_job(SOURCE_PREFIX + source_id, trigger=trigger)
            _scheduler.modify_job(SOURCE_PREFIX + source_id, next_run_time=first)
        else:
            _scheduler.add_job(_check_website, trigger, args=[source_id], id=SOURCE_PREFIX + source_id,
                               name=f"Check {source_id}", next_run_time=first)
        _scheduled[source_id] = minutes


def init() -> None:
    """Called once at application start."""
    global _scheduler, _interval
    if BackgroundScheduler is None or (_scheduler and _scheduler.running):
        return
    try:
        _interval = config.get_int("wf1_interval_minutes")
        _scheduler = BackgroundScheduler(
            timezone=timezone.utc,
            executors={"default": ThreadPoolExecutor(1)},          # one job at a time
            job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 1800},
        )
        _scheduler.add_job(_tick, IntervalTrigger(minutes=_interval, timezone=timezone.utc), id=JOB_ID,
                           name="Web news writing", next_run_time=datetime.now(timezone.utc) + timedelta(seconds=45))
        _scheduler.start()
        _scheduled.clear()
        sync_jobs()
        logger.info(f"News automation scheduler ready ({len(_scheduled)} websites, "
                    f"{'running' if config.get_bool('wf1_enabled') else 'stopped'})")
    except Exception as exc:
        logger.error(f"News automation scheduler could not start: {exc}")


def shutdown() -> None:
    global _scheduler
    runtime.cancel_requested.set()      # finish the current item, then stop
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
    _scheduled.clear()


def _align_to_now() -> None:
    """On Start: websites that are due are checked right away (one after another), the others keep their rhythm."""
    if _scheduler is None:
        return
    for position, source in enumerate(sources.enabled()):
        job = _scheduler.get_job(SOURCE_PREFIX + source.id)
        if job:
            _scheduler.modify_job(job.id, next_run_time=_first_run(source.id, sources.interval_of(source), position))
    _scheduler.modify_job(JOB_ID, next_run_time=datetime.now(timezone.utc) + timedelta(seconds=30))


def start(user_id: Optional[int] = None) -> None:
    config.save({"wf1_enabled": "true"}, user_id)
    runtime.cancel_requested.clear()
    init()
    _apply_interval()
    sync_jobs()
    _align_to_now()


def stop(user_id: Optional[int] = None) -> None:
    config.save({"wf1_enabled": "false"}, user_id)
    runtime.cancel_requested.set()          # the run in progress finishes its current article and ends
    _writer_in(20)                          # then approved articles carry on without the website checks


def refresh() -> None:
    _apply_interval()
    sync_jobs()


def schedule_info(source_id: str) -> dict:
    """When this website is checked: interval, last check and next check."""
    job = _scheduler.get_job(SOURCE_PREFIX + source_id) if _scheduler else None
    enabled = config.get_bool("wf1_enabled")
    entry = sources.health().get(source_id) or {}
    return {
        "last_run": entry.get("checked_at"),
        "next_run": job.next_run_time.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                    if enabled and job and job.next_run_time else None,
        "running": source_id in runtime.busy_sources(),
    }


def status() -> dict:
    job = _scheduler.get_job(JOB_ID) if _scheduler else None
    enabled = config.get_bool("wf1_enabled")
    upcoming = [j.next_run_time for j in (_scheduler.get_jobs() if _scheduler else [])
                if j.id.startswith(SOURCE_PREFIX) and j.next_run_time]
    return {
        "next_check": min(upcoming).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if enabled and upcoming else None,
        "enabled": enabled,
        "scheduler_alive": bool(_scheduler and _scheduler.running),
        "interval_minutes": config.get_int("wf1_interval_minutes"),
        "next_run": job.next_run_time.isoformat() if enabled and job and job.next_run_time else None,
        "websites_scheduled": len(_scheduled),
    }
