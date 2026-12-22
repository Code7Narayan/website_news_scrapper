"""
Reads eligible articles from the existing `news` table.
Strictly selects only Status = 'published' AND configured Rating (default B; or A/B/C/D/ALL).
Never modifies `news`.
"""

from typing import Optional
from urllib.parse import quote

from sqlalchemy import text

from app.database import get_db_session
from app.services.news_service import NewsService
from app.whatsapp_automation import config
from app.whatsapp_automation.store import ensure_table

_COLUMNS = (
    "n.id, n.title, n.slug, n.excerpt, n.thumbnail, n.category_id, c.name AS category_name, "
    "n.subcategory, n.rating, n.stock_symbol, n.published_at, n.created_at"
)
_FROM = "FROM news n LEFT JOIN categories c ON c.id = n.category_id"


def _rating_clause(rating: Optional[str] = None) -> tuple[str, dict]:
    """Build a parameterized IN clause for all selected ratings."""
    ratings = config.get_ratings(rating)
    params = {f"rating_{i}": value for i, value in enumerate(ratings)}
    placeholders = ", ".join(f":rating_{i}" for i in range(len(ratings)))
    return f"n.status = 'published' AND n.rating IN ({placeholders})", params


def article_url(slug: str) -> str:
    return config.get_str("wa_site_url") + config.get_str("wa_article_path").replace("{slug}", slug or "")


def image_url(thumbnail: Optional[str]) -> str:
    path = (thumbnail or "").strip()
    if not path:
        return ""
    if config.get_bool("wa_skip_default_image") and "default_news" in path:
        return ""
    if path.lower().startswith(("http://", "https://")):
        return path.replace(" ", "%20")
    encoded = quote(path.lstrip("/"), safe="/:@")
    return f"{config.get_str('wa_site_url')}/{encoded}"


def _to_dict(row, cats_by_id: Optional[dict] = None) -> dict:
    m = row._mapping
    when = m["published_at"] or m["created_at"]
    primary_cat = m["category_name"] or ""
    primary_sub = m["subcategory"] or ""
    cats = (cats_by_id or {}).get(m["id"])
    if not cats and (m["category_id"] or primary_cat or primary_sub):
        cats = [{
            "category_id": m["category_id"],
            "category": primary_cat,
            "subcategory": primary_sub.lower(),
            "is_primary": True,
            "label": f"{primary_cat} › {primary_sub.lower()}" if primary_sub else primary_cat,
        }]
    return {
        "id": m["id"],
        "title": (m["title"] or "").strip(),
        "slug": m["slug"] or "",
        "summary": (m["excerpt"] or "").strip(),
        "thumbnail": (m["thumbnail"] or "").strip(),
        "image_url": image_url(m["thumbnail"]),
        "url": article_url(m["slug"] or ""),
        "category_id": m["category_id"],
        "category": primary_cat,
        "subcategory": primary_sub,
        "categories": cats or [],
        "rating": m["rating"] or "",
        "symbol": m["stock_symbol"] or "",
        "published_at": (when.isoformat(timespec="seconds") if hasattr(when, "isoformat") else str(when)) if when else None,
    }


def fetch_due_articles(
    channel_id: str,
    limit: int = 3,
    since_hours: int = 0,
    rating: Optional[str] = None,
    newest_first: bool = False,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
) -> list[dict]:
    """
    Fetch published articles matching `rating` that have not yet been published to `channel_id`,
    plus failed articles whose `next_retry_at` has arrived.
    `since_hours == 0` means no age limit.
    """
    ensure_table()
    where_base, params = _rating_clause(rating)
    fetch_limit = max(int(limit) * 4, 50) if (category or subcategory) else int(limit)
    params.update({"cid": channel_id, "limit": fetch_limit})
    age_sql = ""
    if since_hours and int(since_hours) > 0:
        age_sql = " AND COALESCE(n.published_at, n.created_at) >= (NOW() - INTERVAL :hours HOUR)"
        params["hours"] = int(since_hours)

    order = "DESC" if newest_first else "ASC"
    sql = (
        f"SELECT {_COLUMNS} {_FROM} "
        "LEFT JOIN whatsapp_delivery_logs w ON w.news_id = n.id AND w.channel_id = :cid "
        f"WHERE {where_base}{age_sql} "
        "  AND ("
        "       w.id IS NULL "
        "    OR (w.status = 'failed' AND w.next_retry_at IS NOT NULL AND w.next_retry_at <= UTC_TIMESTAMP())"
        "  ) "
        f"ORDER BY COALESCE(n.published_at, n.created_at) {order}, n.id {order} "
        "LIMIT :limit"
    )
    with get_db_session() as session:
        rows = session.execute(text(sql), params).fetchall()
    cats_by_id = NewsService.get_category_assignments_batch([r._mapping["id"] for r in rows])
    items = [_to_dict(r, cats_by_id) for r in rows]
    if category or subcategory:
        items = [a for a in items if NewsService.matches_category_filter(a, category, subcategory)]
        items = items[:int(limit)]
    return items


def fetch_one_eligible(news_id: Optional[int] = None, rating: Optional[str] = None) -> Optional[dict]:
    """Fetch a single published article (specific ID, or latest matching `rating`) for manual testing."""
    if news_id is not None:
        where = "n.status = 'published' AND n.rating IN ('A', 'B', 'C', 'D') AND n.id = :nid"
        params: dict = {"nid": int(news_id)}
    else:
        where, params = _rating_clause(rating)

    sql = (
        f"SELECT {_COLUMNS} {_FROM} "
        f"WHERE {where} "
        "ORDER BY COALESCE(n.published_at, n.created_at) DESC, n.id DESC LIMIT 1"
    )
    with get_db_session() as session:
        row = session.execute(text(sql), params).fetchone()
    if not row:
        return None
    cats_by_id = NewsService.get_category_assignments_batch([row._mapping["id"]])
    return _to_dict(row, cats_by_id)
