"""
WhatsApp: assisted posting.

Meta provides no official API for posting to a WhatsApp Channel (the WhatsApp Business Platform sends messages to
individual opted-in phone numbers, and the only Channels API is read-only for researchers). Unofficial automation
risks the account, so the bot does NOT automate Channel posting. Instead it prepares each post (text, image, link),
keeps it in a WhatsApp queue, and a person sends it from the WhatsApp app with one click (Copy, or Open WhatsApp
with the text ready) and then marks it as posted. Status and history are tracked separately from Telegram.
"""

import re
from typing import Optional

from app.distribution import config, formatter

NOTE = ("WhatsApp has no official API for posting to Channels, so posts are prepared here for you to send "
        "from the WhatsApp app, then marked as posted.")
_CHANNEL = re.compile(r"^https://(www\.)?whatsapp\.com/channel/[A-Za-z0-9_-]{10,}/?$")


def pack(news: dict) -> dict:
    """Everything needed to post this news by hand."""
    message = formatter.whatsapp(news)
    return {"text": message, "share_link": formatter.whatsapp_share_link(message), "image_url": news.get("image_url", ""),
            "channel_link": config.get_str("dist_whatsapp_channel_link")}


def check() -> dict:
    link = config.get_str("dist_whatsapp_channel_link")
    problem: Optional[str] = None
    if link and not _CHANNEL.match(link):
        problem = "The channel link should look like https://whatsapp.com/channel/XXXXXXXXXXXX"
    return {"mode": "assisted", "channel_link": link, "valid_link": bool(link) and problem is None, "problem": problem, "note": NOTE}
