"""
News automation settings. Everything lives in the existing `scraper_settings`
key/value table (through settings_service) with the code defaults below, so no
schema change or seeding step is needed.
"""

import os
import re
from typing import Optional
from urllib.parse import urlsplit

from app.services.settings_service import settings_service

# key: (default, type, bounds or allowed values, label)
SETTINGS: dict[str, tuple] = {
    "wf1_enabled": ("false", "bool", None, "Scheduler running"),
    "wf1_interval_minutes": ("15", "int", (1, 1440), "Default check interval for websites (minutes)"),
    "wf1_approval_mode": ("auto", "choice", ("auto",), "Approval mode"),
    "wf1_filter_opinion": ("true", "bool", None, "Skip opinion and personal analysis"),
    "wf1_ai_opinion_check": ("true", "bool", None, "AI check for unclear opinion pieces"),
    "wf1_skip_phrases": ("breaking news, top news, top stories, top headlines, live updates, live blog, market live, "
                         "highlights, stocks to watch, stocks in news, top gainers, top losers, top 10, top 5, "
                         "market wrap, closing bell, opening bell, trade setup, stocks to buy, buy or sell, "
                         "technical picks, horoscope, webinar, sponsored, in pictures, watch video",
                         "text", None, "Do not collect headlines containing"),
    "wf1_max_age_hours": ("24", "int", (1, 168), "Ignore news older than (hours)"),
    "wf1_max_links_per_source": ("15", "int", (1, 50), "Links checked per source"),
    "wf1_max_new_per_source": ("3", "int", (1, 25), "New articles per source per run"),
    "wf1_max_process_per_run": ("5", "int", (1, 50), "Articles published per run"),
    "wf1_request_delay_seconds": ("2", "int", (0, 60), "Delay between requests to one site (s)"),
    "wf1_browser_mode": ("auto", "choice", ("auto", "never", "always"), "Browser rendering"),
    "wf1_browser_channel": ("", "choice", ("", "chromium", "chrome", "msedge"), "Browser"),
    "wf1_ai_paywall_check": ("true", "bool", None, "AI check for unclear paywalls"),
    # a 250-word article cannot be written accurately from much less than this
    "wf1_min_source_chars": ("1500", "int", (300, 10000), "Minimum accessible article length (characters)"),
    "wf1_similarity_threshold": ("60", "int", (30, 100), "Duplicate similarity threshold (%)"),
    "wf1_semantic_duplicates": ("true", "bool", None, "Compare summaries by meaning (embeddings)"),
    "wf1_summary_similarity": ("88", "int", (60, 99), "Summaries this similar in meaning are the same news (%)"),
    "target_sitemap_url": ("", "url", None, "Website sitemap URL"),
    "wf1_min_publish_score": ("60", "int", (0, 100), "Minimum score to publish"),
    "wf1_publish_status": ("published", "choice", ("published", "draft"), "Website status after upload"),
    "wf1_max_copy_overlap": ("12", "int", (0, 100), "Maximum copied wording (%)"),
    "wf1_ai_entity_check": ("true", "bool", None, "Use the AI's stock and sector answer"),
    "wf1_show_related_stocks": ("true", "bool", None, "List all related stocks under the article"),
    "wf1_image_provider": ("card", "choice", ("card", "cloudflare", "huggingface", "pexels", "openai", "gemini"), "Image generator"),
    "wf1_image_api_key": ("", "secret", None, "Image service key or token"),
    "wf1_cloudflare_account_id": ("", "str", None, "Cloudflare account ID (Cloudflare option only)"),
    "wf1_image_model": ("", "str", None, "Image model"),
    "wf1_image_dir": ("", "str", None, "Image folder on this server"),
    "wf1_image_public_prefix": ("", "str", None, "Public path or URL of that folder"),
    "wf1_max_attempts": ("3", "int", (1, 10), "Attempts before giving up"),
    "wf1_pending_expiry_hours": ("48", "int", (1, 720), "Expire unapproved items after (hours)"),
    "wf1_text_retention_days": ("14", "int", (1, 365), "Keep extracted source text (days)"),
    "wf1_bs_scraper_enabled": ("true", "bool", None, "Business Standard Node.js scraper"),
    "wf1_mc_scraper_enabled": ("true", "bool", None, "Moneycontrol Node.js scraper"),
    "wf1_node_scraper_max_articles": ("10", "int", (1, 50), "Node.js scraper max articles per execution"),
    "wf1_node_scraper_nav_timeout_ms": ("30000", "int", (5000, 120000), "Node.js scraper navigation timeout (ms)"),
    "wf1_node_scraper_extract_timeout_ms": ("20000", "int", (5000, 120000), "Node.js scraper extraction timeout (ms)"),
    "wf1_node_scraper_retry_count": ("2", "int", (0, 5), "Node.js scraper retry count"),
    "wf1_node_scraper_browser_mode": ("headless", "choice", ("headless", "headed"), "Node.js scraper browser mode"),
}


def get_str(key: str) -> str:
    if key == "wf1_approval_mode":
        return "auto"
    default = SETTINGS[key][0]
    value = settings_service.get(key)
    if value is None or str(value).strip() == "":
        if key == "target_sitemap_url" and os.getenv("TARGET_SITEMAP_URL"):
            return os.getenv("TARGET_SITEMAP_URL", "").strip()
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


def snapshot() -> dict:
    """Current values. Secrets are never returned; the schema says whether one is saved."""
    return {key: ("" if SETTINGS[key][1] == "secret" else get_str(key)) for key in SETTINGS}


def schema() -> list[dict]:
    return [
        {"key": key, "default": default, "type": kind, "options": rule, "label": label,
         **({"is_set": bool(get_str(key))} if kind == "secret" else {})}
        for key, (default, kind, rule, label) in SETTINGS.items()
    ]


def validate(updates: dict) -> dict[str, str]:
    """Validate a settings update. Raises ValueError with a readable message."""
    clean: dict[str, str] = {}
    for key, raw in updates.items():
        if key not in SETTINGS:
            raise ValueError(f"Unknown setting: {key}")
        _, kind, rule, label = SETTINGS[key]
        value = str(raw if raw is not None else "").strip()
        if len(value) > (3000 if kind == "text" else 500):
            raise ValueError(f"{label}: value is too long")
        if kind == "bool":
            value = value.lower()
            if value not in ("true", "false"):
                raise ValueError(f"{label}: must be true or false")
        elif kind == "int":
            if not value.isdigit() or not rule[0] <= int(value) <= rule[1]:
                raise ValueError(f"{label}: enter a number from {rule[0]} to {rule[1]}")
        elif kind == "choice":
            if value not in rule:
                raise ValueError(f"{label}: must be one of {', '.join(v or '(default)' for v in rule)}")
        elif kind == "url" and value:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"{label}: enter a full http(s) URL")
        if key == "wf1_cloudflare_account_id" and value and not re.fullmatch(r"[0-9a-fA-F]{32}", value):
            raise ValueError(f"{label}: this is the 32-character code shown on dash.cloudflare.com (Workers AI page), not your email address or name")
        if key == "wf1_image_public_prefix" and value and any(c in value for c in " \"'<>"):
            raise ValueError(f"{label}: must not contain spaces or quotes")
        clean[key] = value
    return clean


def save(updates: dict, user_id: Optional[int] = None) -> dict[str, str]:
    clean = validate(updates)
    if clean and not settings_service.set_bulk(clean, updated_by=user_id):
        raise RuntimeError("Failed to save settings")
    return clean
