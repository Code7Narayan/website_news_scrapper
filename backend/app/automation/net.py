"""
Polite web access: honest user agent, robots.txt, per-host rate limit,
size caps, private-network blocking, and an optional Playwright renderer.

Nothing here logs in, forges referrers, rotates identities or otherwise works
around access controls.
"""

import ipaddress
import os
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Mapping, Optional
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.utils.logger import get_logger

logger = get_logger(__name__)

USER_AGENT = os.getenv("AUTOMATION_USER_AGENT", "Mozilla/5.0 (compatible; NSEFlowBot/2.0; news-monitor)")
_ROBOTS_TOKEN = "NSEFlowBot"
MAX_PAGE_BYTES = 6 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_DIAG_HEADERS = (
    "server", "cf-ray", "cf-mitigated", "x-cache", "x-akamai-request-id",
    "x-sucuri-id", "via", "retry-after", "content-type", "location", "www-authenticate",
)
_DOCKER_CHROMIUM_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
]


def _extract_diag_headers(headers: Mapping[str, str]) -> dict[str, str]:
    lowered = {str(k).lower(): str(v)[:200] for k, v in (headers or {}).items()}
    return {name: lowered[name] for name in _DIAG_HEADERS if lowered.get(name)}


def _parse_retry_after(headers: Mapping[str, str]) -> Optional[float]:
    raw = None
    for k, v in (headers or {}).items():
        if str(k).lower() == "retry-after":
            raw = str(v).strip()
            break
    if not raw:
        return None
    if raw.isdigit():
        return float(max(1, min(int(raw), 3600)))
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        delta = (target - datetime.now(timezone.utc)).total_seconds()
        return float(max(1.0, min(delta, 3600.0)))
    except (TypeError, ValueError, IndexError):
        return None


def _log_http_failure(via: str, status: int, requested_url: str, final_url: str, headers: Mapping[str, str]) -> None:
    diag = _extract_diag_headers(headers)
    logger.warning(
        "HTTP error | via=%s status=%s url=%s final_url=%s headers=%s",
        via, status, requested_url[:240], final_url[:240], diag,
    )


class FetchError(Exception):
    def __init__(
        self,
        message: str,
        transient: bool = False,
        blocked: bool = False,
        status_code: Optional[int] = None,
        retry_after: Optional[float] = None,
    ):
        super().__init__(message)
        self.transient = transient
        self.blocked = blocked
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass
class Page:
    url: str
    body: bytes
    content_type: str
    encoding: str = "utf-8"
    via: str = "http"

    @property
    def text(self) -> str:
        return self.body.decode(self.encoding or "utf-8", errors="replace")


def _private_hosts_allowed() -> bool:
    # Only for local test fixtures; deliberately not settable from the UI.
    return os.getenv("AUTOMATION_ALLOW_PRIVATE_HOSTS", "").lower() in ("1", "true")


def assert_public_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError(f"Unsupported URL: {url[:200]}", blocked=True)
    if _private_hosts_allowed():
        return
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except socket.gaierror as exc:
        logger.warning("DNS lookup failed | host=%s error=%s", parts.hostname, exc)
        raise FetchError(f"DNS lookup failed for {parts.hostname}: {exc}", transient=True)
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise FetchError(f"Blocked non-public address for {parts.hostname}", blocked=True)


