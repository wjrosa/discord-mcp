"""Async Discord REST client: auth, per-route rate limits, 429 retry, audit-log reasons, file uploads."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2 as httpx

from . import __version__

API = "https://discord.com/api/v10"
USER_AGENT = f"DiscordBot (https://github.com/wjrosa/discord-mcp, {__version__})"
MAX_UPLOAD = 25 * 1024 * 1024  # default per-file limit for bots without boosts

_MAJOR = re.compile(r"/(channels|guilds|webhooks)/(\d+)")
_ID = re.compile(r"/\d{15,22}")


class DiscordHTTPError(Exception):
    def __init__(self, status: int, method: str, path: str, body: Any):
        self.status, self.method, self.path, self.body = status, method, path, body
        code = body.get("code") if isinstance(body, dict) else None
        msg = body.get("message") if isinstance(body, dict) else str(body)[:500]
        detail = ""
        if isinstance(body, dict) and body.get("errors"):
            detail = " " + json.dumps(body["errors"], separators=(",", ":"))[:1500]
        hint = {
            401: " (token invalid or revoked)",
            403: " (the bot lacks a permission here, or the target is above the bot's highest role)",
            404: " (unknown id, or the bot cannot see it)",
        }.get(status, "")
        super().__init__(f"Discord {status}{hint} on {method} {path}: {msg}" + (f" [code {code}]" if code else "") + detail)


def _route_key(method: str, path: str) -> str:
    m = _MAJOR.search(path)
    major = m.group(0) if m else ""
    generic = _ID.sub("/:id", path)
    return f"{method} {major} {generic}"


def _query(params: dict | None) -> dict | None:
    if not params:
        return None
    out = {}
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            v = "true" if v else "false"
        out[k] = v
    return out


def enc(s: str) -> str:
    """URL-encode one path segment (emoji names for reactions etc.)."""
    return quote(s, safe="")


class Rest:
    def __init__(self, token: str, api: str = API):
        self.token = token
        self.api = api
        self._client: httpx.AsyncClient | None = None
        self._blocked: dict[str, float] = {}  # route key -> monotonic time when usable again
        self._global_until = 0.0
        self._lock = asyncio.Lock()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0))
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict | None = None,
        reason: str | None = None,
        files: list[str | Path | tuple[str, bytes]] | None = None,
        auth: bool = True,
        raw: bool = False,
        files_in: str | None = None,
    ) -> Any:
        if not path.startswith("/"):
            path = "/" + path
        headers = {"User-Agent": USER_AGENT}
        if auth:
            headers["Authorization"] = f"Bot {self.token}"
        if reason:
            headers["X-Audit-Log-Reason"] = quote(reason[:512], safe=" ")
        key = _route_key(method, path)
        url = self.api + path
        for attempt in range(6):
            now = time.monotonic()
            wait = max(self._blocked.get(key, 0.0), self._global_until) - now
            if wait > 0:
                await asyncio.sleep(min(wait, 60))
            kwargs: dict[str, Any] = {"params": _query(params), "headers": headers}
            if files:
                if files_in:  # e.g. forum posts keep attachments inside body["message"]
                    body = dict(json_body or {})
                    kwargs["files"], body[files_in] = _multipart(files, body.get(files_in))
                    payload = body
                else:
                    kwargs["files"], payload = _multipart(files, json_body)
                kwargs["data"] = {"payload_json": json.dumps(payload)}
            elif json_body is not None:
                kwargs["json"] = json_body
            r = await self._http().request(method, url, **kwargs)
            rem = r.headers.get("x-ratelimit-remaining")
            after = r.headers.get("x-ratelimit-reset-after")
            if rem is not None and after is not None and rem == "0":
                self._blocked[key] = time.monotonic() + float(after)
            if r.status_code == 429:
                try:
                    body = r.json()
                except Exception:  # noqa: BLE001
                    body = {}
                retry = float(body.get("retry_after") or r.headers.get("retry-after") or 1.0)
                if body.get("global") or r.headers.get("x-ratelimit-global"):
                    self._global_until = time.monotonic() + retry
                else:
                    self._blocked[key] = time.monotonic() + retry
                if retry > 120:
                    raise DiscordHTTPError(429, method, path, {"message": f"rate limited for {retry:.0f}s"})
                continue
            if r.status_code >= 500 and attempt < 3:
                await asyncio.sleep(1 + attempt * 2)
                continue
            if r.status_code == 204 or not r.content:
                if r.status_code >= 400:
                    raise DiscordHTTPError(r.status_code, method, path, {"message": r.reason_phrase})
                return {"ok": True}
            if raw:
                if r.status_code >= 400:
                    raise DiscordHTTPError(r.status_code, method, path, r.text)
                return r
            try:
                body = r.json()
            except Exception:  # noqa: BLE001
                body = r.text
            if r.status_code >= 400:
                raise DiscordHTTPError(r.status_code, method, path, body)
            return body
        raise DiscordHTTPError(429, method, path, {"message": "still rate limited after 6 tries"})

    async def get(self, path: str, **kw) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, body: Any = None, **kw) -> Any:
        return await self.request("POST", path, json_body=body, **kw)

    async def patch(self, path: str, body: Any = None, **kw) -> Any:
        return await self.request("PATCH", path, json_body=body, **kw)

    async def put(self, path: str, body: Any = None, **kw) -> Any:
        return await self.request("PUT", path, json_body=body, **kw)

    async def delete(self, path: str, **kw) -> Any:
        return await self.request("DELETE", path, **kw)

    async def download(self, url: str) -> bytes:
        r = await self._http().get(url, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
        r.raise_for_status()
        return r.content


def _multipart(files, payload):
    payload = dict(payload or {})
    attachments = list(payload.get("attachments") or [])
    parts = []
    for i, f in enumerate(files):
        if isinstance(f, tuple):
            name, data = f
        else:
            p = Path(f).expanduser()
            if not p.is_file():
                raise FileNotFoundError(f"attachment not found: {p}")
            if p.stat().st_size > MAX_UPLOAD:
                raise ValueError(f"{p.name} is {p.stat().st_size / 1e6:.1f} MB; Discord's bot upload limit is 25 MB "
                                 f"unless the server is boosted")
            name, data = p.name, p.read_bytes()
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        parts.append((f"files[{i}]", (name, data, mime)))
        if not any(a.get("id") == i for a in attachments if isinstance(a, dict)):
            attachments.append({"id": i, "filename": name})
    payload["attachments"] = attachments
    return parts, payload


def data_uri(path: str | Path) -> str:
    """Image file -> data URI, as Discord wants for icons, avatars, emojis, banners."""
    import base64

    p = Path(path).expanduser()
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode()
