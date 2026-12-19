"""
Settings of the News Distribution Bot. All keys start with `dist_` and live in the existing `scraper_settings`
table through `settings_service` (the Telegram token is encrypted there automatically). Nothing here reads or
changes the scraper's own settings.
"""

import re
from typing import Optional
from urllib.parse import urlsplit

from app.services.settings_service import settings_service

# key: (default, type, bounds or allowed values, label)
SETTINGS: dict[str, tuple] = {
    "dist_running": ("false", "bool", None, "Bot started"),
    "dist_auto_publish": ("false", "bool", None, "Publish automatically"),
    "dist_paused": ("false", "bool", None, "Paused"),
    "dist_interval_minutes": ("10", "int", (1, 1440), "Run every (minutes)"),
    "dist_max_per_run": ("3", "int", (1, 50), "Most news per run"),
    "dist_window_start": ("", "time", None, "Publish only from (time, optional)"),
    "dist_window_end": ("", "time", None, "Publish only until (time, optional)"),
    "dist_telegram_enabled": ("true", "bool", None, "Publish to Telegram"),
    "dist_whatsapp_enabled": ("true", "bool", None, "Prepare WhatsApp posts"),
    "dist_telegram_bot_token": ("", "secret", None, "Telegram bot token"),
    "dist_telegram_chat_id": ("", "str", None, "Telegram channel (@name or numeric id)"),
    "dist_telegram_send_image": ("true", "bool", None, "Send the news image"),
    "dist_whatsapp_channel_link": ("", "url", None, "WhatsApp channel link"),
    "dist_site_url": ("https://trackmystocks.in", "url", None, "Website address"),
    "dist_article_path": ("/news/{slug}", "path", None, "Article address pattern"),
    "dist_rating": ("B", "multi_choice", ("A", "B", "C", "D"), "News ratings to publish"),
    "dist_max_age_hours": ("24", "int", (1, 720), "Post automatically only news newer than (hours)"),
    "dist_max_retries": ("3", "int", (0, 10), "Retries after a temporary failure"),
    "dist_retry_minutes": ("10", "int", (1, 1440), "Wait before a retry (minutes, grows each time)"),
    "dist_delay_seconds": ("3", "int", (0, 60), "Pause between posts (seconds)"),
    "dist_skip_default_image": ("true", "bool", None, "Do not send the website's placeholder image"),
}

PLATFORMS = ("telegram", "whatsapp")
_CHAT = re.compile(r"^(@[A-Za-z][A-Za-z0-9_]{3,}|-?\d{5,20})$")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def get_str(key: str) -> str:
    default = SETTINGS[key][0]
    value = settings_service.get(key)
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip()


def get_int(key: str) -> int:
    default, _, bounds, _ = SETTINGS[key]
    try:
        value = int(get_str(key))
    except ValueError:
        value = int(default)
    return max(bounds[0], min(bounds[1], value)) if bounds else value


def get_bool(key: str) -> bool:
    return get_str(key).lower() in ("true", "1", "yes", "on")


def get_ratings(key: str = "dist_rating") -> list[str]:
    """Return selected ratings in A/B/C/D order; legacy single-rating values remain valid."""
    _, _, options, _ = SETTINGS[key]
    raw = get_str(key).upper()
    selected = set(options) if raw == "ALL" else {part.strip() for part in raw.split(",") if part.strip()}
    return [rating for rating in options if rating in selected] or [SETTINGS[key][0]]


def enabled_platforms() -> list[str]:
    return [p for p in PLATFORMS if get_bool(f"dist_{p}_enabled")]


def snapshot() -> dict:
    """Current values. The token is never returned; the schema says whether one is saved."""
    return {key: ("" if SETTINGS[key][1] == "secret" else get_str(key)) for key in SETTINGS}


def schema() -> list[dict]:
    return [{"key": key, "default": default, "type": kind, "options": rule, "label": label,
             **({"is_set": bool(get_str(key))} if kind == "secret" else {})}
            for key, (default, kind, rule, label) in SETTINGS.items()]


def validate(updates: dict) -> dict[str, str]:
    """Validate a settings update. Raises ValueError with a readable message."""
    clean: dict[str, str] = {}
    for key, raw in updates.items():
        if key not in SETTINGS:
            raise ValueError(f"Unknown setting: {key}")
        _, kind, rule, label = SETTINGS[key]
        value = str(raw if raw is not None else "").strip()
        if len(value) > 500:
            raise ValueError(f"{label}: value is too long")
        if kind == "secret" and not value:
            continue                                   # an empty secret means "keep the saved one"
        if kind == "bool":
            value = value.lower()
            if value not in ("true", "false"):
                raise ValueError(f"{label}: must be true or false")
        elif kind == "int":
            if not value.isdigit() or not rule[0] <= int(value) <= rule[1]:
                raise ValueError(f"{label}: enter a number from {rule[0]} to {rule[1]}")
        elif kind == "choice" and value not in rule:
            raise ValueError(f"{label}: must be one of {', '.join(rule)}")
        elif kind == "multi_choice":
            selected = [part.strip().upper() for part in value.split(",") if part.strip()]
            if not selected or any(part not in rule for part in selected):
                raise ValueError(f"{label}: select one or more of {', '.join(rule)}")
            value = ",".join(option for option in rule if option in set(selected))
        elif kind == "time" and value and not _TIME.match(value):
            raise ValueError(f"{label}: use 24-hour HH:MM, for example 09:30")
        elif kind == "url" and value:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"{label}: enter a full http(s) address")
        elif kind == "path":
            if not value.startswith("/") or "{slug}" not in value:
                raise ValueError(f"{label}: must start with / and contain {{slug}}, for example /news/{{slug}}")
        if key == "dist_telegram_chat_id" and value and not _CHAT.match(value):
            raise ValueError(f"{label}: use @channelname or the numeric id (for example -1001234567890)")
        if key == "dist_telegram_bot_token" and not re.match(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$", value):
            raise ValueError(f"{label}: this does not look like a Telegram bot token (it looks like 123456789:AA… and comes from @BotFather)")
        if key == "dist_site_url":
            value = value.rstrip("/")
        clean[key] = value
    return clean


def save(updates: dict, user_id: Optional[int] = None) -> dict[str, str]:
    clean = validate(updates)
    if clean and not settings_service.set_bulk(clean, updated_by=user_id):
        raise RuntimeError("Failed to save settings")
    return clean


def telegram_token() -> str:
    return get_str("dist_telegram_bot_token")
