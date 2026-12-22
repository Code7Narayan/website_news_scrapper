"""News automation API. Every route requires the existing admin/editor session."""

import base64
import binascii
import shutil
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.ai.errors import explain
from app.ai.provider import get_active_provider, get_provider_api_key
from app.api.routes import require_auth
from app.automation import (actions, categories, compare, config, entities, images, onboard, publisher, runtime, scheduler,
                            sources, store, workflow)
from app.automation.net import Fetcher
from app.automation.store import S
from app.config import get_settings
from app.database import ScraperLog, check_db_connection, get_db_session
from app.services.settings_service import settings_service

router = APIRouter(prefix="/api/v1/automation", tags=["news-automation"], dependencies=[Depends(require_auth)])
media_router = APIRouter()


def _who(user: dict) -> str:
    return str(user.get("email") or user.get("user_id") or "operator")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat(timespec="seconds") + "Z" if value else None


def _item_dict(item: store.Item, full: bool = False) -> dict:
    record = item.record
    mapping = record.get("mapping") or {}
    draft = record.get("draft") or {}
    cats = (record.get("upload") or {}).get("categories") or record.get("categories") or []
    primary_label = (record.get("upload") or {}).get("category") or (cats[0].get("label") if cats else "") or record.get("category_hint", "")
    data = {
        "id": item.id, "status": item.status, "url": item.url, "title": item.title,
        "source_id": item.source_id, "source_name": record.get("source_name", item.source_id),
        "category": primary_label,
        "categories": cats,
        "classification_status": record.get("classification_status") or (record.get("upload") or {}).get("classification_status") or "",
        "classification_error": record.get("classification_error") or (record.get("upload") or {}).get("classification_error") or "",
        "category_method": (record.get("upload") or {}).get("category_method") or record.get("classification_method", ""),
        "category_detail": (record.get("upload") or {}).get("category_detail", ""),
        "website_status": (record.get("upload") or {}).get("website_status", ""),
        "access": (record.get("access") or {}).get("status", ""),
        "access_reason": (record.get("access") or {}).get("reason", ""),
        "rewritten_title": draft.get("title", ""), "score": item.score, "grade": item.grade,
        "analysis": record.get("analysis") or {},
        "symbol": item.symbol,
        "stocks": [s["symbol"] for s in ([mapping["primary"]] if mapping.get("primary") else []) + mapping.get("related", [])],
        "sector": mapping.get("sector", ""),
        "steps": record.get("steps", {}),
        "duplicate": record.get("duplicate"),
        "error": item.error,
        "attempts": {"extract": item.extract_attempts, "process": item.ai_attempts},
        "next_retry_at": _iso(item.next_retry_at),
        "published": _iso(item.published), "created_at": _iso(item.created_at), "updated_at": _iso(item.updated_at),
        "upload": record.get("upload"),
        "has_image": bool(item.local_path),
        "image_file": (record.get("image") or {}).get("filename", "") if item.local_path else "",
        "summary": draft.get("summary", ""),
        "ai_category": (record.get("analysis") or {}).get("category", ""),
        "article_type": (record.get("analysis") or {}).get("article_type", ""),
        "image_pending": bool((record.get("upload") or {}).get("image_pending")),
    }
    if full:
        image = record.get("image") or {}
        data.update({
            "summary": record.get("summary", ""), "text": record.get("text", ""),
            "source_image_url": record.get("image_url", ""), "extracted_via": record.get("via", ""),
            "draft": draft, "mapping": mapping, "history": record.get("history", []),
            "image": {
                "filename": image.get("filename", ""),
                "provider": image.get("provider", ""),
                "note": image.get("note", ""),
                "prompt": image.get("prompt", ""),
                "mode": image.get("mode", ""),
                "source_url": image.get("source_url", ""),
                "width": images.WIDTH,
                "height": images.HEIGHT,
            },
        })
    return data


# ── Overview & scheduler ─────────────────────────────────────────────

