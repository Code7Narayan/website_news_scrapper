"""
The news workflow.

run()
  recover interrupted items, expire stale approvals
  poll sources -> extract -> access check -> previously seen? -> validate
                -> website sitemap / news (48h) -> approval queue
  for each approved item:
      re-check the website
      -> ONE AI request: article + score + category + stock/sector + article type
         (prompt: app.ai.prompts; the result is stored and reused on retries)
      -> score below the minimum, or article type "Yes": upload as a website DRAFT, no image, stop
      -> otherwise: image -> upload (draft) -> history -> publish
"""

import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from app.ai.errors import explain
from app.ai.provider import get_active_provider
from app.automation import categories, compare, config, entities, filters, images, paywall, publisher, quality, runtime, sources, store, writer
from app.automation.extract import (Article, Link, extract_article, looks_like_feed, parse_date, parse_feed, parse_listing,
                                    story_only)
from app.automation.net import BrowserRenderer, Fetcher, FetchError
from app.automation.store import S
from app.automation.textutil import canonical_url, content_fingerprint
from app.services.duplicate_engine import DuplicateEngine
from app.services.news_service import NewsService
from app.services.retry_engine import compute_next_retry
from app.services.settings_service import settings_service
from app.utils.logger import get_logger

logger = get_logger(__name__)
_duplicates = DuplicateEngine()

_COUNTERS = ("found", "new", "pending", "approved", "published", "duplicates", "already_uploaded", "restricted",
             "invalid", "filtered", "low_score", "needs_review", "retrying", "failed", "expired", "source_errors")
_STATUS_COUNTER = {
    S.PENDING: "pending", S.APPROVED: "approved", S.DUPLICATE: "duplicates", S.UPLOADED: "already_uploaded",
    S.RESTRICTED: "restricted", S.INVALID: "invalid", S.EXTRACT_RETRY: "retrying", S.EXTRACT_FAILED: "failed",
    S.EXPIRED: "expired",
}


_SITE_TTL = 600          # seconds; many websites are checked one after another
_SITE_CACHE: dict = {"list": None, "at": 0.0}


class Context:
    def __init__(self, fetcher: Fetcher, browser: BrowserRenderer, summary: dict):
        self.fetcher = fetcher
        self.browser = browser
        self.summary = summary
        self._history = None
        self._site = None
        self._stocks = None

    @property
    def history(self) -> list:
        if self._history is None:
            self._history = compare.history_references()
        return self._history

    @property
    def site(self) -> list:
        """What the website already has: sitemap + news table, last 48 hours."""
        if self._site is None and _SITE_CACHE["list"] is not None and time.monotonic() - _SITE_CACHE["at"] < _SITE_TTL:
            self._site = list(_SITE_CACHE["list"])
        if self._site is None:
            url = config.get_str("target_sitemap_url")
            entries, error = [], ""
            if url:
                try:
                    entries = compare.fetch_sitemap(self.fetcher, url)
                except Exception as exc:
                    error = str(exc)
                    store.log("WARNING", f"Website sitemap could not be read, comparing with the news table only: {exc}")
            recent = compare.website_news()
            compare.record_sitemap_state(url, len(entries), len(recent), error)
            try:
                compare.enrich_sitemap_summaries(entries, known_titles=[r.title for r in recent])
            except Exception as exc:
                logger.warning(f"Sitemap summaries unavailable, comparing headlines only: {exc}")
            self._site = recent + entries
            _SITE_CACHE.update(list=list(self._site), at=time.monotonic())
        return self._site

    @property
    def stocks(self) -> list:
        if self._stocks is None:
            self._stocks = entities.load_stocks()
        return self._stocks

    def count(self, status: str) -> None:
        key = _STATUS_COUNTER.get(status)
        if key:
            self.summary[key] += 1


def _threshold() -> float:
    return config.get_int("wf1_similarity_threshold") / 100


def _age_cutoff() -> datetime:
    return datetime.utcnow() - timedelta(hours=config.get_int("wf1_max_age_hours"))


def _cancelled() -> bool:
    return runtime.cancel_requested.is_set()


# ── Collection ────────────────────────────────────────────────────────

def _browser_allowed(source: sources.Source) -> bool:
    return config.get_str("wf1_browser_mode") != "never" and source.render != "http"


def _browser_first(source: sources.Source) -> bool:
    return _browser_allowed(source) and (source.render == "browser" or config.get_str("wf1_browser_mode") == "always")


