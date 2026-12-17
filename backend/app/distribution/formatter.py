"""The post text for each platform: headline, summary and the link to the full story (plus the stock tag when there is one)."""

import html
import re
from urllib.parse import quote

TELEGRAM_TEXT_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024


def _clean(value: str) -> str:
    """Plain text: the website stores some text with HTML entities (it&#x27;s), which are turned back into characters here."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(value or ""))).strip()


def _shorten(value: str, room: int) -> str:
    if room <= 0:
        return ""
    if len(value) <= room:
        return value
    cut = value[: max(room - 1, 0)].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…"


def _tag(symbol: str) -> str:
    symbol = re.sub(r"[^A-Za-z0-9_]", "", symbol or "")
    return f"#{symbol.upper()}" if symbol else ""


def telegram(news: dict, with_image: bool) -> str:
    """HTML for sendMessage, or a caption for sendPhoto (shorter limit)."""
    limit = TELEGRAM_CAPTION_LIMIT if with_image else TELEGRAM_TEXT_LIMIT
    title = html.escape(_clean(news["title"]))
    link = f'🔗 <a href="{html.escape(news["url"], quote=True)}">Read the full story</a>'
    head = f"<b>{title}</b>"
    fixed = len(head) + len(link) + 6
    room = limit - fixed
    raw = _clean(news.get("summary", ""))
    # escaping can lengthen the text (& becomes &amp;), so shorten the source until the escaped form fits
    keep = room
    while True:
        summary = html.escape(_shorten(raw, keep))
        if len(summary) <= room or keep <= 0:
            break
        keep -= max(len(summary) - room, 1)
    if room <= 0:
        summary = ""
    parts = [head, summary, link]
    return "\n\n".join(p for p in parts if p)[:limit]


def whatsapp(news: dict) -> str:
    """WhatsApp text (its own *bold* markup) for a person to post to the channel."""
    title = _clean(news["title"]).replace("*", "")
    parts = [f"*{title}*", _clean(news.get("summary", "")), _tag(news.get("symbol", "")), f"Read more: {news['url']}"]
    return "\n\n".join(p for p in parts if p)


def whatsapp_share_link(message: str) -> str:
    """Opens WhatsApp with the text ready to send. The person chooses the channel or chat."""
    return f"https://wa.me/?text={quote(message)}"
