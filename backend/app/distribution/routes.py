"""API of the News Distribution Bot page. Every route needs the dashboard login, like the rest of the application."""

import threading
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.routes import require_auth
from app.distribution import config, engine, selector, store, telegram, whatsapp

router = APIRouter(prefix="/api/v1/distribution", tags=["news-distribution-bot"], dependencies=[Depends(require_auth)])

_BOT_SWITCHES = ("dist_running", "dist_paused", "dist_auto_publish")      # changed only by the bot controls


def _who(user: dict) -> str:
    return str(user.get("email") or user.get("user_id") or "operator")


def _refuse(exc: Exception, code: int = 409):
    raise HTTPException(code, detail=str(exc))


# ── overview ──────────────────────────────────────────────────────────

def _stats(views: list[dict], records: list[dict], total: int) -> dict:
    count = lambda status: sum(1 for v in views if v["overall"] == status)
    sub = lambda platform, status: sum(1 for r in records if (r.get(platform) or {}).get("status") == status)
    return {
        "total_eligible": total, "pending": count("pending"), "published": count("published"), "failed": count("failed"),
        "telegram_published": sub("telegram", "published"), "telegram_failed": sub("telegram", "failed"),
        "whatsapp_queued": sub("whatsapp", "queued"), "whatsapp_posted": sub("whatsapp", "posted"),
    }


def _views(limit: int = 1000) -> tuple[list[dict], list[dict]]:
    records = store.all_records()
    by_id = {r["news_id"]: r for r in records}
    return [engine.view(n, by_id.get(n["id"])) for n in selector.eligible(limit=limit)], records


@router.get("/overview")
def overview():
    views, records = _views()
    problem = engine.telegram_ready()
    return {
        "bot": engine.status(),
        "stats": _stats(views, records, selector.count_eligible()),
        "telegram": {"enabled": config.get_bool("dist_telegram_enabled"), "ready": problem is None, "problem": problem,
                     "chat_id": config.get_str("dist_telegram_chat_id")},
        "whatsapp": {"enabled": config.get_bool("dist_whatsapp_enabled"), **whatsapp.check()},
        "rating": ", ".join(config.get_ratings("dist_rating")),
        "max_age_hours": config.get_int("dist_max_age_hours"),
    }


# ── settings ──────────────────────────────────────────────────────────

class ConfigUpdate(BaseModel):
    updates: dict = Field(default_factory=dict)


@router.get("/config")
def get_config():
    return {"values": config.snapshot(), "schema": config.schema()}


@router.put("/config")
def put_config(body: ConfigUpdate, user: dict = Depends(require_auth)):
    if any(k in _BOT_SWITCHES for k in body.updates):
        raise HTTPException(400, detail="Use the Start, Pause and Automatic publishing controls for those")
    try:
        applied = config.save(body.updates, user.get("user_id"))
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    if "dist_interval_minutes" in applied:
        engine.reschedule()
    store.log("INFO", "Settings saved: " + ", ".join(k.replace("dist_", "") for k in applied if k != "dist_telegram_bot_token")
              + (", Telegram token" if "dist_telegram_bot_token" in applied else ""))
    return {"message": "Settings saved", "applied": [k for k in applied if k != "dist_telegram_bot_token"]}


# ── bot controls ──────────────────────────────────────────────────────

@router.post("/bot/start")
def bot_start(user: dict = Depends(require_auth)):
    engine.start(user.get("user_id"))
    return {"message": "Bot started", "bot": engine.status()}


@router.post("/bot/stop")
def bot_stop(user: dict = Depends(require_auth)):
    engine.stop(user.get("user_id"))
    return {"message": "Bot stopped", "bot": engine.status()}


@router.post("/bot/pause")
def bot_pause(user: dict = Depends(require_auth)):
    engine.set_paused(True, user.get("user_id"))
    return {"message": "Bot paused", "bot": engine.status()}


@router.post("/bot/resume")
def bot_resume(user: dict = Depends(require_auth)):
    engine.set_paused(False, user.get("user_id"))
    return {"message": "Bot resumed", "bot": engine.status()}


class AutoBody(BaseModel):
    enabled: bool


@router.post("/bot/auto")
def bot_auto(body: AutoBody, user: dict = Depends(require_auth)):
    engine.set_auto(body.enabled, user.get("user_id"))
    return {"message": "Automatic publishing " + ("enabled" if body.enabled else "disabled"), "bot": engine.status()}


@router.post("/bot/run")
def bot_run():
    if engine.status()["busy"]:
        raise HTTPException(409, detail="A run is already in progress")
    threading.Thread(target=engine.run_once, args=("manual", True), name="dist-run", daemon=True).start()
    return {"message": "Run started"}


# ── connection tests ──────────────────────────────────────────────────

class TelegramTest(BaseModel):
    send_message: bool = False


