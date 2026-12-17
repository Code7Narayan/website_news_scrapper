"""
API routes for the independent WhatsApp Channel Automation page.
All endpoints require admin/editor authentication via `require_auth`.
"""

import threading
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.routes import require_auth
from app.whatsapp_automation import client, config, formatter, selector, store, worker

router = APIRouter(
    prefix="/api/v1/whatsapp-automation",
    tags=["whatsapp-automation"],
    dependencies=[Depends(require_auth)],
)


class DisconnectBody(BaseModel):
    clear_session: bool = False


class ChannelSelectBody(BaseModel):
    channel_id: str
    channel_name: str = ""


class ConfigBody(BaseModel):
    updates: dict = Field(default_factory=dict)


class TestPublishBody(BaseModel):
    mode: str = "custom"  # "custom" | "article"
    news_id: Optional[int] = None
    rating: Optional[str] = None
    include_image: bool = True
    custom_text: str = ""


@router.get("/overview")
def overview():
    cfg = config.snapshot()
    channel_id = cfg.get("wa_channel_id", "")
    rating = cfg.get("wa_rating", "B")
    return {
        "whatsapp": client.get_status(),
        "worker": worker.worker_status(),
        "channel": {
            "id": channel_id,
            "name": cfg.get("wa_channel_name", ""),
        },
        "stats": store.stats(channel_id, rating=rating),
        "config": cfg,
    }


@router.post("/connect")
def connect_whatsapp():
    try:
        return client.connect()
    except client.WhatsAppServiceError as exc:
        raise HTTPException(502, detail=str(exc))


@router.post("/disconnect")
def disconnect_whatsapp(body: DisconnectBody):
    try:
        return client.disconnect(clear_session=body.clear_session)
    except client.WhatsAppServiceError as exc:
        raise HTTPException(502, detail=str(exc))


@router.post("/reconnect")
def reconnect_whatsapp():
    try:
        return client.reconnect()
    except client.WhatsAppServiceError as exc:
        raise HTTPException(502, detail=str(exc))


@router.get("/channels")
def list_channels():
    try:
        channels = client.get_channels()
        return {"channels": channels}
    except client.WhatsAppServiceError as exc:
        raise HTTPException(502, detail=str(exc))


@router.post("/channel")
def select_channel(body: ChannelSelectBody, user: dict = Depends(require_auth)):
    cid = (body.channel_id or "").strip()
    if not cid.endswith("@newsletter"):
        raise HTTPException(400, detail="Only WhatsApp Channels (@newsletter) can be selected, not personal chats or groups.")
    try:
        channels = client.get_channels()
    except client.WhatsAppServiceError as exc:
        raise HTTPException(502, detail=str(exc))

    match = next((c for c in channels if c.get("id") == cid), None)
    if not match:
        raise HTTPException(404, detail="Selected Channel was not found on the connected WhatsApp account.")
    if not match.get("can_post", True) or match.get("is_readonly"):
        raise HTTPException(403, detail="You do not have admin/posting permission on this Channel.")

    name = (body.channel_name or match.get("name") or cid).strip()
    config.save({"wa_channel_id": cid, "wa_channel_name": name}, user.get("user_id"))
    return {"message": f"Selected Channel: {name}", "channel_id": cid, "channel_name": name}


@router.put("/config")
def update_config(body: ConfigBody, user: dict = Depends(require_auth)):
    try:
        applied = config.save(body.updates, user.get("user_id"))
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    if "wa_interval_minutes" in applied:
        worker.reschedule()
    return {"message": "WhatsApp automation settings saved", "applied": list(applied.keys())}


@router.post("/run")
def run_now():
    if worker.worker_status()["busy"]:
        raise HTTPException(409, detail="A WhatsApp publishing run is already in progress.")
    threading.Thread(
        target=worker.run_once,
        kwargs={"trigger": "manual", "manual": True},
        name="wa-manual-run",
        daemon=True,
    ).start()
    return {"message": "WhatsApp publishing run started."}


