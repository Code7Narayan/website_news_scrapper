"""
Access classification. Only articles classified `free` keep their body text.
`partial` and `paywalled` articles are reduced to public metadata
(title, summary, image, URL); nothing attempts to obtain the rest.
"""

import re
from dataclasses import dataclass

from app.ai import prompts
from app.automation.ai import ask_json
from app.automation.extract import Article

FREE, PARTIAL, PAYWALLED = "free", "partial", "paywalled"

_STRONG_PHRASES = re.compile(
    r"(subscribe (now )?to (continue|read|unlock)|to continue reading|unlock this (article|story)|"
    r"this is a (premium|subscriber[- ]only|exclusive) (article|story|content)|"
    r"already a (paid )?subscriber\?|available (only )?to (our )?subscribers|"
    r"you('ve| have) reached your (free )?(article )?limit|sign up for a subscription to read|"
    r"premium story|read this (article|story) with a subscription)",
    re.IGNORECASE,
)

@dataclass
class Verdict:
    access: str
    reason: str
    method: str   # metadata | rules | ai


def classify(article: Article, use_ai: bool = True) -> Verdict:
    if article.accessible_flag is False:
        return Verdict(PAYWALLED, "publisher marks article isAccessibleForFree=false", "metadata")
    if article.content_tier == "locked":
        return Verdict(PAYWALLED, "publisher content tier is locked", "metadata")
    if article.content_tier == "metered":
        return Verdict(PARTIAL, "publisher content tier is metered", "metadata")

    text = article.text or ""
    phrase = _STRONG_PHRASES.search(text)
    suspicious_url = re.search(r"/(premium|prime|pro-exclusive|subscriber-only)(/|-)", article.url, re.IGNORECASE)

    if phrase and len(text) < 2000:
        return Verdict(PAYWALLED, f"subscription prompt: '{phrase.group(0)}'", "rules")
    if article.accessible_flag is True and not phrase:
        return Verdict(FREE, "publisher marks article free", "metadata")
    if not phrase and not article.markers and not suspicious_url:
        return Verdict(FREE, "no subscription signals", "rules")

    signals = []
    if phrase:
        signals.append(f"phrase '{phrase.group(0)}'")
    if article.markers:
        signals.append("page elements: " + ", ".join(article.markers))
    if suspicious_url:
        signals.append("premium-style URL")
    described = "; ".join(signals)

    if use_ai:
        answer = ask_json(prompts.PAYWALL_SYSTEM, prompts.paywall_user(article.title, described, text))
        access = str((answer or {}).get("access", "")).lower()
        if access in (FREE, PARTIAL, PAYWALLED):
            return Verdict(access, f"AI classification ({described})", "ai")

    # Unresolved: wall-like page elements on a long, prompt-free article are normal
    # on free sites (hidden templates); otherwise stay conservative.
    if not phrase and not suspicious_url and len(text) >= 2500:
        return Verdict(FREE, f"long visible article despite {described}", "rules")
    return Verdict(PARTIAL, f"uncertain access ({described})", "rules")
