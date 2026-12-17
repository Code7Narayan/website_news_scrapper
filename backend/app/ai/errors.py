"""
Turns a raw provider error into something an operator can act on.

`blocking` errors will fail for every article until someone fixes the account,
so the workflow stops writing instead of using up each article's retries.
"""

import re
from typing import Optional

_CONSOLE = {"groq": "console.groq.com/keys", "gemini": "aistudio.google.com/apikey", "openai": "platform.openai.com/api-keys"}
_NAMES = {"groq": "Groq", "gemini": "Google Gemini", "openai": "OpenAI"}

# (code, pattern, title, what to do, blocking) — first match wins
_RULES = (
    ("key_expired", r"expired_api_key|api key (has )?expired", "{name} API key has expired",
     "Create a new key at {console}, paste it in Settings → AI configuration, save, then press Test connection.", True),
    ("no_key", r"no api key configured|api_key client option must be set|missing.{0,20}api key", "No {name} API key",
     "Create a key at {console} and paste it in Settings → AI configuration.", True),
    ("key_invalid", r"invalid_api_key|invalid api key|incorrect api key|api_key_invalid|api key not valid|error code: 401|unauthorized",
     "{name} rejected the API key",
     "Check the key was copied completely, or create a new one at {console}. Then save it and press Test connection.", True),
    ("quota", r"insufficient_quota|exceeded your current quota|billing|resource_exhausted|quota", "{name} quota is used up",
     "Check the plan and billing of your {name} account, or switch provider in Settings.", True),
    ("rate_limit", r"rate.?limit|error code: 429|too many requests", "{name} rate limit reached",
     "Waiting is enough: the next run continues. To avoid it, publish fewer articles per run.", True),
    ("model", r"model_not_found|decommissioned|unexpected model name|invalid model|(model|models/)[^.]{0,80}(not found|does not exist|not supported)|error code: 404",
     "{name} does not offer this model",
     "Change the model name in Settings → AI configuration, save, then press Test connection.", True),
    ("restricted", r"organization.{0,20}restricted|permission_denied|error code: 403", "{name} refused this account",
     "The key's account is restricted or lacks access to the model. Check it at {console}.", True),
    ("network", r"connection error|connecterror|timed? ?out|timeout|getaddrinfo|name resolution", "Cannot reach {name}",
     "Check this server's internet connection. The article will be retried automatically.", False),
    ("server", r"error code: 5\d\d|overloaded|service unavailable|internal error", "{name} is temporarily unavailable",
     "Nothing to change: the article will be retried automatically.", False),
)


def explain(message: str, provider: str = "groq") -> Optional[dict]:
    """None when the text is not a provider/account problem (e.g. a quality check)."""
    text = (message or "").lower()
    if not text:
        return None
    values = {"name": _NAMES.get(provider, provider.title()), "console": _CONSOLE.get(provider, "the provider's website")}
    for code, pattern, title, fix, blocking in _RULES:
        if re.search(pattern, text):
            return {"code": code, "title": title.format(**values), "fix": fix.format(**values),
                    "blocking": blocking, "provider": provider, "detail": message[:600]}
    return None