def _ai_error() -> Optional[dict]:
    message = settings_service.get("ai_alert_message") or ""
    problem = explain(message, get_active_provider())
    return {**problem, "at": settings_service.get("ai_alert_at") or ""} if problem else None

@router.get("/overview")
def overview():
    health = sources.health()
    configured = sources.load()
    disk = shutil.disk_usage(Path(__file__).anchor or "/")
    return {
        "scheduler": scheduler.status(),
        "worker": runtime.state(),
        "progress": runtime.current_progress(),
        "counts": store.counts(),
        "counts_24h": store.counts(24),
        "collected_24h": store.created_since(24),
        "sources": {"total": len(configured), "enabled": sum(s.enabled for s in configured),
                    "failing": sum(1 for s in configured if s.enabled and health.get(s.id, {}).get("ok") is False)},
        "sitemap": compare.sitemap_state(),
        "system": {
            "database": check_db_connection(),
            "disk_free_gb": round(disk.free / 2**30, 1),
            "ai_generation_enabled": settings_service.get_bool("ai_generation_enabled", True),
            "ai_error": _ai_error(),
            "ai_provider": get_active_provider(),
            "ai_key_configured": bool(get_provider_api_key(get_active_provider())),
            "sitemap_configured": bool(config.get_str("target_sitemap_url")),
            "image_path_configured": bool(config.get_str("wf1_image_public_prefix")),
            "approval_mode": config.get_str("wf1_approval_mode"),
            "publish_status": config.get_str("wf1_publish_status"),
        },
    }


@router.post("/scheduler/start")
def start(user: dict = Depends(require_auth)):
    scheduler.start(user.get("user_id"))
    return {"message": "News scheduler started"}


@router.post("/scheduler/stop")
def stop(user: dict = Depends(require_auth)):
    scheduler.stop(user.get("user_id"))
    return {"message": "News scheduler stopped. A run in progress stops after the current article."}


@router.post("/run")
def run_now(process_only: bool = Query(False)):
    if runtime.state()["status"] == "running":
        return {"message": "A run is already in progress", "queued": False}
    workflow.run_in_background("manual", collect=not process_only)
    return {"message": "Run started", "queued": True}


@router.post("/run/cancel")
def cancel_run():
    runtime.cancel_requested.set()
    return {"message": "The current run will stop after the article in progress"}


# ── Settings ─────────────────────────────────────────────────────────

class ConfigUpdate(BaseModel):
    updates: dict[str, str]


@router.get("/config")
def get_config():
    return {"values": config.snapshot(), "schema": config.schema()}


@router.put("/config")
def put_config(body: ConfigUpdate, user: dict = Depends(require_auth)):
    try:
        applied = config.save(body.updates, user.get("user_id"))
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    scheduler.refresh()
    return {"message": "Settings saved", "applied": applied}


@router.post("/images/test")
def test_image_service():
    """Make one sample picture with the saved image service. Nothing is stored or uploaded."""
    import base64
    import io
    import time
    provider = config.get_str("wf1_image_provider")
    topic = images.Topic(
        company="",
        sector="Banking",
        category="Indian Market",
        headline="Banks report steady credit growth in the quarter",
        summary="Indian banks reported steady quarterly credit growth led by retail and corporate lending across major branches.",
    )
    prompt_used = f"Pexels search: {images.photo_query(topic)}" if provider == "pexels" else (
        images._prompt(topic) if provider in ("openai", "gemini", *images.FREE_PROVIDERS) else "Local abstract market card"
    )
    if provider == "card":
        card = images.render_card(topic, "settings-test")
        buf = io.BytesIO()
        card.save(buf, "JPEG", quality=86)
        preview = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "success": True, "provider": "card",
            "message": "The local card needs no service or key.",
            "size": [images.WIDTH, images.HEIGHT], "prompt": prompt_used, "preview": preview,
        }
    started = time.time()
    try:
        picture, note = images.try_provider(provider, topic, "settings-test", prompt=prompt_used)
    except Exception as exc:
        return {"success": False, "provider": provider, "error": images.sanitize_error(exc)[:300], "prompt": prompt_used}
    buf = io.BytesIO()
    picture.save(buf, "JPEG", quality=86)
    preview = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    return {
        "success": True, "provider": provider, "size": list(picture.size),
        "ms": int((time.time() - started) * 1000), "note": note, "prompt": prompt_used, "preview": preview,
    }


