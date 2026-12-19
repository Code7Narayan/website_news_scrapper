"""
Settings for the independent WhatsApp Channel Automation module.
Stored under `wa_*` keys in `scraper_settings` via `settings_service`.
"""

from typing import Optional
from urllib.parse import urlsplit

from app.services.settings_service import settings_service

SETTINGS: dict[str, tuple] = {
    "wa_enabled": ("false", "bool", None, "Enable automatic WhatsApp publishing"),
    "wa_channel_id": ("", "str", None, "Selected WhatsApp Channel ID"),
    "wa_channel_name": ("", "str", None, "Selected WhatsApp Channel Name"),
    "wa_rating": ("B", "multi_choice", ("A", "B", "C", "D"), "News ratings to publish"),
    "wa_interval_minutes": ("10", "int", (1, 1440), "Check interval (minutes)"),
    "wa_max_per_run": ("3", "int", (1, 20), "Max articles per run"),
    "wa_delay_seconds": ("5", "int", (2, 60), "Delay between posts (seconds)"),
    "wa_send_image": ("true", "bool", None, "Include featured image when available"),
    "wa_max_retries": ("3", "int", (0, 10), "Max retries on failure"),
    "wa_retry_minutes": ("10", "int", (1, 1440), "Base retry wait (minutes)"),
    "wa_max_age_hours": ("0", "int", (0, 8760), "Max article age in hours (0 = any age)"),
    "wa_site_url": ("https://trackmystocks.in", "url", None, "Website base URL"),
    "wa_article_path": ("/news/{slug}", "path", None, "Article URL pattern"),
    "wa_skip_default_image": ("true", "bool", None, "Skip default placeholder image"),
}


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


def get_ratings(value: Optional[str] = None) -> list[str]:
    """Return selected ratings; supports legacy single values and the old ALL option."""
    raw = (value if value is not None else get_str("wa_rating")).strip().upper()
    if raw == "ALL":
        return ["A", "B", "C", "D"]
    selected = {part.strip() for part in raw.split(",") if part.strip()}
    return [rating for rating in ("A", "B", "C", "D") if rating in selected] or ["B"]


def snapshot() -> dict:
    return {key: get_str(key) for key in SETTINGS}


def validate(updates: dict) -> dict[str, str]:
    clean: dict[str, str] = {}
    for key, raw in updates.items():
        if key not in SETTINGS:
            raise ValueError(f"Unknown setting: {key}")
        _, kind, bounds, label = SETTINGS[key]
        value = str(raw if raw is not None else "").strip()
        if len(value) > 500:
            raise ValueError(f"{label}: value is too long")
        if kind == "bool":
            value = value.lower()
            if value not in ("true", "false"):
                raise ValueError(f"{label}: must be true or false")
        elif kind == "int":
            if not value.isdigit() or not (bounds[0] <= int(value) <= bounds[1]):
                raise ValueError(f"{label}: enter a number from {bounds[0]} to {bounds[1]}")
        elif kind == "choice":
            value = value.upper()
            if value not in bounds:
                raise ValueError(f"{label}: must be one of {', '.join(bounds)}")
        elif kind == "multi_choice":
            value = value.upper()
            if value == "ALL":
                value = ",".join(bounds)
            selected = [part.strip() for part in value.split(",") if part.strip()]
            if not selected or any(part not in bounds for part in selected):
                raise ValueError(f"{label}: select one or more of {', '.join(bounds)}")
            value = ",".join(option for option in bounds if option in set(selected))
        elif kind == "url" and value:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"{label}: enter a valid http(s) URL")
        elif kind == "path":
            if not value.startswith("/") or "{slug}" not in value:
                raise ValueError(f"{label}: must start with / and contain {{slug}}")
        if key == "wa_channel_id" and value and not value.endswith("@newsletter"):
            raise ValueError("Channel ID must be a valid WhatsApp Channel (@newsletter), not a chat or group.")
        if key == "wa_site_url":
            value = value.rstrip("/")
        clean[key] = value
    return clean


def save(updates: dict, user_id: Optional[int] = None) -> dict[str, str]:
    clean = validate(updates)
    if clean and not settings_service.set_bulk(clean, updated_by=user_id):
        raise RuntimeError("Failed to save WhatsApp automation settings")
    return clean