def discover(ctx: Context, source: sources.Source) -> list[Link]:
    def links_from(page) -> list[Link]:
        if looks_like_feed(page.body):
            return parse_feed(page.body, page.url)
        return parse_listing(page.text, page.url, source.link_pattern)

    page = None
    if source.kind == "html" and _browser_first(source):
        page = ctx.browser.render(source.url)
    if page is None:
        page = ctx.fetcher.get(source.url)
    links = links_from(page)
    if not links and source.kind == "html" and page.via == "http" and _browser_allowed(source):
        rendered = ctx.browser.render(source.url)
        if rendered:
            links = links_from(rendered)
    if not links:
        raise FetchError("no article links found (check the URL, kind and link pattern)")
    return links


def _merge(article: Article, link: Link) -> Article:
    article.title = article.title or link.title
    article.summary = article.summary or link.summary
    article.image_url = article.image_url or link.image_url
    article.published = article.published or link.published
    return article


def fetch_article(ctx: Context, source: sources.Source, link: Link) -> tuple[Article, paywall.Verdict]:
    use_ai = config.get_bool("wf1_ai_paywall_check")
    article = None
    if _browser_first(source):
        page = ctx.browser.render(link.url)
        if page:
            article = extract_article(page.text, page.url, "browser")
    if article is None:
        page = ctx.fetcher.get(link.url)
        if "pdf" in page.content_type or page.body[:4] == b"%PDF":
            raise FetchError("link is not a web page")
        article = extract_article(page.text, page.url)
    _merge(article, link)
    verdict = paywall.classify(article, use_ai)
    # JavaScript-rendered pages: only for articles that are openly accessible
    if (verdict.access == paywall.FREE and article.via == "http" and _browser_allowed(source)
            and len(article.text) < config.get_int("wf1_min_source_chars")):
        try:
            page = ctx.browser.render(link.url)
            if page:
                rendered = _merge(extract_article(page.text, page.url, "browser"), link)
                if len(rendered.text) > len(article.text):
                    article, verdict = rendered, paywall.classify(rendered, use_ai)
        except FetchError as exc:
            logger.info(f"Browser retry failed for {link.url}: {exc}")
    if verdict.access == paywall.FREE:
        article.text = story_only(article.text)
    return article, verdict


def validate(article: Article) -> Optional[str]:
    """Reject content that is not good enough to send to the AI."""
    if len(article.title.strip()) < 15:
        return "no usable headline"
    minimum = config.get_int("wf1_min_source_chars")
    text = article.text.strip()
    if len(text) < minimum:
        return f"only {len(text)} characters of article text were accessible (minimum {minimum})"
    if sum(c.isalnum() or c.isspace() for c in text) / len(text) < 0.8:
        return "extracted text looks like markup or noise"
    words = text.lower().split()
    if len(words) < 80 or len(set(words)) / len(words) < 0.2:
        return "extracted text is repetitive or not article prose"
    return None


def _save_item(ctx: Context, existing: Optional[store.Item], link: Link, source_id: str, status: str,
               record: dict, error: str = "", fingerprint: str = "", published=None, **fields) -> Optional[int]:
    store.note(record, f"{status.replace('wf1_', '')}: {error}" if error else status.replace("wf1_", ""))
    title = record.get("title") or link.title or link.url
    if existing:
        store.save(existing.id, record, status=status, title=title, error=error or None, fingerprint=fingerprint or None,
                   published=published, **fields)
        item_id = existing.id
    else:
        item_id = store.create(link.url, source_id, title, status, record, error=error,
                               fingerprint=fingerprint, published=published)
        if item_id and fields:
            store.save(item_id, **fields)
    if item_id:
        ctx.count(status)
        level = "WARNING" if status in (S.EXTRACT_FAILED, S.EXTRACT_RETRY) else "INFO"
        store.log(level, f"{status.replace('wf1_', '')}: {title[:150]}" + (f" ({error})" if error else ""), item_id)
    return item_id


