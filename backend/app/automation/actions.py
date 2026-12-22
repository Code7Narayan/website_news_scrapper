"""Operator actions on items: approve, reject, cancel, retry, override, remap."""

from pathlib import Path

from app.ai.errors import explain
from app.automation import categories, entities, images, publisher, store
from app.automation.store import S
from app.services.news_service import NewsService


class ActionError(Exception):
    pass


def _load(item_id: int) -> store.Item:
    item = store.get(item_id)
    if item is None:
        raise ActionError(f"Item #{item_id} not found")
    return item


def _move(item: store.Item, allowed: tuple, target: str, event: str, **fields) -> None:
    if item.status not in allowed or not store.transition(item.id, [item.status], target):
        raise ActionError(f"Item #{item.id} cannot be changed from '{item.status.replace('wf1_', '')}'")
    store.save(item.id, store.note(item.record, event), **fields)
    store.log("INFO", event, item.id)


def approve(item_id: int, who: str) -> str:
    _move(_load(item_id), (S.PENDING,), S.APPROVED, f"approved by {who}", error=None)
    return S.APPROVED


def reject(item_id: int, who: str) -> str:
    _move(_load(item_id), (S.PENDING,), S.REJECTED, f"rejected by {who}", error=f"Rejected by {who}")
    return S.REJECTED


def cancel(item_id: int, who: str) -> str:
    _move(_load(item_id), (S.APPROVED, S.RETRY, S.EXTRACT_RETRY, S.PENDING), S.CANCELLED,
          f"cancelled by {who}", error=f"Cancelled by {who}", next_retry_at=None)
    return S.CANCELLED


def retry(item_id: int, who: str) -> str:
    item = _load(item_id)
    has_content = bool(item.record.get("upload") or item.record.get("draft") or item.record.get("text"))
    if item.status in (S.FAILED, S.RETRY, S.CANCELLED) and has_content:
        target = S.APPROVED
        _move(item, (item.status,), target, f"retry requested by {who}", error=None, ai_attempts=0, next_retry_at=None)
    elif item.status in (S.EXTRACT_FAILED, S.EXTRACT_RETRY, S.RESTRICTED, S.INVALID, S.FAILED, S.CANCELLED):
        target = S.EXTRACT_RETRY
        _move(item, (item.status,), target, f"re-extraction requested by {who}", error=None,
              extract_attempts=0, next_retry_at=None)
    else:
        raise ActionError(f"Item #{item_id} cannot be retried from '{item.status.replace('wf1_', '')}'")
    return target


def override(item_id: int, who: str) -> str:
    """The operator disagrees with a skip: send the item back for approval."""
    item = _load(item_id)
    if not (item.record.get("text") or item.record.get("draft")):
        raise ActionError("This item no longer has article text stored, so it cannot be restored")
    item.record["override"] = True
    _move(item, (S.DUPLICATE, S.UPLOADED, S.LOW_SCORE, S.LEGAL_REVIEW, S.REJECTED, S.EXPIRED, S.CANCELLED), S.PENDING,
          f"restored for approval by {who}", error=None)
    return S.PENDING


def requeue_ai_failures(who: str) -> int:
    """After the AI account is fixed, give back the articles that failed because of it."""
    count = 0
    for item in store.listing([S.FAILED], limit=100)[1]:
        problem = explain(item.error)
        if problem and problem["blocking"]:
            try:
                retry(item.id, who)
                count += 1
            except ActionError:
                pass
    return count


def publish_draft(item_id: int, who: str) -> str:
    """Make an article that was uploaded as a draft live on the website."""
    item = _load(item_id)
    record = item.record
    upload = record.get("upload")
    if item.status not in (S.PUBLISHED, *store.WEBSITE_DRAFTS) or not upload or upload.get("website_status") == "published":
        raise ActionError(f"Item #{item_id} is not a website draft")
    try:
        if upload.get("image_pending"):          # the picture is made now that a person has cleared the draft
            publisher.attach_image(item_id, record, upload, entities.Mapping(**(record.get("mapping") or {})))
        upload["website_status"] = publisher.publish(upload, target="published")
    except publisher.PublishError as exc:
        raise ActionError(str(exc))
    except Exception as exc:
        raise ActionError(f"Could not finish the draft: {exc}")
    store.save(item_id, record, status=S.PUBLISHED, error=None,
               local_path=(record.get("image") or {}).get("path") or None)
    store.save(item_id, store.note(record, f"published by {who}"))
    store.log("INFO", f"published by {who}", item_id)
    return S.PUBLISHED


