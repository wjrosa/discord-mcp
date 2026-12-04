"""Shared state for the tool modules: the MCP server object, bot profiles, id/name resolvers, guards."""
from __future__ import annotations

import functools
import os
import re
import time
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from . import __version__
from .config import Config, ConfigError, Profile
from .gateway import Gateway
from .rest import DiscordHTTPError, Rest
from .util import CHANNEL_TYPES, SNOWFLAKE, parse_link

INSTRUCTIONS = """Discord bot control (REST API v10 + optional live gateway), for one or several bots.

Every tool takes `bot` (profile name; omit for the default) and most take `guild` (id, name or omit for
the profile's default server). Wherever a channel/thread/forum is asked you may pass its id, a
discord.com/channels/... link, "#name", or a configured alias; users take an id, <@mention>, or a
username/nickname; roles take an id or name; messages take a link, or an id plus `channel`.
Times accept ISO 8601 or relative ("2h", "7d"; "+1h" for the future).

Start with bot_info / guild_overview. To read a pasted link use link_open. Help-desk forums:
forum_threads(waiting_only=True) -> thread_read -> message_send(reply_to=...) -> thread_close.
For anything without a dedicated tool use discord_api (raw method + path).
Live events (gateway_start, events_read/events_wait, ask_buttons, presence_set) need the gateway and
are started on demand. Write tools add `reason` to the server's audit log when given."""

mcp = MCPServer("discord", instructions=INSTRUCTIONS, version=__version__)
config = Config()

_TOOLSETS = {s.strip() for s in os.environ.get("DISCORD_MCP_TOOLSETS", "all").lower().split(",") if s.strip()}
_DENY = {s.strip() for s in os.environ.get("DISCORD_MCP_DENY_TOOLS", "").split(",") if s.strip()}
READ_ONLY = os.environ.get("DISCORD_MCP_READ_ONLY", "").lower() in ("1", "true", "yes")
GATEWAY_INTENTS = [s.strip() for s in os.environ.get("DISCORD_MCP_INTENTS", "").split(",") if s.strip()] or None
REGISTERED: dict[str, str] = {}  # tool name -> toolset

TOOLSETS = ["core", "messages", "threads", "channels", "members", "moderation", "roles", "guild",
            "expressions", "webhooks", "events", "automod", "invites", "commands", "live", "monetization",
            "voice", "raw"]


def tool(toolset: str, *, write: bool = False, destructive: bool = False, idempotent: bool = False,
         title: str | None = None, mixed: bool = False) -> Callable:
    """Register a tool unless its toolset is disabled, it is denied, or it writes in read-only mode.
    mixed=True: the tool both reads and writes and checks read-only itself, so it stays registered."""

    def deco(fn: Callable) -> Callable:
        name = fn.__name__
        enabled = "all" in _TOOLSETS or toolset in _TOOLSETS or toolset == "core"
        if not enabled or name in _DENY or (write and READ_ONLY and not mixed):
            return fn
        # All four hints are explicit booleans on every tool (some directories reject a missing hint).
        # A read-only tool never destroys anything and repeating it changes nothing.
        ann = ToolAnnotations(title=title, readOnlyHint=not write,
                              destructiveHint=destructive if write else False,
                              idempotentHint=idempotent if write else True, openWorldHint=True)
        REGISTERED[name] = toolset

        @functools.wraps(fn)
        async def run(*args, **kwargs):
            # The SDK hides the text of unexpected exceptions from the model; Discord's own error message
            # ("Missing Permissions [code 50013]", "Unknown Channel") is exactly what the agent needs.
            try:
                return await fn(*args, **kwargs)
            except ToolError:
                raise
            except DiscordHTTPError as e:
                raise ToolError(str(e)) from e
            except KeyError as e:
                raise ToolError(f"unknown value {e}") from e
            except Exception as e:  # noqa: BLE001
                raise ToolError(f"{type(e).__name__}: {e}") from e

        mcp.tool(annotations=ann)(run)
        return fn

    return deco