def ingest(ctx: Context, source: sources.Source, link: Link, existing: Optional[store.Item] = None) -> Optional[int]:
    record = dict(existing.record) if existing else {}
    record.update({"source_id": source.id, "source_name": source.name, "source_url": source.url,
                   "url": link.url, "category_hint": source.category, "source_categories": source.categories})
    record.setdefault("title", link.title)
    record.setdefault("summary", link.summary)
    record.setdefault("image_url", link.image_url)
    try:
        article, verdict = fetch_article(ctx, source, link)
    except Exception as exc:
        transient = getattr(exc, "transient", False)
        blocked = getattr(exc, "blocked", False)
        attempts = (existing.extract_attempts if existing else 0) + 1
        fields = {"extract_attempts": attempts, "next_retry_at": None}
        if blocked:
            status = S.RESTRICTED
            record["access"] = {"status": "blocked", "reason": str(exc)[:200], "method": "http"}
        elif transient and attempts < config.get_int("wf1_max_attempts"):
            status = S.EXTRACT_RETRY
            retry_after = getattr(exc, "retry_after", None)
            if retry_after:
                fields["next_retry_at"] = datetime.utcnow() + timedelta(seconds=float(retry_after))
            else:
                fields["next_retry_at"] = compute_next_retry(attempts, "extract")
        else:
            status = S.EXTRACT_FAILED
        if not isinstance(exc, FetchError):
            logger.error(f"Extraction crashed for {link.url}: {exc}", exc_info=True)
        return _save_item(ctx, existing, link, source.id, status, record, str(exc)[:500], published=link.published, **fields)

    accessible = verdict.access == paywall.FREE
    record.update({
        "title": article.title, "summary": article.summary[:1500], "image_url": article.image_url,
        "image_candidates": list(dict.fromkeys(u for u in [link.image_url, *article.image_candidates] if u))[:8],
        "text": article.text if accessible else "",     # restricted text is never retained
        "published": article.published.isoformat() if article.published else "",
        "canonical": article.url, "via": article.via,
        "access": {"status": verdict.access, "reason": verdict.reason, "method": verdict.method},
    })
    fingerprint = content_fingerprint(article.text) if accessible and len(article.text) > 300 else ""
    record["fingerprint"] = fingerprint

    def finish(status: str, error: str = "") -> Optional[int]:
        return _save_item(ctx, existing, link, source.id, status, record, error, fingerprint,
                          article.published, next_retry_at=None)

    if article.published and article.published < _age_cutoff():
        return finish(S.EXPIRED, "published before the age limit")
    if not accessible:
        return finish(S.RESTRICTED, f"{verdict.access}: {verdict.reason}")

    opinion = quality.judge(article)
    if opinion:
        ctx.summary["filtered"] = ctx.summary.get("filtered", 0) + 1
        return finish(S.INVALID, f"filtered: {opinion}")

    own_id = existing.id if existing else None
    references = [r for r in ctx.history if r.url != link.url]
    if article.url != canonical_url(link.url) and store.url_key(article.url) in store.known_keys([store.url_key(article.url)]):
        match = compare.Match(article.title, "history", article.url, 1.0, "same canonical URL")
    else:
        match = compare.find_match(article.title, compare.summary_of(article.summary, article.text), references, _threshold(), article.text)
    if match:
        record["duplicate"] = asdict(match)
        _duplicates.log_duplicate(link.url, store.url_key(link.url), "web_story", own_id)
        return finish(S.DUPLICATE, match.describe())

    unwanted = filters.skip_reason(article.title, article.url)
    if unwanted:
        ctx.summary["filtered"] = ctx.summary.get("filtered", 0) + 1
        return finish(S.INVALID, f"filtered: {unwanted}")

    problem = validate(article)
    if problem:
        return finish(S.INVALID, problem)

    match = compare.find_match(article.title, compare.summary_of(article.summary, article.text), ctx.site, _threshold())
    if match:
        record["duplicate"] = asdict(match)
        return finish(S.UPLOADED, match.describe())

    status = S.APPROVED
    item_id = finish(status)
    if item_id:
        ctx.history.append(compare.Reference(title=article.title, summary=article.summary, origin="history",
                                             url=link.url, fingerprint=fingerprint))
    return item_id


def _skip_unwanted(ctx: Context, source: sources.Source, links: list) -> list:
    """Record filtered headlines (so they are not looked at again) and return the rest."""
    words = filters.phrases()
    wanted = []
    for link in links:
        reason = filters.skip_reason(link.title, link.url, words)
        if not reason:
            wanted.append(link)
            continue
        record = {"source_id": source.id, "source_name": source.name, "url": link.url, "category_hint": source.category,
                  "title": link.title or link.url}
        store.note(record, f"filtered: {reason}")
        if store.create(link.url, source.id, record["title"], S.INVALID, record, error=f"Filtered: {reason}",
                        published=link.published):
            ctx.summary["filtered"] += 1
    return wanted