@router.post("/sitemap/test")
def test_sitemap():
    url = config.get_str("target_sitemap_url")
    if not url:
        raise HTTPException(400, detail="Save a website sitemap URL first")
    try:
        with Fetcher(0) as fetcher:
            entries = compare.fetch_sitemap(fetcher, url)
    except Exception as exc:
        return {"success": False, "error": str(exc)[:300]}
    return {"success": True, "entries": len(entries), "sample": [e.title for e in entries[:5]]}


# ── Sources ──────────────────────────────────────────────────────────

class SourceBody(BaseModel):
    url: str
    name: str = ""
    id: str = ""
    kind: str = "html"
    enabled: bool = True
    link_pattern: str = ""
    render: str = "auto"
    category: str = ""
    categories: list[dict] = Field(default_factory=list)
    note: str = ""
    interval_minutes: int = 0
    image_reference: bool = False


class CheckBody(BaseModel):
    url: str
    kind: str = "html"
    link_pattern: str = ""
    render: str = "auto"


class DocumentBody(BaseModel):
    text: str = Field("", max_length=100_000)
    file_base64: str = Field("", max_length=onboard.MAX_DOCUMENT_BYTES * 4 // 3 + 8)


class ImportRow(BaseModel):
    url: str
    category: str = ""
    name: str = ""


class ImportBody(BaseModel):
    items: list[ImportRow] = Field(..., min_length=1, max_length=sources.MAX_SOURCES)


def _source_rows(items: list) -> list[dict]:
    health = sources.health()
    return [{**s.to_dict(), "health": health.get(s.id),
             "schedule": {"interval_minutes": sources.interval_of(s), "custom": bool(s.interval_minutes),
                          **scheduler.schedule_info(s.id)}} for s in items]


def _parse(raw: dict) -> sources.Source:
    try:
        return sources.parse_source(raw)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))


def _save_sources(items: list, user: dict):
    try:
        sources.save(sources.parse_list([s.to_dict() for s in items]), user.get("user_id"))
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    scheduler.sync_jobs()         # only websites whose interval or on/off state changed are touched


@router.get("/sources")
def list_sources():
    return {"sources": _source_rows(sources.load())}


@router.post("/sources")
def upsert_source(body: SourceBody, user: dict = Depends(require_auth)):
    """Add a website (no id) or change one (with its id)."""
    items = sources.load()
    raw = body.model_dump()
    if not body.id:
        raw["name"] = body.name.strip() or onboard.name_for(body.url.strip())
        raw["id"] = onboard.unique_id(raw["name"], {s.id for s in items})
        if any(s.url.rstrip("/") == body.url.strip().rstrip("/") for s in items):
            raise HTTPException(400, detail="That website is already in the list")
    new = _parse(raw)
    if any(s.id == new.id for s in items):
        items = [new if s.id == new.id else s for s in items]
    else:
        items.append(new)
    _save_sources(items, user)
    return {"message": "Website saved", "source": new.to_dict()}


@router.delete("/sources/{source_id}")
def delete_source(source_id: str, user: dict = Depends(require_auth)):
    items = sources.load()
    remaining = [s for s in items if s.id != source_id]
    if len(remaining) == len(items):
        raise HTTPException(404, detail="Website not found")
    _save_sources(remaining, user)
    return {"message": "Website removed"}


@router.post("/sources/reset")
def reset_sources(user: dict = Depends(require_auth)):
    items = sources.reset(user.get("user_id"))
    return {"message": f"Restored the {len(items)} default websites"}


