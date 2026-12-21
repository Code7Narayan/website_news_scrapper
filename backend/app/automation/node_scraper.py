"""
HTTP client and optional local process manager for the dedicated Node.js
Playwright scraping service (Business Standard and Moneycontrol only).
"""

import os
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import requests

from app.automation import config, paywall, sources
from app.automation.extract import Article, Link, parse_date
from app.automation.net import FetchError
from app.utils.logger import get_logger

logger = get_logger(__name__)

_SERVICE_DIR = Path(__file__).resolve().parents[3] / "scraper-service"
_LOG_FILE = Path(__file__).resolve().parents[1] / "logs" / "scraper_service.log"
_SECRET_FILE = _SERVICE_DIR / ".scraper_secret"
_PORT = int(os.environ.get("SCRAPER_SERVICE_PORT", "3200"))
_HOST = os.environ.get("SCRAPER_SERVICE_HOST", "127.0.0.1")
_BASE_URL = os.environ.get("SCRAPER_SERVICE_URL", f"http://{_HOST}:{_PORT}").rstrip("/")


def _load_or_create_secret() -> str:
    env_secret = os.environ.get("SCRAPER_SERVICE_SECRET")
    if env_secret:
        return env_secret.strip()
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


def _headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if _SECRET:
        headers["X-Internal-Secret"] = _SECRET
    return headers


def publisher_for(source: sources.Source) -> Optional[str]:
    """Return 'business-standard' or 'moneycontrol' if source belongs to one of them, else None."""
    host = (urlsplit(source.url).hostname or "").lower()
    if host == "business-standard.com" or host.endswith(".business-standard.com"):
        return "business-standard"
    if host == "moneycontrol.com" or host.endswith(".moneycontrol.com"):
        return "moneycontrol"
    return None


def is_node_scraper_source(source: sources.Source) -> bool:
    """Return True if this source should be handled by the dedicated Node.js scraper service."""
    pub = publisher_for(source)
    if pub == "business-standard":
        return config.get_bool("wf1_bs_scraper_enabled")
    if pub == "moneycontrol":
        return config.get_bool("wf1_mc_scraper_enabled")
    return False


def is_service_alive() -> bool:
    try:
        r = requests.get(f"{_BASE_URL}/health", timeout=2)
        return r.status_code == 200 and bool(r.json().get("ok"))
    except Exception:
        return False


def health() -> dict:
    try:
        r = requests.get(f"{_BASE_URL}/health", timeout=3)
        data = r.json()
        return {"ok": r.status_code == 200 and bool(data.get("ok")), "url": _BASE_URL, **data}
    except Exception as exc:
        return {"ok": False, "url": _BASE_URL, "error": str(exc)[:200]}


def _is_remote_service_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return bool(host) and host not in ("127.0.0.1", "localhost", "::1")