_MAX_CONSECUTIVE_403 = 3


def _poll(ctx: Context, only: Optional[list] = None) -> None:
    prev_health = sources.health()
    health = {}
    per_source = config.get_int("wf1_max_new_per_source")
    checked = config.get_int("wf1_max_links_per_source")
    active = [s for s in sources.enabled() if only is None or s.id in only]
    for position, source in enumerate(active):
        if _cancelled():
            break
        prev_entry = prev_health.get(source.id, {})
        if only is None and prev_entry.get("paused_403"):
            logger.info("Skipping source '%s': paused after consecutive HTTP 403 responses", source.id)
            continue
        runtime.heartbeat("polling", label=source.id)
        runtime.progress("Reading websites", position, len(active), source.name)
        entry = {"checked_at": datetime.utcnow().isoformat(timespec="seconds") + "Z", "ok": True,
                 "status": "ok", "found": 0, "new": 0, "error": "",
                 "consecutive_403": 0, "paused_403": False}
        health[source.id] = entry
        try:
            links = discover(ctx, source)
            cutoff = _age_cutoff()
            recent = [l for l in links if not l.published or l.published >= cutoff]
            recent.sort(key=lambda l: l.published or datetime.min, reverse=True)
            recent = recent[:checked]
            known = store.known_keys(store.url_key(l.url) for l in recent)
            unseen = [l for l in recent if store.url_key(l.url) not in known]
            fresh = _skip_unwanted(ctx, source, unseen)[:per_source]
            entry["found"] = len(links)
            ctx.summary["found"] += len(links)
            for number, link in enumerate(fresh):
                if _cancelled():
                    break
                runtime.heartbeat("extracting", label=source.id)
                runtime.progress("Reading websites", position + number / len(fresh), len(active),
                                 f"{source.name}: article {number + 1} of {len(fresh)}")
                if ingest(ctx, source, link):
                    entry["new"] += 1
                    ctx.summary["new"] += 1
        except Exception as exc:
            is_blocked = bool(getattr(exc, "blocked", False))
            status_code = getattr(exc, "status_code", None)
            is_403 = status_code == 403 or (is_blocked and "403" in str(exc))
            if is_403:
                consecutive_403 = int(prev_entry.get("consecutive_403", 0)) + 1
                paused = consecutive_403 >= _MAX_CONSECUTIVE_403
                entry.update(
                    ok=False,
                    status="paused_403" if paused else "blocked_403",
                    error=str(exc)[:200],
                    consecutive_403=consecutive_403,
                    paused_403=paused,
                )
            else:
                entry.update(
                    ok=False,
                    status="blocked" if is_blocked else "error",
                    error=str(exc)[:200],
                    consecutive_403=0,
                    paused_403=False,
                )
            ctx.summary["source_errors"] += 1
            if entry.get("paused_403"):
                store.log(
                    "WARNING",
                    f"Source '{source.name}' returned HTTP 403 {entry['consecutive_403']} consecutive times; "
                    "automatic polling paused until manually checked.",
                )
            else:
                store.log("WARNING", f"Source '{source.name}' failed: {exc}")
            if not isinstance(exc, FetchError):
                logger.error(f"Source {source.id} crashed: {exc}", exc_info=True)
    runtime.progress("Reading websites", len(active), len(active), "")
    sources.record_health(health)


def _retry_extractions(ctx: Context) -> None:
    for item in store.due([S.EXTRACT_RETRY], 15):
        if _cancelled():
            break
        source = sources.get(item.source_id) or sources.Source(id=item.source_id or "removed", name="Removed source", url=item.url)
        published = parse_date(item.record.get("published", "")) or item.published
        link = Link(url=item.url, title=item.record.get("title", item.title), summary=item.record.get("summary", ""),
                    image_url=item.record.get("image_url", ""), published=published)
        runtime.heartbeat("extracting", item.id)
        ingest(ctx, source, link, existing=item)


# ── Processing ────────────────────────────────────────────────────────

def _step(record: dict, name: str, state: str, detail: str = "") -> None:
    record.setdefault("steps", {})[name] = {"state": state, "detail": detail[:300],
                                            "at": datetime.utcnow().isoformat(timespec="seconds") + "Z"}


