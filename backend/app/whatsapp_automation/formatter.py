"""
Formats news articles for WhatsApp Channel publishing.
"""

import html
import re


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(value or ""))).strip()


def _shorten(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    cut = value[: max(max_len - 1, 0)].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…"


def format_news_post(news: dict, max_summary_len: int = 600) -> str:
    """
    Format:
    *NEWS HEADLINE*

    Short news summary goes here.

    *Read More:*
    Article URL
    """
    title = _clean(news.get("title", "")).replace("*", "")
    summary = _shorten(_clean(news.get("summary", "")), max_summary_len)
    url = (news.get("url") or "").strip()

    parts = []
    if title:
        parts.append(f"*{title}*")
    if summary:
        parts.append(summary)
    if url:
        parts.append(f"*Read More:*\n{url}")
    return "\n\n".join(parts)
