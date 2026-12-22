"""
The news the bot may publish: rows of the website's existing `news` table that are published and have the configured
rating (B by default; the website's rating enum is A/B/C/D). This module only READS `news` and `categories`.
"""

from typing import Optional

from sqlalchemy import text

from app.database import get_db_session
from app.distribution import config
from app.services.news_service import NewsService

_COLUMNS = ("n.id, n.title, n.slug, n.excerpt, n.content, n.thumbnail, n.category_id, c.name AS category_name, "
            "n.subcategory, n.rating, n.stock_symbol, n.published_at, n.created_at")
_FROM = "FROM news n LEFT JOIN categories c ON c.id = n.category_id"


def _rating_where() -> tuple[str, dict]:
    """Build a parameterized IN clause for all selected ratings."""
    ratings = config.get_ratings("dist_rating")
    params = {f"rating_{i}": rating for i, rating in enumerate(ratings)}
    placeholders = ", ".join(f":rating_{i}" for i in range(len(ratings)))
    return f"WHERE n.status = 'published' AND n.rating IN ({placeholders})", params


def article_url(slug: str) -> str:
    return config.get_str("dist_site_url") + config.get_str("dist_article_path").replace("{slug}", slug or "")


def image_url(thumbnail: Optional[str]) -> str:
    """Public address of the news image, or '' (the website's placeholder is left out when that is switched on)."""
    path = (thumbnail or "").strip()
    if not path:
        return ""
    if config.get_bool("dist_skip_default_image") and "default_news" in path:
        return ""
    if path.lower().startswith(("http://", "https://")):
        return path
    return f"{config.get_str('dist_site_url')}/{path.lstrip('/')}"


def _row(r, cats_by_id: Optional[dict] = None) -> dict:
    m = r._mapping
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
        "id": m["id"], "title": (m["title"] or "").strip(), "slug": m["slug"] or "", "summary": (m["excerpt"] or "").strip(),
        "content": m["content"] or "", "thumbnail": m["thumbnail"] or "", "image_url": image_url(m["thumbnail"]),
        "url": article_url(m["slug"] or ""), "category_id": m["category_id"], "category": primary_cat,
        "subcategory": primary_sub, "categories": cats or [],
        "rating": m["rating"] or "", "symbol": m["stock_symbol"] or "",
        "published_at": (when.isoformat(timespec="seconds") if hasattr(when, "isoformat") else str(when)) if when else None,     # the website's own clock
    }


def count_eligible() -> int:
    where, params = _rating_where()
    with get_db_session() as session:
        return session.execute(text(f"SELECT COUNT(*) {_FROM} {where}"), params).scalar() or 0


def eligible(limit: int = 500, offset: int = 0, since_hours: Optional[int] = None,
             newest_first: bool = True, category: Optional[str] = None,
             subcategory: Optional[str] = None) -> list[dict]:
    """Published news with the configured rating, newest first (or oldest first), optionally filtered by time or category."""
    where, params = _rating_where()
    fetch_limit = max(int(limit) * 4, 200) if (category or subcategory) else int(limit)
    params.update({"limit": fetch_limit, "offset": 0 if (category or subcategory) else int(offset)})
    if since_hours:
        where += " AND COALESCE(n.published_at, n.created_at) >= (NOW() - INTERVAL :hours HOUR)"     # in the database's own clock
        params["hours"] = int(since_hours)
    order = "DESC" if newest_first else "ASC"
    with get_db_session() as session:
        rows = session.execute(
            text(f"SELECT {_COLUMNS} {_FROM} {where} ORDER BY COALESCE(n.published_at, n.created_at) {order}, n.id {order} "
                 "LIMIT :limit OFFSET :offset"), params).fetchall()
    cats_by_id = NewsService.get_category_assignments_batch([r._mapping["id"] for r in rows])
    items = [_row(r, cats_by_id) for r in rows]
    if category or subcategory:
        items = [a for a in items if NewsService.matches_category_filter(a, category, subcategory)]
        items = items[int(offset): int(offset) + int(limit)]
    return items


def get(news_id: int, require_eligible: bool = True) -> Optional[dict]:
    """One news by id. With `require_eligible` it must still be published with the configured rating."""
    params = {"id": news_id}
    if require_eligible:
        where, rating_params = _rating_where()
        params.update(rating_params)
        where += " AND n.id = :id"
    else:
        where = "WHERE n.id = :id"
    with get_db_session() as session:
        row = session.execute(text(f"SELECT {_COLUMNS} {_FROM} {where} LIMIT 1"), params).fetchone()
    if not row:
        return None
    cats_by_id = NewsService.get_category_assignments_batch([row._mapping["id"]])
    return _row(row, cats_by_id)