def _mapping_of(record: dict) -> entities.Mapping:
    return entities.Mapping(**(record.get("manual_mapping") or record.get("mapping") or {}))


def _analyse(ctx: Context, record: dict) -> None:
    """Tasks 1-5 of the central prompt in one AI request: article, score, category, stock/sector, article type.

    A result already stored on the record is reused, so a retry after a later failure never asks again.
    """
    if record.get("draft") and record.get("analysis"):
        _step(record, "rewrite", "done", "reused")
        return
    if record.get("draft") and record.get("score") is not None:      # written before the combined request existed
        record["analysis"] = {"score": record["score"], "grade": record.get("grade", ""), "category": "",
                              "stock": "", "sector": "", "article_type": "No"}
        _step(record, "rewrite", "done", "reused")
        return
    _step(record, "rewrite", "running")
    title, summary, text = record.get("title", ""), record.get("summary", ""), record.get("text", "")
    companies = ()
    if not record.get("manual_mapping"):        # listed companies found for free in the text help the AI name the stock
        companies = tuple(c.name for c in entities.find_candidates(title, summary, text, ctx.stocks)[:8])
    try:
        result = writer.analyse(title, summary, text, config.get_int("wf1_max_copy_overlap"), companies)
    except Exception as exc:
        _step(record, "rewrite", "failed", str(exc))
        raise
    record["draft"] = result.draft.to_dict()
    record["analysis"] = result.record()
    record["score"], record["grade"] = result.score, result.grade
    _step(record, "rewrite", "done")
    _step(record, "score", "done", f"{result.score} ({result.grade})")
    _step(record, "category", "done", result.category)
    _step(record, "article_type", "done", "Yes" if result.legal_review else "No")


def _map_stocks(ctx: Context, record: dict) -> entities.Mapping:
    """Stock and sector: the operator's choice, an earlier result, or task 4 of the combined answer."""
    chosen = record.get("manual_mapping") or record.get("mapping")
    if chosen:
        mapping = entities.Mapping(**chosen)
    else:
        title, summary, text = record.get("title", ""), record.get("summary", ""), record.get("text", "")
        found = record["analysis"]
        if config.get_bool("wf1_ai_entity_check"):
            mapping = entities.from_analysis(found.get("category", ""), found.get("stock", ""), found.get("sector", ""),
                                             title, summary, text, ctx.stocks, allow_all_indian=True)
        else:
            mapping = entities.identify(title, summary, text, use_ai=False, stocks=ctx.stocks)
        record["mapping"] = mapping.to_dict()
    _step(record, "mapping", "done", ", ".join(s["symbol"] for s in mapping.all_stocks()) or mapping.sector or "no stock")
    return mapping


def _make_image(item_id: int, record: dict, mapping: entities.Mapping) -> None:
    current = record.get("image") or {}
    if current.get("path") and Path(current["path"]).exists():
        return
    _step(record, "image", "running")
    try:
        generated = images.make_for(item_id, record, mapping)
    except Exception as exc:
        _step(record, "image", "failed", str(exc))
        raise
    record["image"] = asdict(generated)
    _step(record, "image", "done", generated.note or generated.provider)


def _remember_on_site(ctx: Context, record: dict) -> None:
    draft = record["draft"]
    ctx.site.append(compare.Reference(title=draft["title"], summary=draft["summary"], origin="website",
                                      url=record["upload"]["slug"]))


def _park_as_draft(ctx: Context, item: store.Item, record: dict, mapping: entities.Mapping,
                   status: str, reason: str) -> None:
    """Score below the minimum, or task 5 = Yes: the article goes to the website as a draft, with no image and not live.

    The picture is made only if a person later approves it (see `publisher.attach_image`).
    """
    runtime.heartbeat("uploading", item.id)
    _step(record, "image", "skipped", "not generated for a draft")
    _step(record, "upload", "running")
    record["upload"] = publisher.upload(item.id, record, mapping)
    record["upload"]["website_status"] = "draft"
    record["upload"]["held"] = reason
    _step(record, "upload", "done", "saved as a draft without an image")
    _remember_on_site(ctx, record)
    store.note(record, f"{reason}; uploaded as draft news #{record['upload']['news_id']} without an image")
    store.save(item.id, record, status=status, error=f"{reason}; saved as a website draft without an image")
    ctx.summary["low_score" if status == S.LOW_SCORE else "needs_review"] += 1
    store.log("INFO", f"Saved as a draft without an image: {reason}", item.id)