@router.post("/test/telegram")
def test_telegram(body: TelegramTest):
    problem = engine.telegram_ready()
    if problem:
        return {"success": False, "error": f"Telegram is not ready: {problem}"}
    try:
        client = telegram.Client(config.telegram_token(), config.get_str("dist_telegram_chat_id"))
        found = client.check()
        if not found["can_post"]:
            return {"success": False, **found, "error": f"The bot is '{found['status'] or 'not a member'}' in {found['channel']} and cannot post. "
                                                        "Add it as an administrator with permission to post messages."}
        result = {"success": True, **found}
        if body.send_message:
            result["message_id"] = client.send_test()
        store.log("INFO", f"Telegram connection OK: @{found['bot']} can post to {found['channel']}")
        return result
    except telegram.TelegramError as exc:
        store.log("WARNING", f"Telegram connection test failed: {exc}")
        return {"success": False, "error": str(exc)}


@router.post("/test/whatsapp")
def test_whatsapp():
    return {"success": True, **whatsapp.check()}


# ── news ──────────────────────────────────────────────────────────────

@router.get("/news")
def list_news(filter: str = "all", search: str = "", limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)):
    views, _ = _views()
    if filter in ("pending", "published", "failed"):
        views = [v for v in views if v["overall"] == filter]
    elif filter == "queued":
        views = [v for v in views if v["whatsapp"]["status"] == "queued"]
    elif filter != "all":
        raise HTTPException(400, detail="Unknown filter")
    needle = search.strip().lower()
    if needle:
        views = [v for v in views if needle in v["title"].lower() or needle in (v["symbol"] or "").lower()]
    return {"total": len(views), "items": views[offset:offset + limit]}


def _news_or_404(news_id: int) -> dict:
    news = selector.get(news_id)
    if news is None:
        raise HTTPException(404, detail="That news is not eligible (it must be published with the configured rating)")
    return news


@router.get("/news/{news_id}/preview")
def preview(news_id: int):
    from app.distribution import formatter
    news = _news_or_404(news_id)
    with_image = bool(news["image_url"]) and config.get_bool("dist_telegram_send_image")
    return {"news": engine.view(news, store.get(news_id)), "content": news["content"][:3000],
            "telegram": {"html": formatter.telegram(news, with_image), "image_url": news["image_url"] if with_image else "",
                         "limit": formatter.TELEGRAM_CAPTION_LIMIT if with_image else formatter.TELEGRAM_TEXT_LIMIT},
            "whatsapp": whatsapp.pack(news)}


class PublishBody(BaseModel):
    platforms: list[str] = Field(default_factory=lambda: ["telegram", "whatsapp"])


@router.post("/news/{news_id}/publish")
def publish(news_id: int, body: PublishBody, user: dict = Depends(require_auth)):
    try:
        record = engine.publish_now(news_id, body.platforms, _who(user))
    except engine.DistributionError as exc:
        _refuse(exc)
    news = selector.get(news_id)
    return {"message": "Done", "item": engine.view(news, record) if news else None}


class RetryBody(BaseModel):
    platform: str


@router.post("/news/{news_id}/retry")
def retry(news_id: int, body: RetryBody, user: dict = Depends(require_auth)):
    try:
        record = engine.retry(news_id, body.platform, _who(user))
    except engine.DistributionError as exc:
        _refuse(exc)
    news = selector.get(news_id)
    return {"message": "Done", "item": engine.view(news, record) if news else None}


class WhatsAppMark(BaseModel):
    status: str


@router.post("/news/{news_id}/whatsapp")
def whatsapp_mark(news_id: int, body: WhatsAppMark, user: dict = Depends(require_auth)):
    try:
        record = engine.mark_whatsapp(news_id, body.status, _who(user))
    except engine.DistributionError as exc:
        _refuse(exc)
    news = selector.get(news_id, require_eligible=False)
    return {"message": f"Marked {body.status}", "item": engine.view(news, record) if news else None}


@router.get("/whatsapp/queue")
def whatsapp_queue():
    """Prepared WhatsApp posts waiting for a person."""
    views, _ = _views()
    items = []
    for v in views:
        if v["whatsapp"]["status"] == "queued":
            news = selector.get(v["id"])
            items.append({**v, "pack": whatsapp.pack(news)})
    return {"items": items, "note": whatsapp.NOTE, "channel_link": config.get_str("dist_whatsapp_channel_link")}


# ── history and activity ──────────────────────────────────────────────

@router.get("/history")
def history(platform: str = "", limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    rows = []
    for record in store.all_records():
        for name in config.PLATFORMS:
            if platform and platform != name:
                continue
            for entry in (record.get(name) or {}).get("log", []):
                rows.append({**entry, "news_id": record["news_id"], "title": record.get("title", ""), "platform": name})
    rows.sort(key=lambda r: r["at"], reverse=True)
    return {"total": len(rows), "items": rows[offset:offset + limit]}


@router.get("/logs")
def logs(limit: int = Query(100, ge=1, le=250), level: str = ""):
    return {"items": store.recent_logs(limit, level)}
