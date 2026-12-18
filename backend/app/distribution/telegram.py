"""
Telegram publishing through the official Bot API (https://core.telegram.org/bots/api).

The bot posts to a channel it has been made an administrator of (with permission to post). A picture is sent with
sendPhoto (caption up to 1024 characters); if Telegram cannot fetch the picture, the post goes out as a text message
with the link instead. Errors are sorted into temporary (network, rate limit, Telegram outage: worth retrying) and
permanent (bad token, channel not found, bot not allowed to post: needs a person), and the token never appears in
a message.
"""

from typing import Optional

import httpx

from app.distribution import formatter
from app.utils.media import resolve_image_bytes

API_BASE = "https://api.telegram.org"


class TelegramError(Exception):
    def __init__(self, message: str, transient: bool = False, retry_after: int = 0, code: int = 0):
        super().__init__(message)
        self.transient = transient
        self.retry_after = retry_after
        self.code = code


class Client:
    def __init__(self, token: str, chat_id: str):
        if not token:
            raise TelegramError("No Telegram bot token is saved")
        if not chat_id:
            raise TelegramError("No Telegram channel is set")
        self.token = token
        self.chat_id = chat_id

    def _scrub(self, message: str) -> str:
        return (message or "").replace(self.token, "***")

    def _handle_response(self, response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            body = {}
        if body.get("ok"):
            return body["result"]
        code = int(body.get("error_code") or response.status_code)
        description = self._scrub(str(body.get("description") or f"HTTP {response.status_code}"))
        retry_after = int((body.get("parameters") or {}).get("retry_after") or 0)
        transient = code == 429 or code >= 500
        hint = {401: "the bot token was refused", 403: "the bot is not allowed to post there (make it an administrator of the channel)",
                404: "the bot token is not valid"}.get(code, "")
        if code == 400 and "chat not found" in description.lower():
            hint = "the channel was not found (check @name or id, and that the bot is a member)"
        message = f"Telegram: {hint or description}" + (f" [{description}]" if hint and description not in hint else "")
        raise TelegramError(message, transient=transient, retry_after=retry_after, code=code)

    def _call(self, method: str, payload: Optional[dict] = None, timeout: int = 30) -> dict:
        try:
            response = httpx.post(f"{API_BASE}/bot{self.token}/{method}", json=payload or {}, timeout=timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(self._scrub(f"Could not reach Telegram: {type(exc).__name__}"), transient=True)
        return self._handle_response(response)

    def _call_multipart(self, method: str, data: dict, files: dict, timeout: int = 45) -> dict:
        try:
            response = httpx.post(f"{API_BASE}/bot{self.token}/{method}", data=data, files=files, timeout=timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(self._scrub(f"Could not reach Telegram: {type(exc).__name__}"), transient=True)
        return self._handle_response(response)

    # ── connection test ───────────────────────────────────────────────

    def check(self) -> dict:
        """Verify the token, the channel and the bot's right to post. Raises TelegramError with a readable reason."""
        me = self._call("getMe")
        chat = self._call("getChat", {"chat_id": self.chat_id})
        member = self._call("getChatMember", {"chat_id": self.chat_id, "user_id": me["id"]})
        status = member.get("status", "")
        can_post = status == "creator" or (status == "administrator" and member.get("can_post_messages", chat.get("type") != "channel"))
        return {"bot": me.get("username", ""), "channel": chat.get("title") or chat.get("username") or str(chat.get("id")),
                "type": chat.get("type", ""), "status": status, "can_post": bool(can_post)}

    def send_test(self) -> str:
        return str(self._call("sendMessage", {"chat_id": self.chat_id, "text": "✅ Test message from the News Distribution Bot. You can delete it."})["message_id"])

    # ── publishing ────────────────────────────────────────────────────

    def publish(self, news: dict, send_image: bool = True) -> tuple[str, str]:
        """Post one news. Returns (message id, note); the note says if the picture had to be left out."""
        image = news.get("image_url") if send_image else ""
        thumbnail = news.get("thumbnail", "") if send_image else ""
        if image or thumbnail:
            caption = formatter.telegram(news, True)
            resolved = resolve_image_bytes(image_url=image or "", thumbnail=thumbnail or "")
            try:
                if resolved:
                    img_bytes, filename, mime = resolved
                    result = self._call_multipart(
                        "sendPhoto",
                        data={"chat_id": self.chat_id, "parse_mode": "HTML", "caption": caption},
                        files={"photo": (filename, img_bytes, mime)},
                    )
                    return str(result["message_id"]), ""
                if image:
                    result = self._call("sendPhoto", {"chat_id": self.chat_id, "photo": image, "parse_mode": "HTML",
                                                      "caption": caption})
                    return str(result["message_id"]), ""
                note = "the picture could not be loaded locally, so the post went out as text"
            except TelegramError as exc:
                if exc.transient or exc.code in (401, 403, 404) or "chat not found" in str(exc).lower():
                    raise
                note = "the picture was not accepted by Telegram, so the post went out as text"
        else:
            note = ""
        result = self._call("sendMessage", {"chat_id": self.chat_id, "text": formatter.telegram(news, False), "parse_mode": "HTML"})
        return str(result["message_id"]), note
