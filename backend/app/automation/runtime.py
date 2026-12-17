"""
Single-runner guarantee and run history.

A thread lock covers this process; an atomic update of a `worker_state` row
(id "wf1_news") covers a second process, with takeover if its heartbeat is
older than STALE_MINUTES.
"""

import json
import threading
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError

from app.automation import store
from app.database import ScraperLog, WorkerState, get_db_session
from app.utils.logger import get_logger

logger = get_logger(__name__)

WORKER_ID = "wf1_news"
RUN_STAGE = "wf1_run"
STALE_MINUTES = 15

_local_lock = threading.Lock()
cancel_requested = threading.Event()
_progress: dict = {}
_collecting = True
_busy_sources: set = set()
_busy_guard = threading.Lock()


def try_source(source_id: str) -> bool:
    """One check of a website at a time, whatever started it (its schedule, 'Check now', 'Run now')."""
    with _busy_guard:
        if source_id in _busy_sources:
            return False
        _busy_sources.add(source_id)
        return True


def release_source(source_id: str) -> None:
    with _busy_guard:
        _busy_sources.discard(source_id)


def busy_sources() -> list:
    with _busy_guard:
        return sorted(_busy_sources)


def begin(collect: bool) -> None:
    global _collecting
    _collecting = collect
    _progress.clear()
    _progress.update(percent=2, phase="Starting", detail="")


def progress(phase: str, done: float, total: int, detail: str = "") -> None:
    """Overall percentage of the run: reading websites is the first half, writing the second."""
    share = done / total if total else 1.0
    if not _collecting:
        low, high = 5, 99
    elif phase.startswith("Reading"):
        low, high = 5, 60
    else:
        low, high = 60, 99
    _progress.update(percent=int(low + (high - low) * min(1.0, share)), phase=phase, detail=detail[:120])


def current_progress() -> dict:
    return dict(_progress)


def _ensure_row() -> None:
    try:
        with get_db_session() as session:
            if not session.query(WorkerState.id).filter_by(worker_id=WORKER_ID).first():
                session.add(WorkerState(worker_id=WORKER_ID, status="idle", pipeline_run_count=0,
                                        updated_at=datetime.utcnow()))
    except IntegrityError:
        pass


def acquire() -> bool:
    if not _local_lock.acquire(blocking=False):
        return False
    try:
        _ensure_row()
        now = datetime.utcnow()
        with get_db_session() as session:
            result = session.execute(
                update(WorkerState)
                .where(
                    WorkerState.worker_id == WORKER_ID,
                    or_(WorkerState.status != "running", WorkerState.last_heartbeat.is_(None),
                        WorkerState.last_heartbeat < now - timedelta(minutes=STALE_MINUTES)),
                )
                .values(status="running", current_stage="starting", last_heartbeat=now,
                        started_at=now, updated_at=now)
            )
            claimed = result.rowcount == 1
        if not claimed:
            _local_lock.release()
        else:
            cancel_requested.clear()
        return claimed
    except Exception:
        _local_lock.release()
        raise


def heartbeat(stage: str, item_id: Optional[int] = None, label: str = "") -> None:
    try:
        with get_db_session() as session:
            session.execute(
                update(WorkerState).where(WorkerState.worker_id == WORKER_ID).values(
                    current_stage=stage[:50], current_pdf_id=item_id, current_pdf_symbol=label[:50] or None,
                    last_heartbeat=datetime.utcnow(), updated_at=datetime.utcnow())
            )
    except Exception as exc:
        logger.warning(f"Heartbeat failed: {exc}")


def release(summary: dict) -> None:
    level = "ERROR" if summary.get("error") else "INFO"
    try:
        store.log(level, _describe(summary), stage=RUN_STAGE, extra=summary)
        now = datetime.utcnow()
        with get_db_session() as session:
            row = session.query(WorkerState).filter_by(worker_id=WORKER_ID).first()
            if row:
                row.status = "idle"
                row.current_stage = None
                row.current_pdf_id = None
                row.current_pdf_symbol = None
                row.last_heartbeat = now
                row.updated_at = now
                row.pipeline_run_count = (row.pipeline_run_count or 0) + 1
                row.last_run_summary = json.dumps(summary, default=str)[:60000]
    except Exception as exc:
        logger.error(f"Failed to release automation lock: {exc}")
    finally:
        _progress.clear()
        _local_lock.release()


def _describe(summary: dict) -> str:
    keys = ("found", "new", "pending", "approved", "published", "duplicates", "already_uploaded",
            "restricted", "invalid", "filtered", "low_score", "needs_review", "retrying", "failed", "source_errors")
    parts = [f"{k}={summary[k]}" for k in keys if summary.get(k)]
    text = f"Run ({summary.get('trigger', '?')}) {summary.get('duration_sec', 0)}s: " + (", ".join(parts) or "nothing new")
    if summary.get("error"):
        text += f" | error: {summary['error']}"
    if summary.get("ai_blocked"):
        text += f" | stopped: {summary['ai_blocked']}"
    return text


def state() -> dict:
    with get_db_session() as session:
        row = session.query(WorkerState).filter_by(worker_id=WORKER_ID).first()
        if not row:
            return {"status": "idle", "run_count": 0}
        running = row.status == "running"
        stale = running and row.last_heartbeat and row.last_heartbeat < datetime.utcnow() - timedelta(minutes=STALE_MINUTES)
        try:
            summary = json.loads(row.last_run_summary or "null")
        except ValueError:
            summary = None
        return {
            "status": "stale" if stale else row.status,
            "stage": row.current_stage,
            "item_id": row.current_pdf_id,
            "label": row.current_pdf_symbol,
            "heartbeat": row.last_heartbeat.isoformat() + "Z" if row.last_heartbeat else None,
            "run_count": row.pipeline_run_count or 0,
            "last_run": summary,
        }


def history(limit: int = 50) -> list[dict]:
    with get_db_session() as session:
        rows = (session.query(ScraperLog).filter(ScraperLog.stage == RUN_STAGE)
                .order_by(ScraperLog.id.desc()).limit(limit).all())
        result = []
        for row in rows:
            try:
                summary = json.loads(row.extra_data or "{}")
            except ValueError:
                summary = {}
            result.append({"at": row.created_at.isoformat() + "Z" if row.created_at else None,
                           "level": row.level, "message": row.message, "summary": summary})
        return result
