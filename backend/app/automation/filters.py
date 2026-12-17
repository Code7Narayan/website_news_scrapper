"""
Headlines that are not collected: rolling coverage, listicles, trading tips and
promotions. The phrases are editable in Settings, one per line or comma separated.
"""

import re
from typing import Optional
from urllib.parse import urlsplit

from app.automation import config

# page types that are never a single authentic news story, whatever the headline says
_URL = re.compile(r"/(live-?blog|liveblog|live-updates|videos?|slideshow|web-?stories|sponsored|brand-?connect|ms)(/|-|$)",
                  re.IGNORECASE)


def phrases() -> list[str]:
    raw = config.get_str("wf1_skip_phrases")
    return [p.strip().lower() for p in re.split(r"[,\n]", raw) if p.strip()]


def skip_reason(title: str, url: str = "", words: Optional[list] = None) -> Optional[str]:
    """Why this story must not be collected, or None."""
    path = urlsplit(url).path if url else ""
    if config.get_bool("wf1_filter_opinion"):
        from app.automation.quality import url_signal
        segment = url_signal(url)
        if segment:
            return f"opinion section (/{segment}/)"
    match = _URL.search(path)
    if match:
        return f"{match.group(1).lower()} page"
    # the address often says what a short link title leaves out
    slug = re.sub(r"[-_/.]+", " ", path.lower())
    haystack = f"{(title or '').lower()} | {slug}"
    for phrase in phrases() if words is None else words:
        if re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", haystack):
            return f"'{phrase}'"
    return None
