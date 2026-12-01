"""Optional Discord gateway connection: live events, presence, button clicks.

Started lazily (first tool that needs it) so short MCP sessions never open a websocket. Each profile
has at most one connection per server process. Events go into a ring buffer that tools can read or
wait on.
"""
from __future__ import annotations

import asyncio
import json
import logging
import platform
import random
import time
from collections import deque
from typing import Any, Callable

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("discord_mcp.gateway")

INTENTS = {
    "guilds": 1 << 0, "guild_members": 1 << 1, "guild_moderation": 1 << 2, "guild_expressions": 1 << 3,
    "guild_integrations": 1 << 4, "guild_webhooks": 1 << 5, "guild_invites": 1 << 6,
    "guild_voice_states": 1 << 7, "guild_presences": 1 << 8, "guild_messages": 1 << 9,
    "guild_message_reactions": 1 << 10, "guild_message_typing": 1 << 11, "direct_messages": 1 << 12,
    "direct_message_reactions": 1 << 13, "direct_message_typing": 1 << 14, "message_content": 1 << 15,
    "guild_scheduled_events": 1 << 16, "auto_moderation_configuration": 1 << 20,
    "auto_moderation_execution": 1 << 21, "guild_message_polls": 1 << 24, "direct_message_polls": 1 << 25,
}
PRIVILEGED = ["guild_presences", "guild_members", "message_content"]  # dropped in this order on close 4014
DEFAULT_INTENTS = [k for k in INTENTS if not k.endswith("typing")]
FATAL = {4004: "authentication failed", 4010: "invalid shard", 4011: "sharding required",
         4012: "invalid API version", 4013: "invalid intents"}
AUTO_ACK_PREFIX = "mcp:"