def _process(ctx: Context, item_id: int) -> None:
    item = store.get(item_id)
    record = item.record
    if not record.get("upload"):
        if not record.get("draft") and not record.get("text"):
            raise writer.WriteError("source text is no longer stored; use Retry to extract it again", transient=False)
        if not record.get("override") and not record.get("draft"):
            match = compare.find_match(record.get("title", ""), compare.summary_of(record.get("summary", ""), record.get("text", "")), ctx.site, _threshold())
            if match:
                record["duplicate"] = asdict(match)
                store.note(record, "already on the website")
                store.save(item.id, record, status=S.UPLOADED, error=match.describe())
                ctx.count(S.UPLOADED)
                store.log("INFO", f"Skipped, already uploaded: {match.describe()}", item.id)
                return

        runtime.heartbeat("generating", item.id, item.symbol)
        try:
            _analyse(ctx, record)
        finally:
            store.save(item.id, record, score=record.get("score"), grade=record.get("grade") or None)
        NewsService._clear_ai_alert()
        mapping = _map_stocks(ctx, record)
        store.save(item.id, record, symbol=(mapping.primary or {}).get("symbol") or None)

        # Automatic multi-category & multi-subcategory classification before upload/persistence
        if not record.get("manual_categories"):
            analysis = record.get("analysis") or {}
            draft = record.get("draft") or {}
            cls_result = categories.classify_multi(
                draft.get("title") or record.get("title", ""),
                draft.get("summary") or record.get("summary", ""),
                draft.get("body") or record.get("text", ""),
                source_id=record.get("source_id", item.source_id),
                source_name=record.get("source_name", ""),
                source_url=record.get("source_url", record.get("url", "")),
                category_hint=record.get("category_hint", ""),
                source_categories=record.get("source_categories"),
                announcement_type=record.get("announcement_type", ""),
                ai_category=analysis.get("category", ""),
                ai_categories=analysis.get("categories"),
                companies=tuple(s["name"] for s in mapping.all_stocks() if s.get("name")),
            )
            record["categories"] = [a.to_dict() for a in cls_result.assignments]
            record["classification_status"] = cls_result.status
            record["classification_error"] = cls_result.error
            record["classification_method"] = cls_result.method
            _step(
                record,
                "category",
                "done" if cls_result.assignments else "uncertain",
                ", ".join(a.label for a in cls_result.assignments) or cls_result.error,
            )
            store.save(item.id, record)

        # nothing below is paid for or published unless the story clears these two checks
        if not record.get("override"):
            minimum = config.get_int("wf1_min_publish_score")
            if record["score"] < minimum:
                _park_as_draft(ctx, item, record, mapping, S.LOW_SCORE, f"score {record['score']} is below the minimum {minimum}")
                return
            if (record.get("analysis") or {}).get("article_type") == "Yes":
                _park_as_draft(ctx, item, record, mapping, S.LEGAL_REVIEW,
                               "marked Yes for article type (investigative reporting, analysis or investment advice)")
                return

        # approved and cleared: only now is the image made
        runtime.heartbeat("image", item.id)
        _make_image(item.id, record, mapping)
        store.save(item.id, record, local_path=(record.get("image") or {}).get("path") or None)

        runtime.heartbeat("uploading", item.id)
        _step(record, "upload", "running")
        record["upload"] = publisher.upload(item.id, record, mapping)
        _step(record, "upload", "done", record["upload"].get("image_note", ""))
        # history and website tracking are updated before the story goes live
        _remember_on_site(ctx, record)
        store.note(record, f"uploaded as news #{record['upload']['news_id']}")
        store.save(item.id, record)
    elif record["upload"].get("image_pending"):
        # a draft held back earlier that a person has now sent through: make its picture, then publish
        runtime.heartbeat("image", item.id)
        _step(record, "image", "running")
        publisher.attach_image(item.id, record, record["upload"], _mapping_of(record))
        _step(record, "image", "done", record["upload"].get("image_note", "") or (record.get("image") or {}).get("provider", ""))
        store.save(item.id, record, local_path=(record.get("image") or {}).get("path") or None)

    runtime.heartbeat("publishing", item.id)
    status = publisher.publish(record["upload"])
    record["upload"]["website_status"] = status
    _step(record, "publish", "done", status)
    store.note(record, f"website status: {status}")
    store.save(item.id, record, status=S.PUBLISHED, error=None, next_retry_at=None)
    ctx.summary["published"] += 1
    store.log("INFO", f"Published ({status}) score={record.get('score')} grade={record.get('grade')}: "
                      f"{record.get('draft', {}).get('title', item.title)[:150]}", item.id)