@router.post("/test-publish")
def test_publish(body: TestPublishBody):
    channel_id = config.get_str("wa_channel_id")
    channel_name = config.get_str("wa_channel_name")
    if not channel_id or not channel_id.endswith("@newsletter"):
        raise HTTPException(400, detail="Select a WhatsApp Channel first.")

    wa_status = client.get_status()
    if not wa_status.get("connected"):
        raise HTTPException(503, detail="WhatsApp is not connected. Scan the QR code first.")

    if body.mode == "article":
        article = selector.fetch_one_eligible(body.news_id, rating=body.rating)
        if not article:
            raise HTTPException(404, detail="No eligible published article found for the selected rating.")
        try:
            res = worker.publish_article(article, channel_id, channel_name)
        except store.DuplicateOrInProgressError as exc:
            raise HTTPException(409, detail=str(exc))
        if not res.get("ok"):
            raise HTTPException(502, detail=res.get("error") or "Test article publish failed")
        return {"message": "Test article published to WhatsApp Channel.", **res}

    text = (body.custom_text or "").strip() or (
        "*WhatsApp Channel Test*\n\n"
        "This is a test message from NewsFlow WhatsApp Automation.\n\n"
        f"*Website:*\n{config.get_str('wa_site_url')}"
    )
    try:
        res = client.publish(channel_id=channel_id, text=text, image_url="", fallback_to_text=True)
        return {"message": "Test message sent to WhatsApp Channel.", **res}
    except client.WhatsAppServiceError as exc:
        raise HTTPException(502, detail=str(exc))


@router.get("/eligible")
def list_eligible(
    rating: Optional[str] = Query(None),
    limit: int = Query(25, ge=1, le=100),
):
    channel_id = config.get_str("wa_channel_id")
    articles = selector.fetch_due_articles(
        channel_id=channel_id or "",
        limit=limit,
        since_hours=0,
        rating=rating,
        newest_first=True,
    )
    return {"items": articles}


@router.get("/logs")
def get_logs(
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    channel_id = config.get_str("wa_channel_id")
    return {"items": store.list_logs(status=status, channel_id=channel_id, limit=limit, offset=offset)}


@router.post("/retry/{news_id}")
def retry_one(news_id: int):
    channel_id = config.get_str("wa_channel_id")
    channel_name = config.get_str("wa_channel_name")
    if not channel_id:
        raise HTTPException(400, detail="Select a WhatsApp Channel first.")
    article = selector.fetch_one_eligible(news_id)
    if not article:
        raise HTTPException(404, detail="Article is no longer an eligible published Category B item.")
    store.reset_failed_for_retry(news_id, channel_id)
    try:
        res = worker.publish_article(article, channel_id, channel_name)
    except store.DuplicateOrInProgressError as exc:
        raise HTTPException(409, detail=str(exc))
    if not res.get("ok"):
        raise HTTPException(502, detail=res.get("error") or "Retry failed")
    return {"message": f"Article #{news_id} published on retry.", **res}


@router.post("/retry-all")
def retry_all():
    channel_id = config.get_str("wa_channel_id")
    if not channel_id:
        raise HTTPException(400, detail="Select a WhatsApp Channel first.")
    failed_logs = store.list_logs(status="failed", channel_id=channel_id, limit=50, offset=0)
    for item in failed_logs:
        store.reset_failed_for_retry(item["news_id"], channel_id)
    if failed_logs and not worker.worker_status()["busy"]:
        threading.Thread(
            target=worker.run_once,
            kwargs={"trigger": "retry_all", "manual": True},
            name="wa-retry-all",
            daemon=True,
        ).start()
    return {"message": f"Queued {len(failed_logs)} failed article(s) for retry.", "count": len(failed_logs)}


@router.get("/fallback")
def manual_fallback(limit: int = Query(5, ge=1, le=20)):
    """Manual fallback: returns formatted posts for eligible unpublished articles."""
    channel_id = config.get_str("wa_channel_id")
    articles = selector.fetch_due_articles(channel_id=channel_id or "", limit=limit, since_hours=0, newest_first=True)
    items = []
    for a in articles:
        msg = formatter.format_news_post(a)
        items.append({
            "news_id": a["id"],
            "title": a["title"],
            "image_url": a["image_url"],
            "text": msg,
            "share_link": f"https://wa.me/?text={quote(msg)}",
        })
    return {"items": items}