def delete(item_id: int, who: str, remove_from_website: bool = True) -> dict:
    """Delete a generated story: its image, and (if asked) the website draft or live article this app created.

    A small record (title and address) is kept, hidden from every list, so the same story is not collected again.
    """
    item = _load(item_id)
    if item.status == S.PROCESSING:
        raise ActionError("Item is being processed; try again in a moment")
    if item.status == S.DELETED:
        raise ActionError(f"Item #{item_id} is already deleted")
    record = item.record
    upload = record.get("upload")
    image = record.get("image") or {}
    website = None
    if upload and remove_from_website:
        try:
            website = publisher.remove_from_website(item_id, upload, image.get("filename", ""))
        except publisher.PublishError as exc:
            raise ActionError(str(exc))
        except Exception as exc:
            raise ActionError(f"Could not remove it from the website: {exc}")
    if not upload or website is not None:       # a picture the website still shows is kept
        path = image.get("path") or item.local_path
        if path and images.FILE_PATTERN.match(Path(path).name):
            Path(path).unlink(missing_ok=True)
    kept = {"source_id": record.get("source_id", item.source_id), "source_name": record.get("source_name", ""), "url": item.url,
            "title": record.get("title", item.title), "category_hint": record.get("category_hint", ""),
            "deleted": {"by": who, "was": item.status.replace("wf1_", ""), "website_removed": website is not None}}
    store.note(kept, f"deleted by {who}" + (" and removed from the website" if website is not None else ""))
    if not store.transition(item_id, [item.status], S.DELETED):
        raise ActionError("The item changed while it was being deleted; try again")
    store.save(item_id, kept, error=None, local_path=None, next_retry_at=None)
    store.log("INFO", f"deleted by {who}" + (f" (website rows removed: {website})" if website is not None else ""), item_id)
    return {"website_removed": website is not None}


def set_mapping(item_id: int, primary: str, related: list, sector: str, who: str) -> dict:
    item = _load(item_id)
    if item.status == S.PROCESSING:
        raise ActionError("Item is being processed; try again in a moment")
    try:
        mapping = entities.from_symbols(primary, related, sector)
    except ValueError as exc:
        raise ActionError(str(exc))
    record = item.record
    record["mapping"] = record["manual_mapping"] = mapping.to_dict()
    result = {"mapping": mapping.to_dict(), "applied_to_website": False}
    if record.get("upload"):
        assigned = publisher.remap_published(record["upload"], mapping)
        record["upload"].update(assigned)
        result["applied_to_website"] = True
    store.save(item_id, store.note(record, f"stock mapping changed by {who}"),
               symbol=(mapping.primary or {}).get("symbol") or None)
    return result


def set_categories(item_id: int, selections: list[dict], who: str) -> dict:
    """Validate and save multiple (category, subcategory) assignments on an item."""
    item = _load(item_id)
    if item.status == S.PROCESSING:
        raise ActionError("Item is being processed; try again in a moment")
    if not selections:
        raise ActionError("Select at least one category")
    taxonomy = categories.load_taxonomy()
    if not taxonomy:
        raise ActionError("No active categories found in database")

    resolved: list[categories.CategoryAssignment] = []
    for idx, entry in enumerate(selections):
        cat_id = entry.get("category_id")
        cat_name = str(entry.get("category") or "").strip()
        sub = str(entry.get("subcategory") or "").strip()
        sub_id = entry.get("sub_category_id")
        is_primary = bool(entry.get("is_primary", idx == 0))
        a = categories.resolve_assignment(
            taxonomy,
            category_id=int(cat_id) if cat_id is not None else None,
            category_name=cat_name,
            subcategory=sub,
            sub_category_id=int(sub_id) if sub_id is not None else None,
            is_primary=is_primary,
            source="manual",
        )
        if a is None:
            raise ActionError(f"Invalid category assignment: {cat_id or cat_name}")
        resolved.append(a)

    assignments = categories.deduplicate_assignments(resolved)
    record = item.record
    serialized = [a.to_dict() for a in assignments]
    record["categories"] = record["manual_categories"] = serialized
    record["classification_status"] = "manual"
    record["classification_error"] = ""
    record["classification_method"] = "manual"

    applied_to_website = False
    upload = record.get("upload")
    if upload:
        saved = NewsService.save_category_assignments(
            assignments,
            news_id=upload.get("news_id"),
            article_id=upload.get("article_id"),
            replace=True,
            classification_status="manual",
            classification_error="",
        )
        primary = next((a for a in saved if a["is_primary"]), saved[0] if saved else None)
        upload["categories"] = saved
        upload["classification_status"] = "manual"
        upload["classification_error"] = ""
        upload["category_method"] = "manual"
        if primary:
            upload["category_id"] = primary["category_id"]
            upload["category"] = primary["label"]
            upload["subcategory"] = primary["subcategory"]
        applied_to_website = True

    labels = ", ".join(a.label for a in assignments)
    store.save(item_id, store.note(record, f"categories updated by {who}: {labels}"))
    store.log("INFO", f"categories updated by {who}: {labels}", item_id)
    return {"categories": serialized, "applied_to_website": applied_to_website}
