"""
Meaning-based comparison of news summaries.

Embeddings come from the AI provider that is already configured (Gemini or
OpenAI; Groq has none, in which case the comparison falls back to word and fact
overlap plus the AI referee). Vectors are kept in memory only: nothing is
stored in the database.
"""

import hashlib
import math
import time
from array import array
from typing import Optional

from app.services.settings_service import settings_service
from app.utils.logger import get_logger

logger = get_logger(__name__)

_DEFAULT_MODELS = {"gemini": "gemini-embedding-001", "openai": "text-embedding-3-small"}
_DIMENSIONS = {"gemini": 768}              # smaller vectors: same quality for short texts, 4x faster
_BATCH = 64
_MAX_CACHE = 4000
_RETRY_AFTER = 600                         # seconds before trying again after a failure
_RETRY_AFTER_LIMIT = 60                     # ... after a rate limit, which clears quickly

_cache: dict[str, array] = {}
_unavailable_until = 0.0
_last_error = ""
_last_call = {"texts": 0, "requests": 0}


def model_for(provider: str) -> Optional[str]:
    custom = (settings_service.get("embedding_model") or "").strip() if settings_service else ""
    return custom or _DEFAULT_MODELS.get(provider)


def _key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()


def _unit(vector) -> array:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return array("f", (v / norm for v in vector))


def cosine(a: array, b: array) -> float:
    return sum(x * y for x, y in zip(a, b))


def status() -> dict:
    return {"cached": len(_cache), "error": _last_error, "paused": _unavailable_until > time.time()}


def embed(texts: list[str]) -> Optional[list[array]]:
    """Unit vectors for `texts` (same order), or None when the provider cannot embed."""
    global _unavailable_until, _last_error
    if not texts:
        return []
    if _unavailable_until > time.time():
        return None
    from app.ai.provider import build_ai_client, get_active_provider, sanitize_error
    provider = get_active_provider()
    model = model_for(provider)
    if not model:
        return None
    keys = [_key(f"{model}|{t}") for t in texts]
    missing = [(k, t) for k, t in dict.fromkeys(zip(keys, texts)) if k not in _cache]
    if missing:
        client = build_ai_client(provider)
        if client is None:
            return None
        try:
            for start in range(0, len(missing), _BATCH):
                chunk = missing[start:start + _BATCH]
                options = {"model": model, "input": [t[:2000] for _, t in chunk]}
                if provider in _DIMENSIONS:
                    options["dimensions"] = _DIMENSIONS[provider]
                response = client.embeddings.create(**options)
                _last_call["requests"] += 1
                data = list(response.data)
                if all(getattr(d, "index", None) is not None for d in data):    # Gemini leaves the index empty
                    data.sort(key=lambda d: d.index)
                if len(data) != len(chunk):
                    raise ValueError(f"expected {len(chunk)} vectors, got {len(data)}")
                for (key, _), item in zip(chunk, data):
                    _cache[key] = _unit(item.embedding)
            _last_call["texts"] += len(missing)
            _last_error = ""
        except Exception as exc:
            _last_error = sanitize_error(exc)[:300]
            _unavailable_until = time.time() + (_RETRY_AFTER_LIMIT if "429" in _last_error or "quota" in _last_error.lower() else _RETRY_AFTER)
            logger.warning(f"Embeddings unavailable ({provider}/{model}), using word and fact overlap: {_last_error}")
            return None
        if len(_cache) > _MAX_CACHE:
            for stale in list(_cache)[: len(_cache) - _MAX_CACHE]:
                _cache.pop(stale, None)
    return [_cache[k] for k in keys]


def nearest(query: str, candidates: list[str], top: int = 3) -> Optional[list[tuple[float, int]]]:
    """(cosine, index into `candidates`) of the closest texts, best first; None without embeddings."""
    if not query.strip() or not candidates:
        return []
    vectors = embed([query] + candidates)
    if vectors is None:
        return None
    scored = sorted(((cosine(vectors[0], v), i) for i, v in enumerate(vectors[1:])), reverse=True)
    return scored[:top]