def start_service() -> bool:
    """Start the local Node.js scraper-service subprocess if not already running."""
    global _proc
    if is_service_alive():
        return True
    if _is_remote_service_url(_BASE_URL):
        logger.debug("Skipping local scraper-service autostart because SCRAPER_SERVICE_URL=%s is external", _BASE_URL)
        return False
    if os.environ.get("SCRAPER_AUTO_START_SERVICE", "true").lower() in ("false", "0", "no"):
        return False

    with _proc_lock:
        if _proc and _proc.poll() is None:
            return True
        if not (_SERVICE_DIR / "src" / "server.js").exists() or not (_SERVICE_DIR / "node_modules").exists():
            logger.warning("Node.js scraper-service or node_modules not found at %s", _SERVICE_DIR)
            return False
        node_bin = shutil.which("node")
        if not node_bin:
            logger.warning("Node.js binary not found on PATH; cannot auto-start scraper-service")
            return False

        env = os.environ.copy()
        env["SCRAPER_SERVICE_PORT"] = str(_PORT)
        env["SCRAPER_SERVICE_HOST"] = _HOST
        env["SCRAPER_SERVICE_SECRET"] = _SECRET

        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(_LOG_FILE, "a", encoding="utf-8")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        _proc = subprocess.Popen(
            [node_bin, "src/server.js"],
            cwd=str(_SERVICE_DIR),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        log_handle.close()
        for _ in range(20):
            if is_service_alive():
                logger.info(f"Node.js scraper-service started on {_BASE_URL}")
                return True
            time.sleep(0.25)
        logger.warning("Node.js scraper-service did not respond to /health in time")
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


def restart_browser() -> dict:
    if not start_service():
        raise FetchError("Node.js scraper service is unavailable", transient=True)
    try:
        r = requests.post(
            f"{_BASE_URL}/browser/restart",
            headers=_headers(),
            json={"browserMode": config.get_str("wf1_node_scraper_browser_mode")},
            timeout=15,
        )
        return r.json()
    except Exception as exc:
        raise FetchError(f"Failed to restart scraper browser: {exc}", transient=True)


def _runtime_options() -> dict:
    return {
        "maxArticles": config.get_int("wf1_node_scraper_max_articles"),
        "navigationTimeoutMs": config.get_int("wf1_node_scraper_nav_timeout_ms"),
        "extractionTimeoutMs": config.get_int("wf1_node_scraper_extract_timeout_ms"),
        "retryCount": config.get_int("wf1_node_scraper_retry_count"),
        "browserMode": config.get_str("wf1_node_scraper_browser_mode"),
        "minChars": min(300, config.get_int("wf1_min_source_chars")),
    }


def _raise_for_error(data: dict, default_msg: str) -> None:
    status = str(data.get("status") or "").lower()
    error_type = data.get("errorType") or "network_error"
    message = data.get("error") or default_msg
    status_code = data.get("statusCode") or (403 if status == "forbidden" else None)
    blocked = (
        status in ("blocked", "forbidden")
        or status_code in (401, 403, 451)
        or error_type in ("access_denied", "robots_restricted")
    )
    transient = (
        bool(data.get("transient"))
        or status == "timeout"
        or error_type in ("network_error", "timeout", "browser_error")
    )
    label = f"{error_type}:{status_code}" if status_code and error_type else (error_type or status or "error")
    raise FetchError(
        f"[{label}] {message}",
        transient=transient and not blocked,
        blocked=blocked,
        status_code=status_code,
    )


def _post(path: str, payload: dict, timeout_sec: float) -> dict:
    if not is_service_alive() and not start_service():
        raise FetchError("Node.js scraper service is not running", transient=True)
    target_url = f"{_BASE_URL}{path}"
    started = time.monotonic()
    logger.info(
        f"Node scraper request | endpoint={target_url} publisher={payload.get('publisher', '')} "
        f"category={payload.get('categoryId', '')} target={str(payload.get('url', ''))[:200]}"
    )
    try:
        r = requests.post(target_url, headers=_headers(), json=payload, timeout=timeout_sec)
        if r.status_code == 401:
            logger.warning(f"Node scraper response | endpoint={target_url} http_status=401")
            raise FetchError("Unauthorized request to Node.js scraper service", transient=False)
        data = r.json()
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            f"Node scraper response | endpoint={target_url} http_status={r.status_code} "
            f"ok={data.get('ok')} status={data.get('status', '')} "
            f"error_type={data.get('errorType', '')} ms={elapsed_ms}"
        )
    except FetchError:
        raise
    except requests.Timeout as exc:
        logger.warning(f"Node scraper timeout | endpoint={target_url} error={exc}")
        raise FetchError(f"Node.js scraper service timed out: {exc}", transient=True)
    except Exception as exc:
        logger.warning(f"Node scraper request failed | endpoint={target_url} error={exc}")
        raise FetchError(f"Node.js scraper service request failed: {exc}", transient=True)
    return data


def discover(source: sources.Source) -> list[Link]:
    pub = publisher_for(source)
    opts = _runtime_options()
    timeout_sec = max(30.0, (opts["navigationTimeoutMs"] * (opts["retryCount"] + 1)) / 1000.0 + 15.0)
    data = _post(
        "/scrape/discover",
        {
            "publisher": pub,
            "categoryId": source.id,
            "url": source.url,
            **opts,
        },
        timeout_sec=timeout_sec,
    )
    if not data.get("ok"):
        _raise_for_error(data, "no article links found")
    links = [
        Link(
            url=item["url"],
            title=item.get("title", ""),
            summary=item.get("summary", ""),
            image_url=item.get("image_url", ""),
            published=parse_date(item.get("published")),
        )
        for item in data.get("links") or []
        if item.get("url")
    ]
    if not links:
        raise FetchError("no article links found", transient=False)
    return links


def fetch_article(source: sources.Source, link: Link) -> tuple[Article, paywall.Verdict]:
    pub = publisher_for(source)
    opts = _runtime_options()
    timeout_sec = max(30.0, ((opts["navigationTimeoutMs"] + opts["extractionTimeoutMs"]) * (opts["retryCount"] + 1)) / 1000.0 + 15.0)
    data = _post(
        "/scrape/article",
        {
            "publisher": pub,
            "url": link.url,
            **opts,
        },
        timeout_sec=timeout_sec,
    )
    if not data.get("ok"):
        _raise_for_error(data, f"failed to extract article {link.url}")

    raw = data.get("article") or {}
    access_info = raw.get("access") or {}
    access_status = access_info.get("status") or ("partial" if data.get("restricted") else paywall.FREE)
    if access_status not in (paywall.FREE, paywall.PARTIAL, paywall.PAYWALLED):
        access_status = paywall.PARTIAL

    article = Article(
        url=raw.get("url") or link.url,
        title=raw.get("title") or "",
        summary=raw.get("summary") or "",
        text=raw.get("text") or "",
        image_url=raw.get("image_url") or "",
        image_candidates=[u for u in [raw.get("image_url")] if u],
        published=parse_date(raw.get("published")),
        accessible_flag=raw.get("accessible_flag"),
        content_tier=raw.get("content_tier") or "",
        schema_type=raw.get("schema_type") or "",
        section=raw.get("section") or "",
        markers=list(raw.get("markers") or []),
        via=raw.get("via") or "node-playwright",
    )
    verdict = paywall.Verdict(
        access=access_status,
        reason=access_info.get("reason") or "extracted by node-playwright",
        method=access_info.get("method") or "rules",
    )
    return article, verdict
