"""
HTTP client and optional local process manager for the self-hosted Node.js whatsapp-service.
"""

import os
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

import requests

from app.utils.logger import get_logger

logger = get_logger(__name__)

_SERVICE_DIR = Path(__file__).resolve().parents[3] / "whatsapp-service"
_LOG_FILE = Path(__file__).resolve().parents[1] / "logs" / "whatsapp_service.log"
_SECRET_FILE = _SERVICE_DIR / ".wa_secret"
_PORT = int(os.environ.get("WA_SERVICE_PORT", "3100"))
_HOST = os.environ.get("WA_SERVICE_HOST", "127.0.0.1")
_BASE_URL = os.environ.get("WA_SERVICE_URL", f"http://{_HOST}:{_PORT}").rstrip("/")


def _load_or_create_secret() -> str:
    env_secret = os.environ.get("WA_SERVICE_SECRET")
    if env_secret:
        return env_secret
    try:
        if _SECRET_FILE.exists():
            saved = _SECRET_FILE.read_text(encoding="utf-8").strip()
            if saved:
                return saved
        _SERVICE_DIR.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(24)
        _SECRET_FILE.write_text(generated, encoding="utf-8")
        return generated
    except Exception:
        return secrets.token_hex(24)


_SECRET = _load_or_create_secret()

_proc_lock = threading.Lock()
_proc: Optional[subprocess.Popen] = None


class WhatsAppServiceError(Exception):
    """Readable error from the WhatsApp Node.js service."""


def _headers() -> dict[str, str]:
    return {"X-Internal-Secret": _SECRET, "Content-Type": "application/json"}


def is_service_alive() -> bool:
    try:
        r = requests.get(f"{_BASE_URL}/health", timeout=2)
        return r.status_code == 200 and bool(r.json().get("ok"))
    except Exception:
        return False


def start_service() -> bool:
    """Start the local Node.js whatsapp-service subprocess if not already running."""
    global _proc
    if is_service_alive():
        return True
    if os.environ.get("WA_AUTO_START_SERVICE", "true").lower() in ("false", "0", "no"):
        return False

    with _proc_lock:
        if _proc and _proc.poll() is None:
            return True
        if not (_SERVICE_DIR / "server.js").exists() or not (_SERVICE_DIR / "node_modules").exists():
            logger.warning("WhatsApp Node.js service or node_modules not found at %s", _SERVICE_DIR)
            return False
        node_bin = shutil.which("node")
        if not node_bin:
            logger.warning("Node.js binary not found on PATH; cannot auto-start whatsapp-service")
            return False

        env = os.environ.copy()
        env["WA_SERVICE_PORT"] = str(_PORT)
        env["WA_SERVICE_HOST"] = _HOST
        env["WA_SERVICE_SECRET"] = _SECRET

        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(_LOG_FILE, "a", encoding="utf-8")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        _proc = subprocess.Popen(
            [node_bin, "server.js"],
            cwd=str(_SERVICE_DIR),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        log_handle.close()
        for _ in range(15):
            if is_service_alive():
                logger.info("WhatsApp Node.js service started on %s", _BASE_URL)
                return True
            time.sleep(0.25)
        logger.warning("WhatsApp Node.js service did not respond to /health in time")
        return False


def stop_service() -> None:
    global _proc
    with _proc_lock:
        if _proc and _proc.poll() is None:
            try:
                _proc.terminate()
                _proc.wait(timeout=5)
            except Exception:
                try:
                    _proc.kill()
                except Exception:
                    pass
        _proc = None


def _request(method: str, path: str, json_body: Optional[dict] = None, timeout: int = 20) -> dict:
    start_service()
    url = f"{_BASE_URL}{path}"
    try:
        resp = requests.request(method, url, headers=_headers(), json=json_body, timeout=timeout)
    except requests.RequestException as exc:
        raise WhatsAppServiceError(f"WhatsApp service unreachable at {_BASE_URL}: {exc}") from exc

    try:
        data = resp.json()
    except ValueError:
        data = {"error": resp.text[:300]}

    if resp.status_code >= 400:
        raise WhatsAppServiceError(data.get("error") or f"WhatsApp service error ({resp.status_code})")
    return data


def get_status() -> dict:
    try:
        data = _request("GET", "/status", timeout=5)
        data["service_online"] = True
        return data
    except WhatsAppServiceError as exc:
        return {
            "service_online": False,
            "status": "service_offline",
            "connected": False,
            "phone": None,
            "pushname": None,
            "qr_data_url": None,
            "qr_updated_at": None,
            "last_error": str(exc),
            "session_exists": (_SERVICE_DIR / ".wwebjs_auth").exists(),
            "library": "whatsapp-web.js",
        }


def connect() -> dict:
    return _request("POST", "/connect", timeout=15)


def disconnect(clear_session: bool = False) -> dict:
    return _request("POST", "/disconnect", {"clear_session": clear_session, "logout": clear_session}, timeout=15)


def reconnect() -> dict:
    return _request("POST", "/reconnect", timeout=15)


def get_channels() -> list[dict]:
    data = _request("GET", "/channels", timeout=25)
    return data.get("channels") or []


def publish(
    channel_id: str,
    text: str,
    image_url: str = "",
    fallback_to_text: bool = True,
    image_base64: str = "",
    image_mime: str = "",
    image_filename: str = "",
) -> dict:
    if not channel_id or not channel_id.endswith("@newsletter"):
        raise WhatsAppServiceError("Destination must be a WhatsApp Channel (@newsletter).")
    return _request(
        "POST",
        "/publish",
        {
            "channel_id": channel_id,
            "text": text,
            "image_url": image_url or "",
            "image_base64": image_base64 or "",
            "image_mime": image_mime or "",
            "image_filename": image_filename or "",
            "fallback_to_text": fallback_to_text,
        },
        timeout=60,
    )