class Bot:
    def __init__(self, profile: Profile):
        self.profile = profile
        self.rest = Rest(profile.token)
        self.gateway: Gateway | None = None
        self._me: dict | None = None
        self._guilds: list[dict] | None = None
        self._cache: dict[str, tuple[float, Any]] = {}

    async def me(self) -> dict:
        if self._me is None:
            self._me = await self.rest.get("/users/@me")
        return self._me

    async def guilds(self, fresh: bool = False) -> list[dict]:
        if self._guilds is None or fresh:
            out, after = [], None
            while True:
                page = await self.rest.get("/users/@me/guilds", params={"limit": 200, "after": after,
                                                                        "with_counts": True})
                out += page
                if len(page) < 200:
                    break
                after = page[-1]["id"]
            self._guilds = out
        return self._guilds

    async def cached(self, key: str, ttl: float, fn: Callable) -> Any:
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        val = await fn()
        self._cache[key] = (time.monotonic(), val)
        return val

    def forget(self, prefix: str = "") -> None:
        for k in [k for k in self._cache if k.startswith(prefix)]:
            del self._cache[k]

    async def channels(self, gid: str, fresh: bool = False) -> list[dict]:
        if fresh:
            self.forget(f"ch:{gid}")
        return await self.cached(f"ch:{gid}", 60, lambda: self.rest.get(f"/guilds/{gid}/channels"))

    async def active_threads(self, gid: str, fresh: bool = False) -> list[dict]:
        if fresh:
            self.forget(f"th:{gid}")

        async def load():
            return (await self.rest.get(f"/guilds/{gid}/threads/active")).get("threads", [])

        return await self.cached(f"th:{gid}", 30, load)

    async def roles(self, gid: str, fresh: bool = False) -> list[dict]:
        if fresh:
            self.forget(f"ro:{gid}")
        return await self.cached(f"ro:{gid}", 60, lambda: self.rest.get(f"/guilds/{gid}/roles"))

    async def channel(self, cid: str) -> dict:
        return await self.cached(f"c:{cid}", 20, lambda: self.rest.get(f"/channels/{cid}"))

    async def gw(self, start: bool = True) -> Gateway:
        if self.gateway is None:
            self.gateway = Gateway(self.profile.token, self.rest, GATEWAY_INTENTS)
        if start and self.gateway.state in ("stopped", "failed"):
            st = await self.gateway.start()
            if st["state"] == "failed":
                raise RuntimeError(f"gateway failed: {st['error']}")
        return self.gateway


_bots: dict[str, Bot] = {}


def bot_for(name: str | None = None, write: bool = False) -> Bot:
    try:
        prof = config.get(name)
    except ConfigError as e:
        raise ValueError(str(e)) from e
    if write and (READ_ONLY or prof.read_only):
        raise PermissionError(f"bot profile {prof.name!r} is read-only; this tool changes Discord")
    b = _bots.get(prof.name)
    if b is None or b.profile.token != prof.token:
        b = _bots[prof.name] = Bot(prof)
    return b


# ---------------------------------------------------------------- resolvers
def _id_from(value: str) -> str | None:
    v = value.strip()
    if SNOWFLAKE.match(v):
        return v
    m = re.fullmatch(r"<[@#][!&]?(\d+)>", v)
    return m.group(1) if m else None


async def guild_id(b: Bot, guild: str | None) -> str:
    if guild:
        g = str(guild).strip()
        if SNOWFLAKE.match(g):
            return g
        link = parse_link(g)
        if link and link["guild_id"]:
            return link["guild_id"]
        gs = await b.guilds()
        hits = [x for x in gs if x["name"].lower() == g.lower()] or [x for x in gs if g.lower() in x["name"].lower()]
        if len(hits) == 1:
            return hits[0]["id"]
        raise ValueError(f"guild {guild!r} matched {len(hits)} servers: {[x['name'] for x in hits] or [x['name'] for x in gs]}")
    if b.profile.guild_id:
        return b.profile.guild_id
    gs = await b.guilds()
    if len(gs) == 1:
        return gs[0]["id"]
    raise ValueError(f"pass `guild`: this bot is in {len(gs)} servers ({', '.join(x['name'] for x in gs[:20])})")


def _norm(s: str) -> str:
    """Channel names often carry emoji/decor ("✅・bug-reports"); compare on letters, digits and dashes."""
    return re.sub(r"[^\w-]+", "", s.lower().replace(" ", "-")).strip("-_")


