"""Small JSON-answer AI calls through the existing provider abstraction."""

import base64
import json
from typing import Optional

from app.ai.provider import build_ai_client, chat_completion, get_provider_model, sanitize_error
from app.utils.logger import get_logger

logger = get_logger(__name__)


def ask_json(system: str, user: str, max_tokens: int = 600, timeout: int = 25) -> Optional[dict]:
    """Return the parsed JSON object, or None if AI is unavailable or fails."""
    try:
        client = build_ai_client()
        if client is None:
            return None
        response = chat_completion(
            client,
            model=get_provider_model(),
            max_tokens=max_tokens,
            temperature=0.0,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_object"},
            timeout=timeout,
        )
        data = json.loads(response.choices[0].message.content or "")
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.warning(f"Automation AI call failed: {sanitize_error(exc)[:300]}")
        return None


def ask_text(system: str, user: str, max_tokens: int = 300, timeout: int = 25, temperature: float = 0.4,
             image_jpeg: Optional[bytes] = None) -> Optional[str]:
    """Return a plain-text AI completion, or None if AI is unavailable or fails.

    `image_jpeg` is shown to the model with the text. A model that cannot read pictures gets the text alone.
    """
    if image_jpeg:
        content = [{"type": "text", "text": user},
                   {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")}}]
        answer = _complete(system, content, max_tokens, timeout, temperature)
        if answer:
            return answer
    return _complete(system, user, max_tokens, timeout, temperature)


def _complete(system: str, user, max_tokens: int, timeout: int, temperature: float) -> Optional[str]:
    try:
        client = build_ai_client()
        if client is None:
            return None
        response = chat_completion(
            client,
            model=get_provider_model(),
            max_tokens=max_tokens,
            temperature=temperature,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            timeout=timeout,
        )
        text = (response.choices[0].message.content or "").strip().strip('"').strip("'")
        return text or None
    except Exception as exc:
        logger.warning(f"Automation AI text call failed: {sanitize_error(exc)[:300]}")
        return None