@router.post("/sources/{source_id}/run")
def check_now(source_id: str):
    """Check one website now, outside its schedule. A website that is being checked is not started twice."""
    source = sources.get(source_id)
    if source is None:
        raise HTTPException(404, detail="Website not found")
    if not source.enabled:
        raise HTTPException(409, detail="Switch the website on first")
    if source_id in runtime.busy_sources():
        return {"message": f"{source.name} is already being checked", "queued": False}
    threading.Thread(target=workflow.collect_source, args=(source_id, "manual"), name=f"wf1-check-{source_id}", daemon=True).start()
    return {"message": f"Checking {source.name}", "queued": True}


@router.post("/sources/check")
def check_url(body: CheckBody):
    """Can this address be collected? Fetches it and its newest articles; nothing is stored."""
    source = _parse({**body.model_dump(), "id": "check", "name": onboard.name_for(body.url.strip())})
    return {**onboard.check(source), "name": source.name}


@router.post("/sources/{source_id}/test")
def test_source(source_id: str):
    source = sources.get(source_id)
    if not source:
        raise HTTPException(404, detail="Website not found")
    return {**onboard.check(source), "name": source.name}


@router.post("/sources/import/preview")
def preview_import(body: DocumentBody):
    try:
        if body.file_base64:
            data = base64.b64decode(body.file_base64, validate=True)
            if len(data) > onboard.MAX_DOCUMENT_BYTES:
                raise ValueError("The document is larger than 2 MB")
            lines = onboard.docx_lines(data)
        else:
            lines = body.text.splitlines()
        rows = onboard.parse_document(lines, sources.load())
    except binascii.Error:
        raise HTTPException(400, detail="The uploaded file could not be read")
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    if not rows:
        raise HTTPException(400, detail="No website addresses were found")
    return {"items": rows}


@router.post("/sources/import")
def import_sources(body: ImportBody, user: dict = Depends(require_auth)):
    """New addresses are added switched off; the dashboard checks each and switches on the usable ones."""
    items = sources.load()
    present = {s.url.rstrip("/"): s for s in items}
    added, updated = [], 0
    for row in body.items:
        url = row.url.strip()
        existing = present.get(url.rstrip("/"))
        if existing:
            if row.category and existing.category != row.category.strip():
                existing.category = row.category.strip()
                updated += 1
            continue
        name = row.name.strip() or onboard.name_for(url)
        new = _parse({"id": onboard.unique_id(name, {s.id for s in items}), "name": name, "url": url,
                      "kind": "html", "category": row.category, "enabled": False})
        items.append(new)
        present[url.rstrip("/")] = new
        added.append(new.id)
    _save_sources(items, user)
    return {"message": f"{len(added)} website(s) added, {updated} category change(s)", "added": added}


# ── Where news is published ──────────────────────────────────────────

class DestinationBody(BaseModel):
    default: str = ""


@router.get("/destinations")
def list_destinations():
    """The places the website files news under (read from how it files its own news)."""
    items = categories.destinations(refresh=True)
    default = categories.default_destination(items)
    return {"destinations": [d.to_dict() for d in items], "default": default.label if default else ""}


@router.put("/destinations")
def save_destinations(body: DestinationBody, user: dict = Depends(require_auth)):
    try:
        categories.save_default(body.default, user.get("user_id"))
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    return {"message": "Default place saved"}


# ── Items ────────────────────────────────────────────────────────────

_GROUPS = {
    "approval": [S.PENDING],
    "queue": [S.APPROVED, S.PROCESSING, S.RETRY, S.EXTRACT_RETRY],
    "published": [S.PUBLISHED],
    "duplicates": [S.DUPLICATE, S.UPLOADED],
    "restricted": [S.RESTRICTED],
    "failed": [S.FAILED, S.EXTRACT_FAILED, S.RETRY, S.EXTRACT_RETRY],
    "drafts": [S.LOW_SCORE, S.LEGAL_REVIEW],
    "skipped": [S.INVALID, S.LOW_SCORE, S.LEGAL_REVIEW, S.REJECTED, S.CANCELLED, S.EXPIRED],
}