class Gateway:
    def __init__(self, token: str, rest, intents: list[str] | None = None, buffer: int = 5000):
        self.token = token
        self.rest = rest
        self.wanted = list(intents or DEFAULT_INTENTS)
        self.dropped: list[str] = []
        self.events: deque[dict] = deque(maxlen=buffer)
        self.seq = 0  # our own counter for events in the buffer
        self.state = "stopped"
        self.error: str | None = None
        self.user: dict | None = None
        self.guild_ids: list[str] = []
        self._task: asyncio.Task | None = None
        self._ws = None
        self._cond = asyncio.Condition()
        self._ready = asyncio.Event()
        self._session_id = None
        self._resume_url = None
        self._last_s = None
        self._presence: dict | None = None
        self.hooks: list[Callable[[dict], Any]] = []
        self.started_at: float | None = None

    # ------------------------------------------------------------ lifecycle
    async def start(self, wait: float = 15.0) -> dict:
        if self._task is None or self._task.done():
            self.state = "connecting"
            self.error = None
            self._ready.clear()
            self._task = asyncio.create_task(self._run(), name="discord-gateway")
            self.started_at = time.time()
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass
        return self.status()

    async def stop(self) -> dict:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._task = None
        self.state = "stopped"
        return self.status()

    def status(self) -> dict:
        return {"state": self.state, "error": self.error, "user": (self.user or {}).get("username"),
                "intents": [i for i in self.wanted if i not in self.dropped],
                "dropped_privileged_intents": self.dropped, "guilds": len(self.guild_ids),
                "buffered_events": len(self.events), "last_seq": self.seq}

    def _intent_bits(self) -> int:
        bits = 0
        for i in self.wanted:
            if i not in self.dropped:
                bits |= INTENTS[i]
        return bits

    async def _run(self) -> None:
        backoff = 1.0
        while True:
            url = (self._resume_url or "wss://gateway.discord.gg") + "/?v=10&encoding=json"
            try:
                async with connect(url, max_size=2 ** 24, open_timeout=20) as ws:
                    self._ws = ws
                    await self._session(ws)
            except asyncio.CancelledError:
                raise
            except ConnectionClosed as e:
                code = e.rcvd.code if e.rcvd else None
                if code == 4014:
                    left = [p for p in PRIVILEGED if p in self.wanted and p not in self.dropped]
                    if not left:
                        self.state, self.error = "failed", "privileged intents disallowed"
                        self._ready.set()
                        return
                    self.dropped.append(left[0])
                    self._session_id = None
                    log.warning("intent %s not enabled for this bot; retrying without it", left[0])
                    continue
                if code in FATAL:
                    self.state, self.error = "failed", f"gateway closed {code}: {FATAL[code]}"
                    self._ready.set()
                    return
                if code in (4007, 4009):
                    self._session_id = None
                self.state = "reconnecting"
            except Exception as e:  # noqa: BLE001
                self.state, self.error = "reconnecting", f"{type(e).__name__}: {e}"
            finally:
                self._ws = None
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 60)

    async def _session(self, ws) -> None:
        hello = json.loads(await ws.recv())
        interval = hello["d"]["heartbeat_interval"] / 1000
        acked = True

        async def beat():
            nonlocal acked
            await asyncio.sleep(interval * random.random())
            while True:
                if not acked:
                    await ws.close(4000, "zombie")
                    return
                acked = False
                await ws.send(json.dumps({"op": 1, "d": self._last_s}))
                await asyncio.sleep(interval)

        hb = asyncio.create_task(beat())
        try:
            if self._session_id:
                await ws.send(json.dumps({"op": 6, "d": {"token": self.token, "session_id": self._session_id,
                                                         "seq": self._last_s}}))
            else:
                ident = {"token": self.token, "intents": self._intent_bits(),
                         "properties": {"os": platform.system().lower(), "browser": "discord-mcp",
                                        "device": "discord-mcp"}}
                if self._presence:
                    ident["presence"] = self._presence
                await ws.send(json.dumps({"op": 2, "d": ident}))
            async for raw in ws:
                msg = json.loads(raw)
                op = msg.get("op")
                if msg.get("s") is not None:
                    self._last_s = msg["s"]
                if op == 11:
                    acked = True
                elif op == 1:
                    await ws.send(json.dumps({"op": 1, "d": self._last_s}))
                elif op == 7:
                    await ws.close(4000, "reconnect requested")
                    return
                elif op == 9:
                    if not msg.get("d"):
                        self._session_id = None
                    await asyncio.sleep(1 + random.random() * 4)
                    await ws.close(4000, "invalid session")
                    return
                elif op == 0:
                    await self._dispatch(msg["t"], msg.get("d") or {})
        finally:
            hb.cancel()

    async def _dispatch(self, t: str, d: dict) -> None:
        if t == "READY":
            self._session_id = d.get("session_id")
            self._resume_url = d.get("resume_gateway_url")
            self.user = d.get("user")
            self.guild_ids = [g["id"] for g in d.get("guilds", [])]
            self.state = "ready"
            self.error = None
            self._ready.set()
            return
        if t == "RESUMED":
            self.state = "ready"
            self._ready.set()
            return
        if t == "GUILD_CREATE":
            if d.get("id") and d["id"] not in self.guild_ids:
                self.guild_ids.append(d["id"])
            return  # huge payload; not buffered
        if t == "INTERACTION_CREATE":
            await self._auto_ack(d)
        self.seq += 1
        ev = {"seq": self.seq, "type": t, "at": time.time(), "data": d}
        self.events.append(ev)
        for h in list(self.hooks):
            try:
                h(ev)
            except Exception:  # noqa: BLE001
                pass
        async with self._cond:
            self._cond.notify_all()

    async def _auto_ack(self, d: dict) -> None:
        """Acknowledge clicks on buttons/selects this server created (custom_id 'mcp:...') within the 3 s limit.

        Other custom_ids belong to whatever bot normally runs on this token and are left alone."""
        cid = (d.get("data") or {}).get("custom_id") or ""
        if not cid.startswith(AUTO_ACK_PREFIX):
            return
        try:
            await self.rest.post(f"/interactions/{d['id']}/{d['token']}/callback", {"type": 6}, auth=False)
            d["_acked"] = True
        except Exception as e:  # noqa: BLE001
            d["_ack_error"] = str(e)

    async def send_presence(self, presence: dict) -> None:
        self._presence = presence
        if self._ws is None:
            raise RuntimeError("gateway not connected")
        await self._ws.send(json.dumps({"op": 3, "d": presence}))

    async def request_members(self, guild_id: str, query: str = "", limit: int = 0,
                              user_ids: list[str] | None = None, presences: bool = False) -> None:
        if self._ws is None:
            raise RuntimeError("gateway not connected")
        d: dict = {"guild_id": guild_id, "limit": limit, "presences": presences, "nonce": str(time.time_ns())[-25:]}
        if user_ids:
            d["user_ids"] = user_ids
        else:
            d["query"] = query
        await self._ws.send(json.dumps({"op": 8, "d": d}))

    # ------------------------------------------------------------ reading
    def query(self, pred: Callable[[dict], bool], after_seq: int = 0, limit: int = 100) -> list[dict]:
        out = [e for e in self.events if e["seq"] > after_seq and pred(e)]
        return out[-limit:] if limit else out

    async def wait(self, pred: Callable[[dict], bool], after_seq: int, timeout: float) -> dict | None:
        deadline = time.monotonic() + timeout
        while True:
            hit = self.query(pred, after_seq, limit=1)
            if hit:
                # the earliest match after after_seq
                return next(e for e in self.events if e["seq"] > after_seq and pred(e))
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            async with self._cond:
                try:
                    await asyncio.wait_for(self._cond.wait(), timeout=min(left, 30))
                except asyncio.TimeoutError:
                    pass