def _fail(summary: dict, item_id: int, message: str, transient: bool) -> None:
    item = store.get(item_id)
    if item is None:
        return
    attempts = item.ai_attempts + 1
    record = item.record
    for step in record.get("steps", {}).values():
        if step.get("state") == "running":
            step.update(state="failed", detail=message[:300])
    retry = transient and attempts < config.get_int("wf1_max_attempts")
    next_at = compute_next_retry(attempts, "ai_generate") if retry else None
    store.note(record, f"attempt {attempts} failed: {message}")
    store.save(item_id, record, status=S.RETRY if retry else S.FAILED, error=message, ai_attempts=attempts,
               next_retry_at=next_at)
    summary["retrying" if retry else "failed"] += 1
    store.log("WARNING" if retry else "ERROR",
              f"Processing failed (attempt {attempts}){', will retry' if retry else ''}: {message}", item_id)
    NewsService._maybe_set_ai_alert(message)


def _approve_waiting(ctx: Context) -> None:
    """Automatic mode: nothing waits for a person."""
    for item in store.listing([S.PENDING], limit=100)[1]:
        if store.transition(item.id, [S.PENDING], S.APPROVED):
            store.save(item.id, store.note(item.record, "approved automatically"), error=None)


def _hold(item_id: int, message: str) -> None:
    """The AI account needs attention: keep the article queued without using one of its attempts."""
    item = store.get(item_id)
    record = item.record
    for step in record.get("steps", {}).values():
        if step.get("state") == "running":
            step.update(state="failed", detail=message[:300])
    store.note(record, f"waiting for the AI account: {message}")
    store.save(item_id, record, status=S.APPROVED, error=message, next_retry_at=None)
    store.log("ERROR", f"Writing stopped, the AI account needs attention: {message}", item_id)
    NewsService._maybe_set_ai_alert(message)


def _process_queue(ctx: Context, auto_approve: bool = True) -> None:
    if auto_approve:
        _approve_waiting(ctx)
    items = store.due([S.APPROVED, S.RETRY], config.get_int("wf1_max_process_per_run"))
    if not items:
        return
    if not settings_service.get_bool("ai_generation_enabled", True):
        store.log("WARNING", f"AI generation is disabled in Settings; {len(items)} approved item(s) are waiting")
        return
    delay = settings_service.get_int("ai_batch_delay_seconds", 3)
    for index, item in enumerate(items):
        if _cancelled():
            break
        if index and delay > 0:
            time.sleep(delay)
        if not store.transition(item.id, [S.APPROVED, S.RETRY], S.PROCESSING):
            continue
        runtime.progress("Writing and publishing", index, len(items), item.title[:80])
        try:
            _process(ctx, item.id)
        except publisher.DuplicateArticle as exc:
            fresh = store.get(item.id)
            store.save(item.id, store.note(fresh.record, f"duplicate article: {exc}"), status=S.DUPLICATE,
                       error=f"Duplicate article: {exc}")
            _duplicates.log_duplicate(item.url, store.url_key(item.url), "web_article", item.id)
            ctx.count(S.DUPLICATE)
        except writer.WriteError as exc:
            problem = explain(str(exc), get_active_provider())
            if problem and problem["blocking"]:
                _hold(item.id, str(exc))
                ctx.summary["ai_blocked"] = problem["title"]
                break
            _fail(ctx.summary, item.id, str(exc), exc.transient)
        except Exception as exc:
            logger.error(f"Processing item {item.id} crashed: {exc}", exc_info=True)
            _fail(ctx.summary, item.id, f"{type(exc).__name__}: {exc}"[:600], True)


# ── Housekeeping ──────────────────────────────────────────────────────

def _recover_interrupted(summary: dict) -> None:
    """We hold the single-runner lock, so anything still 'processing' was cut off."""
    for item in store.listing([S.PROCESSING], limit=100)[1]:
        _fail(summary, item.id, "interrupted (service restarted during processing)", True)