class Fetcher:
    """One per workflow run. Thread-safe enough for sequential use."""

    def __init__(self, delay_seconds: float = 2.0, timeout: float = 25.0):
        self.delay = max(0.0, delay_seconds)
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-IN,en;q=0.9",
            },
        )
        self._robots: dict[str, Optional[RobotFileParser]] = {}
        self._last_hit: dict[str, float] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "Fetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _throttle(self, host: str) -> None:
        with self._lock:
            wait = self._last_hit.get(host, 0.0) + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_hit[host] = time.monotonic()

    def allowed_by_robots(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser: Optional[RobotFileParser] = RobotFileParser()
            robots_url = origin + "/robots.txt"
            try:
                response = self._client.get(robots_url, follow_redirects=True)
                if response.status_code in (401, 403) or response.status_code >= 500:
                    _log_http_failure("http-robots", response.status_code, robots_url, str(response.url), response.headers)
                    parser.parse(["User-agent: *", "Disallow: /"])
                elif response.status_code >= 400:
                    parser = None
                else:
                    parser.parse(response.text.splitlines())
            except httpx.HTTPError as exc:
                logger.warning("Network/TLS error | via=http-robots url=%s error=%s: %s", robots_url, type(exc).__name__, exc)
                raise FetchError(f"robots.txt unreachable for {parts.netloc}: {type(exc).__name__}", transient=True)
            self._robots[origin] = parser
        parser = self._robots[origin]
        return True if parser is None else parser.can_fetch(_ROBOTS_TOKEN, url)

    def get(self, url: str, max_bytes: int = MAX_PAGE_BYTES, check_robots: bool = True) -> Page:
        current = url
        for _ in range(6):
            assert_public_url(current)
            if check_robots and not self.allowed_by_robots(current):
                raise FetchError(f"Disallowed by robots.txt: {current[:200]}", blocked=True)
            self._throttle(urlsplit(current).netloc)
            try:
                with self._client.stream("GET", current) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError("Redirect without a location")
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        code = response.status_code
                        retry_after = _parse_retry_after(response.headers)
                        _log_http_failure("http", code, url, str(response.url), response.headers)
                        raise FetchError(
                            f"HTTP {code} from {urlsplit(current).netloc}",
                            transient=code in (408, 425, 429) or code >= 500,
                            blocked=code in (401, 402, 403, 451),
                            status_code=code,
                            retry_after=retry_after,
                        )
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise FetchError("Response too large")
                        chunks.append(chunk)
                    return Page(
                        url=current,
                        body=b"".join(chunks),
                        content_type=response.headers.get("content-type", ""),
                        encoding=response.charset_encoding or "utf-8",
                    )
            except httpx.HTTPError as exc:
                logger.warning("Network/TLS error | via=http url=%s error=%s: %s", current[:240], type(exc).__name__, exc)
                raise FetchError(f"{type(exc).__name__} fetching {urlsplit(current).netloc}", transient=True)
        raise FetchError("Too many redirects")


class BrowserRenderer:
    """
    Lazy headless browser for JavaScript-rendered pages. A single browser is
    reused for the run and closed afterwards; images, media and fonts are not
    downloaded. Each page gets a clean context (no stored sessions).
    """

    def __init__(self, fetcher: Fetcher, channel: str = ""):
        self.fetcher = fetcher
        self.channel = channel
        self._playwright = None
        self._browser = None
        self.unavailable_reason = ""

    def __enter__(self) -> "BrowserRenderer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _ensure(self) -> bool:
        if self._browser is not None:
            return True
        if self.unavailable_reason:
            return False
        try:
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            options = {
                "headless": True,
                "args": list(_DOCKER_CHROMIUM_ARGS),
            }
            if self.channel and self.channel != "chromium":
                options["channel"] = self.channel
            self._browser = self._playwright.chromium.launch(**options)
            return True
        except Exception as exc:
            self.unavailable_reason = f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
            logger.warning(
                "Browser rendering unavailable | browsers_path=%s channel=%s reason=%s",
                os.getenv("PLAYWRIGHT_BROWSERS_PATH", ""),
                self.channel or "chromium",
                self.unavailable_reason,
            )
            self.close()
            return False

    def render(self, url: str) -> Optional[Page]:
        assert_public_url(url)
        if not self.fetcher.allowed_by_robots(url):
            raise FetchError(f"Disallowed by robots.txt: {url[:200]}", blocked=True)
        if not self._ensure():
            return None
        context = self._browser.new_context(user_agent=USER_AGENT, locale="en-IN")
        try:
            def guard(route):
                request = route.request
                if request.resource_type in ("image", "media", "font"):
                    return route.abort()
                try:
                    assert_public_url(request.url)
                except FetchError:
                    return route.abort()
                return route.continue_()

            context.route("**/*", guard)
            page = context.new_page()
            self.fetcher._throttle(urlsplit(url).netloc)
            response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if response is not None and response.status >= 400:
                code = response.status
                headers = response.headers or {}
                retry_after = _parse_retry_after(headers)
                _log_http_failure("browser", code, url, page.url or url, headers)
                raise FetchError(
                    f"HTTP {code} in browser",
                    transient=code in (408, 425, 429) or code >= 500,
                    blocked=code in (401, 402, 403, 451),
                    status_code=code,
                    retry_after=retry_after,
                )
            try:
                page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:
                pass
            html = page.content()
            if len(html) > MAX_PAGE_BYTES:
                raise FetchError("Rendered page too large")
            return Page(url=page.url, body=html.encode("utf-8"), content_type="text/html", via="browser")
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(f"Browser error: {str(exc).splitlines()[0][:200]}", transient=True)
        finally:
            context.close()

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._playwright is not None:
                self._playwright.stop()
        except Exception:
            pass
        self._browser = None
        self._playwright = None