@router.get("/items")
def list_items(group: str = "", status: str = "", search: str = "", source: str = "",
               limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)):
    statuses = _GROUPS.get(group) or ([status] if status in store.ALL_STATUSES else None)
    total, items = store.listing(statuses, search.strip()[:80], source, limit, offset)
    return {"total": total, "items": [_item_dict(i) for i in items]}


@router.get("/items/{item_id}")
def get_item(item_id: int):
    item = store.get(item_id)
    if not item:
        raise HTTPException(404, detail="Item not found")
    return _item_dict(item, full=True)


@router.get("/items/{item_id}/image")
def item_image(item_id: int):
    item = store.get(item_id)
    if not item or not item.local_path or not Path(item.local_path).is_file():
        raise HTTPException(404, detail="No image")
    return FileResponse(item.local_path, media_type="image/jpeg")


class BulkAction(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=100)


_ACTIONS = {"approve": actions.approve, "reject": actions.reject, "cancel": actions.cancel,
            "retry": actions.retry, "override": actions.override, "publish": actions.publish_draft}


def _act(name: str, ids: list[int], user: dict) -> dict:
    if name not in _ACTIONS:
        raise HTTPException(404, detail="Unknown action")
    done, errors = [], []
    for item_id in ids:
        try:
            _ACTIONS[name](item_id, _who(user))
            done.append(item_id)
        except actions.ActionError as exc:
            errors.append(str(exc))
    if not done:
        raise HTTPException(409, detail="; ".join(errors[:3]))
    # approved or re-queued work starts immediately rather than at the next tick
    if name in ("approve", "retry") and runtime.state()["status"] != "running":
        workflow.run_in_background(name, collect=False)
    return {"message": f"{len(done)} item(s): {name} done", "done": done, "errors": errors[:10]}


class DeleteBody(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=200)
    remove_from_website: bool = True


@router.post("/items/delete")
def delete_items(body: DeleteBody, user: dict = Depends(require_auth)):
    """Delete one or many generated stories. `remove_from_website` also deletes the website rows this app created."""
    deleted, on_website, errors = 0, 0, []
    for item_id in dict.fromkeys(body.ids):
        try:
            result = actions.delete(item_id, _who(user), body.remove_from_website)
            deleted += 1
            on_website += 1 if result["website_removed"] else 0
        except actions.ActionError as exc:
            errors.append(f"#{item_id}: {exc}")
    message = f"Deleted {deleted} item{'' if deleted == 1 else 's'}" + (f", {on_website} also removed from the website" if on_website else "")
    return {"message": message, "deleted": deleted, "website_removed": on_website, "errors": errors}


@router.post("/items/{item_id}/regenerate-image")
def regenerate_item_image(item_id: int, user: dict = Depends(require_auth)):
    """A new picture on explicit request. A story already on the website gets the new picture on the same row."""
    from dataclasses import asdict
    item = store.get(item_id)
    if not item or item.status == store.S.DELETED:
        raise HTTPException(404, detail="Item not found")
    record = item.record
    if not record.get("draft"):
        raise HTTPException(409, detail="The article has not been written yet")
    if item.status == store.S.PROCESSING:
        raise HTTPException(409, detail="The item is being processed; try again in a moment")
    mapping = entities.Mapping(**(record.get("mapping") or {}))
    variation = int(record.get("image_variation", 0)) + 1
    try:
        generated = images.make_for(item_id, record, mapping, variation=variation)
        record["image"], record["image_variation"] = asdict(generated), variation
        if record.get("upload"):
            publisher.attach_image(item_id, record, record["upload"], mapping)
    except RuntimeError as exc:
        raise HTTPException(409, detail=str(exc))
    record.setdefault("steps", {})["image"] = {"state": "done", "detail": (generated.note or generated.provider)[:300]}
    store.note(record, f"image regenerated ({generated.provider}, {generated.mode}) by {_who(user)}")
    store.save(item_id, record, local_path=generated.path)
    return {"message": f"Image regenerated ({generated.provider}, {generated.mode})", "image": record["image"]}