def _maintenance(summary: dict) -> None:
    cutoff = datetime.utcnow() - timedelta(hours=config.get_int("wf1_pending_expiry_hours"))
    for item in store.older_than([S.PENDING], cutoff):
        if store.transition(item.id, [S.PENDING], S.EXPIRED):
            store.save(item.id, store.note(item.record, "expired without approval"), error="Not approved in time")
            summary["expired"] += 1
    # free disk and database space; headline, summary and outcome are kept as history
    keep_until = datetime.utcnow() - timedelta(days=config.get_int("wf1_text_retention_days"))
    final = [S.PUBLISHED, S.FAILED, S.EXTRACT_FAILED, *store.SKIPPED]
    for item in store.trimmable(final, keep_until):
        record = item.record
        record.pop("text", None)
        path = (record.get("image") or {}).get("path")
        if path and item.status != S.PUBLISHED and not record.get("upload"):
            Path(path).unlink(missing_ok=True)
            record.pop("image", None)
        store.save(item.id, record, processed_at=datetime.utcnow())


# ── Entry points ──────────────────────────────────────────────────────

def run(trigger: str = "schedule", collect: bool = True, only: Optional[list] = None, process: bool = True,
        auto_approve: bool = True) -> dict:
    """
    One pass of the workflow.
      collect  read the websites (all that are on, or only the ids in `only`)
      process  write and publish what is approved
    Extraction retries go with a pass that is not limited to particular websites.
    """
    if not runtime.acquire():
        return {"skipped": True, "reason": "already_running"}
    summary: dict = {"trigger": trigger, **{k: 0 for k in _COUNTERS}}
    runtime.begin(collect)
    started = time.monotonic()
    try:
        _recover_interrupted(summary)
        _maintenance(summary)
        with Fetcher(config.get_int("wf1_request_delay_seconds")) as fetcher, \
                BrowserRenderer(fetcher, config.get_str("wf1_browser_channel")) as browser:
            ctx = Context(fetcher, browser, summary)
            if only is None:
                _retry_extractions(ctx)
            if collect:
                _poll(ctx, only)
            if process:
                _process_queue(ctx, auto_approve)
            if browser.unavailable_reason:
                summary["browser"] = browser.unavailable_reason
        if _cancelled():
            summary["cancelled"] = True
    except Exception as exc:
        logger.error(f"News workflow run failed: {exc}", exc_info=True)
        summary["error"] = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        summary["duration_sec"] = round(time.monotonic() - started, 1)
        runtime.release(summary)
    return summary


def run_in_background(trigger: str = "manual", collect: bool = True) -> None:
    threading.Thread(target=run, args=(trigger, collect), name="wf1-run", daemon=True).start()


def _waiting_for_writer() -> bool:
    if store.due([S.APPROVED, S.RETRY], 1):
        return True
    return bool(store.listing([S.PENDING], limit=1)[1])


def process_approved(trigger: str = "approved") -> dict:
    """With the scheduler stopped: finish what a person already approved (write, image, publish) and retries.

    Nothing is collected, nothing is auto-approved and no website is read.
    """
    if not store.due([S.APPROVED, S.RETRY], 1):
        return {"skipped": True, "reason": "nothing_approved"}
    return run(trigger, collect=False, only=[], auto_approve=False)


def process_waiting(trigger: str = "schedule") -> dict:
    """Write and publish whatever is approved, if anything is."""
    if not _waiting_for_writer():
        return {"skipped": True, "reason": "nothing_waiting"}
    return run(trigger, collect=False)


def collect_source(source_id: str, trigger: str = "schedule", wait_seconds: int = 900) -> dict:
    """
    Check one website (its own schedule, or 'Check now'), then pass new work to the writer.
    The same website is never checked twice at once. If another run holds the workflow, wait for it.
    """
    source = sources.get(source_id)
    if source is None or not source.enabled:
        return {"skipped": True, "reason": "website_off"}
    if not runtime.try_source(source_id):
        return {"skipped": True, "reason": "already_running"}
    try:
        deadline = time.monotonic() + wait_seconds
        while True:
            summary = run(f"{trigger}:{source_id}", collect=True, only=[source_id], process=False)
            if not summary.get("skipped") or time.monotonic() > deadline or _cancelled_all():
                break
            time.sleep(10)
    finally:
        runtime.release_source(source_id)
    if not summary.get("skipped"):
        process_waiting(f"{trigger}:write")
    return summary


def _cancelled_all() -> bool:
    return runtime.cancel_requested.is_set()