async def channel_id(b: Bot, channel: str | None, guild: str | None = None) -> str:
    if not channel:
        raise ValueError("a channel is required")
    c = str(channel).strip()
    cid = _id_from(c)
    if cid:
        return cid
    link = parse_link(c)
    if link:
        return link["channel_id"]
    key = c.lstrip("#").strip()
    alias = b.profile.channels.get(key.lower())
    if alias:
        return alias
    gid = await guild_id(b, guild)
    chans = await b.channels(gid)
    pool = chans + await b.active_threads(gid)
    for pred in (lambda x: x.get("name") == key,
                 lambda x: (x.get("name") or "").lower() == key.lower(),
                 lambda x: _norm(x.get("name") or "") == _norm(key),
                 lambda x: _norm(key) and _norm(key) in _norm(x.get("name") or "")):
        hits = [x for x in pool if pred(x)]
        if len(hits) == 1:
            return hits[0]["id"]
        if len(hits) > 1:
            names = [f"{x['name']} ({CHANNEL_TYPES.get(x['type'], x['type'])}, {x['id']})" for x in hits[:10]]
            raise ValueError(f"channel {channel!r} is ambiguous: {names}; pass an id")
    raise ValueError(f"no channel or active thread named {channel!r} in guild {gid} (archived threads need an id/link)")


async def message_ref(b: Bot, message: str, channel: str | None = None, guild: str | None = None) -> tuple[str, str]:
    m = str(message).strip()
    link = parse_link(m)
    if link and link["message_id"]:
        return link["channel_id"], link["message_id"]
    if not SNOWFLAKE.match(m):
        raise ValueError(f"message must be a message link or id, got {message!r}")
    if not channel:
        raise ValueError("pass `channel` with a bare message id (or pass the message link)")
    return await channel_id(b, channel, guild), m


async def role_id(b: Bot, gid: str, role: str) -> str:
    r = str(role).strip()
    rid = _id_from(r)
    if rid:
        return rid
    if r.lower() in ("@everyone", "everyone"):
        return gid
    roles = await b.roles(gid)
    for pred in (lambda x: x["name"] == r, lambda x: x["name"].lower() == r.lower().lstrip("@"),
                 lambda x: _norm(x["name"]) == _norm(r)):
        hits = [x for x in roles if pred(x)]
        if len(hits) == 1:
            return hits[0]["id"]
        if len(hits) > 1:
            raise ValueError(f"role {role!r} is ambiguous: {[(x['name'], x['id']) for x in hits]}")
    raise ValueError(f"no role named {role!r}")


async def user_id(b: Bot, user: str, gid: str | None = None) -> str:
    u = str(user).strip()
    uid = _id_from(u)
    if uid:
        return uid
    if u.lower() in ("me", "@me", "self", "bot"):
        return (await b.me())["id"]
    if not gid:
        raise ValueError(f"user {user!r} is not an id; pass `guild` so it can be searched by name")
    q = u.lstrip("@")
    found = await b.rest.get(f"/guilds/{gid}/members/search", params={"query": q, "limit": 10})
    exact = [m for m in found if q.lower() in {(m["user"].get("username") or "").lower(),
                                               (m["user"].get("global_name") or "").lower(),
                                               (m.get("nick") or "").lower()}]
    pick = exact if exact else found
    if len(pick) == 1:
        return pick[0]["user"]["id"]
    if not pick:
        raise ValueError(f"no member matching {user!r}")
    raise ValueError(f"user {user!r} is ambiguous: {[(m['user']['username'], m['user']['id']) for m in pick]}")


async def bot_and_guild(bot: str | None, guild: str | None, write: bool = False) -> tuple[Bot, str]:
    b = bot_for(bot, write)
    return b, await guild_id(b, guild)


def drop_none(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


__all__ = ["mcp", "tool", "config", "Bot", "bot_for", "guild_id", "channel_id", "message_ref", "role_id",
           "user_id", "bot_and_guild", "drop_none", "DiscordHTTPError", "READ_ONLY", "REGISTERED", "TOOLSETS"]