@router.post("/items/{item_id}/{name}")
def item_action(item_id: int, name: str, user: dict = Depends(require_auth)):
    return _act(name, [item_id], user)


@router.post("/bulk/{name}")
def bulk_action(name: str, body: BulkAction, user: dict = Depends(require_auth)):
    return _act(name, body.ids, user)


class MappingBody(BaseModel):
    primary: str = ""
    related: list[str] = []
    sector: str = ""


@router.put("/items/{item_id}/mapping")
def put_mapping(item_id: int, body: MappingBody, user: dict = Depends(require_auth)):
    try:
        return actions.set_mapping(item_id, body.primary, body.related, body.sector, _who(user))
    except actions.ActionError as exc:
        raise HTTPException(400, detail=str(exc))


class CategorySelection(BaseModel):
    category_id: Optional[int] = None
    category: str = ""
    subcategory: str = ""
    sub_category_id: Optional[int] = None
    is_primary: bool = False


class CategoriesBody(BaseModel):
    assignments: list[CategorySelection] = Field(default_factory=list)
    # Backward-compatible single-category fields
    category_id: Optional[int] = None
    subcategory: str = ""


@router.get("/taxonomy")
def get_taxonomy():
    """Return active categories and known subcategories from the database."""
    taxonomy = categories.load_taxonomy()
    dests = categories.destinations(refresh=True)
    sub_map: dict[int, set[str]] = {}
    for d in dests:
        if d.subcategory:
            sub_map.setdefault(d.category_id, set()).add(d.subcategory)
    default_subs = ["market", "banking", "economy", "corporate", "earnings", "ipo", "commodity", "currency", "technology", "business"]
    return {
        "categories": [
            {
                "id": c.id,
                "name": c.name,
                "slug": c.slug,
                "parent_id": c.parent_id,
                "subcategories": sorted(sub_map.get(c.id, set())),
            }
            for c in taxonomy
        ],
        "subcategories": sorted(set(default_subs).union(*(sub_map.values() or [set()]))),
    }


@router.put("/items/{item_id}/categories")
def put_item_categories(item_id: int, body: CategoriesBody, user: dict = Depends(require_auth)):
    """Save multiple category & subcategory assignments for an item."""
    selections = [s.model_dump() for s in body.assignments]
    if not selections and body.category_id is not None:
        selections = [{"category_id": body.category_id, "subcategory": body.subcategory, "is_primary": True}]
    try:
        return actions.set_categories(item_id, selections, _who(user))
    except actions.ActionError as exc:
        raise HTTPException(400, detail=str(exc))


@router.get("/stocks")
def stock_search(q: str = Query(..., min_length=1, max_length=60)):
    return {"stocks": entities.search_stocks(q)}


# ── History & logs ───────────────────────────────────────────────────

@router.get("/history")
def run_history(limit: int = Query(40, ge=1, le=200)):
    return {"runs": runtime.history(limit)}


@router.get("/logs")
def logs(level: str = "", hours: int = Query(24, ge=1, le=168), limit: int = Query(150, ge=1, le=500)):
    with get_db_session() as session:
        query = session.query(ScraperLog).filter(
            ScraperLog.stage == store.PREFIX, ScraperLog.created_at >= datetime.utcnow() - timedelta(hours=hours))
        if level:
            query = query.filter(ScraperLog.level == level.upper())
        rows = query.order_by(ScraperLog.id.desc()).limit(limit).all()
        return {"items": [{"id": r.id, "item_id": r.pdf_id, "level": r.level, "message": r.message,
                           "created_at": _iso(r.created_at)} for r in rows]}


# ── Public: generated images (referenced by website articles) ────────

@media_router.get("/media/generated/{filename}", include_in_schema=False)
def generated_image(filename: str):
    if not images.FILE_PATTERN.match(filename):
        raise HTTPException(404)
    path = images.image_dir() / filename
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(str(path), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
