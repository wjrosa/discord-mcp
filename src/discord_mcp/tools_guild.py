"""Bot identity, servers, server settings, onboarding, templates, emojis, stickers, soundboard, users."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .core import DiscordHTTPError, REGISTERED, bot_for, config, drop_none, guild_id, role_id, tool, user_id
from .rest import data_uri
from .util import CHANNEL_TYPES, snowflake_time, time_snowflake, parse_when, user_brief


# ---------------------------------------------------------------- bot / profiles
@tool("core")
async def bot_profiles() -> dict:
    """Configured bot profiles (name, default server, channel aliases, read-only), which one is default, and
    profiles that failed to load. Tokens are never shown."""
    return {"default": config.default,
            "profiles": [{"name": p.name, "guild_id": p.guild_id, "channels": p.channels, "read_only": p.read_only,
                          "description": p.description} for p in config.profiles.values()],
            "broken": config.errors, "tools": len(REGISTERED)}


@tool("core")
async def bot_info(bot: str | None = None) -> dict:
    """Who the bot is (user, application, flags, enabled privileged intents) and the servers it is in."""
    b = bot_for(bot)
    me = await b.me()
    app = {}
    try:
        a = await b.rest.get("/applications/@me")
        flags = a.get("flags", 0)
        app = {"id": a["id"], "name": a.get("name"), "owner": (a.get("owner") or {}).get("username"),
               "approximate_guild_count": a.get("approximate_guild_count"),
               "interactions_endpoint_url": a.get("interactions_endpoint_url"),
               "intents": {"presence": bool(flags & (1 << 12 | 1 << 13)),
                           "server_members": bool(flags & (1 << 14 | 1 << 15)),
                           "message_content": bool(flags & (1 << 18 | 1 << 19))}}
    except DiscordHTTPError:
        pass
    gs = await b.guilds(fresh=True)
    return {"profile": b.profile.name, "user": user_brief(me), "application": app,
            "guilds": [{"id": g["id"], "name": g["name"], "members": g.get("approximate_member_count"),
                        "online": g.get("approximate_presence_count")} for g in gs]}


@tool("guild", write=True)
async def bot_modify(username: str | None = None, avatar_path: str | None = None, banner_path: str | None = None,
                     bot: str | None = None) -> dict:
    """Change the bot's global username, avatar or banner (images from local files). Username changes are
    heavily rate limited by Discord (about 2 per hour)."""
    b = bot_for(bot, write=True)
    body = drop_none({"username": username, "avatar": data_uri(avatar_path) if avatar_path else None,
                      "banner": data_uri(banner_path) if banner_path else None})
    me = await b.rest.patch("/users/@me", body)
    b._me = me
    return user_brief(me)


@tool("core")
async def user_info(user: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Any Discord user by id/mention (or name, searched in the server): username, display name, bot flag,
    account creation date, avatar URL."""
    b = bot_for(bot)
    gid = None
    try:
        gid = await guild_id(b, guild)
    except ValueError:
        pass
    uid = await user_id(b, user, gid)
    u = await b.rest.get(f"/users/{uid}")
    out = user_brief(u) or {}
    out["created"] = snowflake_time(uid).isoformat()
    if u.get("avatar"):
        out["avatar_url"] = f"https://cdn.discordapp.com/avatars/{uid}/{u['avatar']}.png?size=512"
    return out


@tool("core")
async def snowflake(value: str) -> dict:
    """Convert a Discord id to its creation time, or a time ("2026-11-30", "3d") to an id usable for before/after."""
    if value.strip().isdigit():
        return {"id": value, "time": snowflake_time(value).isoformat()}
    dt = parse_when(value)
    return {"time": dt.isoformat(), "id": time_snowflake(dt)}


# ---------------------------------------------------------------- guild
@tool("core")
async def guild_overview(guild: str | None = None, bot: str | None = None) -> dict:
    """One-shot map of a server: name, counts, owner, features, system/rules channels, every category with its
    channels (name, id, type), active thread count, and roles (highest first). Start here."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    g = await b.rest.get(f"/guilds/{gid}", params={"with_counts": True})
    chans = await b.channels(gid, fresh=True)
    threads = await b.active_threads(gid, fresh=True)
    names = {c["id"]: c["name"] for c in chans}
    cats = sorted([c for c in chans if c["type"] == 4], key=lambda c: c.get("position", 0))
    def row(c):
        n = sum(1 for t in threads if t.get("parent_id") == c["id"])
        return f"{c['name']} [{CHANNEL_TYPES.get(c['type'], c['type'])}] {c['id']}" + (f" ({n} active threads)" if n else "")
    tree = {"(no category)": [row(c) for c in sorted(chans, key=lambda c: c.get("position", 0))
                              if not c.get("parent_id") and c["type"] != 4]}
    for cat in cats:
        tree[f"{cat['name']} {cat['id']}"] = [row(c) for c in sorted(chans, key=lambda c: (c["type"] in (2, 13), c.get("position", 0)))
                                             if c.get("parent_id") == cat["id"]]
    roles = sorted(g.get("roles", []), key=lambda r: -r.get("position", 0))
    return {"id": gid, "name": g["name"], "description": g.get("description"), "owner_id": g.get("owner_id"),
            "members": g.get("approximate_member_count"), "online": g.get("approximate_presence_count"),
            "boost_tier": g.get("premium_tier"), "boosts": g.get("premium_subscription_count"),
            "features": g.get("features"), "verification_level": g.get("verification_level"),
            "system_channel": names.get(g.get("system_channel_id")), "rules_channel": names.get(g.get("rules_channel_id")),
            "updates_channel": names.get(g.get("public_updates_channel_id")),
            "vanity_url_code": g.get("vanity_url_code"), "preferred_locale": g.get("preferred_locale"),
            "channels": tree, "active_threads": len(threads),
            "roles": [f"{r['name']} {r['id']}" + (" (bot)" if (r.get("tags") or {}).get("bot_id") else "") for r in roles],
            "emojis": len(g.get("emojis", [])), "stickers": len(g.get("stickers", []))}


@tool("guild", write=True)
async def guild_modify(name: str | None = None, description: str | None = None, icon_path: str | None = None,
                       banner_path: str | None = None, splash_path: str | None = None,
                       system_channel: str | None = None, rules_channel: str | None = None,
                       updates_channel: str | None = None, afk_channel: str | None = None,
                       afk_timeout: int | None = None, verification_level: int | None = None,
                       explicit_content_filter: int | None = None, default_notifications: int | None = None,
                       preferred_locale: str | None = None, features: list[str] | None = None,
                       extra: dict | None = None, reason: str | None = None, guild: str | None = None,
                       bot: str | None = None) -> dict:
    """Change server settings (needs Manage Server): name, description, icon/banner/splash from files, system/
    rules/updates/afk channels, verification level 0-4, content filter 0-2, default notifications 0 all / 1
    mentions, locale, features (e.g. add "COMMUNITY", "INVITES_DISABLED"); extra = any other field."""
    from .core import channel_id

    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    body: dict[str, Any] = drop_none({
        "name": name, "description": description, "afk_timeout": afk_timeout,
        "verification_level": verification_level, "explicit_content_filter": explicit_content_filter,
        "default_message_notifications": default_notifications, "preferred_locale": preferred_locale,
        "features": features, "icon": data_uri(icon_path) if icon_path else None,
        "banner": data_uri(banner_path) if banner_path else None,
        "splash": data_uri(splash_path) if splash_path else None})
    for key, val in (("system_channel_id", system_channel), ("rules_channel_id", rules_channel),
                     ("public_updates_channel_id", updates_channel), ("afk_channel_id", afk_channel)):
        if val is not None:
            body[key] = None if val.lower() == "none" else await channel_id(b, val, gid)
    body |= extra or {}
    g = await b.rest.patch(f"/guilds/{gid}", body, reason=reason)
    return {"id": g["id"], "name": g["name"], "changed": sorted(body)}


@tool("guild")
async def guild_settings(part: str, guild: str | None = None, bot: str | None = None) -> Any:
    """Read one settings area of a server: welcome_screen, onboarding, widget, vanity_url, integrations,
    templates, preview, regions, soundboard, stickers, emojis, invites, webhooks, scheduled_events, automod."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    path = {"welcome_screen": "welcome-screen", "onboarding": "onboarding", "widget": "widget",
            "vanity_url": "vanity-url", "integrations": "integrations", "templates": "templates",
            "preview": "preview", "regions": "regions", "soundboard": "soundboard-sounds", "stickers": "stickers",
            "emojis": "emojis", "invites": "invites", "webhooks": "webhooks",
            "scheduled_events": "scheduled-events?with_user_count=true", "automod": "auto-moderation/rules"}.get(part)
    if not path:
        raise ValueError("unknown part")
    return await b.rest.get(f"/guilds/{gid}/{path}")


@tool("guild", write=True)
async def guild_settings_update(part: str, changes: dict, reason: str | None = None, guild: str | None = None,
                                bot: str | None = None) -> Any:
    """Write one settings area with Discord's own JSON: part = welcome_screen ({enabled, description,
    welcome_channels:[{channel_id, description, emoji_name}]}), onboarding ({prompts, default_channel_ids,
    enabled, mode}), widget ({enabled, channel_id}), incident_actions ({invites_disabled_until,
    dms_disabled_until} - pause invites/DMs during a raid), mfa ({level}). Read it first with guild_settings."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    method, path = {"welcome_screen": ("PATCH", "welcome-screen"), "onboarding": ("PUT", "onboarding"),
                    "widget": ("PATCH", "widget"), "incident_actions": ("PUT", "incident-actions"),
                    "mfa": ("POST", "mfa")}[part]
    return await b.rest.request(method, f"/guilds/{gid}/{path}", json_body=changes, reason=reason)


@tool("guild", write=True)
async def guild_template(action: str, code: str | None = None, name: str | None = None,
                         description: str | None = None, guild: str | None = None, bot: str | None = None) -> Any:
    """Server templates: action = create (name, description), sync (code: update it to the current server),
    delete (code), get (code: what a template contains)."""
    b = bot_for(bot, write=action != "get")
    if action == "get":
        return await b.rest.get(f"/guilds/templates/{code}")
    gid = await guild_id(b, guild)
    if action == "create":
        return await b.rest.post(f"/guilds/{gid}/templates", drop_none({"name": name, "description": description}))
    if action == "sync":
        return await b.rest.put(f"/guilds/{gid}/templates/{code}")
    if action == "delete":
        return await b.rest.delete(f"/guilds/{gid}/templates/{code}")
    raise ValueError("action: create | sync | delete | get")


@tool("guild", write=True, destructive=True)
async def guild_leave(guild: str, confirm_name: str, bot: str | None = None) -> dict:
    """Make the bot leave a server. confirm_name must equal the server's name."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    g = await b.rest.get(f"/guilds/{gid}")
    if g["name"] != confirm_name:
        raise ValueError(f"confirm_name does not match the server name {g['name']!r}")
    await b.rest.delete(f"/users/@me/guilds/{gid}")
    return {"left": g["name"]}


@tool("guild", write=True, destructive=True)
async def integration_delete(integration_id: str, reason: str | None = None, guild: str | None = None,
                             bot: str | None = None) -> dict:
    """Remove an integration (e.g. another bot or a Twitch/YouTube link) from the server; also kicks its bot."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    await b.rest.delete(f"/guilds/{gid}/integrations/{integration_id}", reason=reason)
    return {"removed": integration_id}


# ---------------------------------------------------------------- emojis / stickers / soundboard
@tool("expressions")
async def emojis_list(application: bool = False, guild: str | None = None, bot: str | None = None) -> dict:
    """Custom emojis of the server (or of the bot application with application=True), as usable strings."""
    b = bot_for(bot)
    if application:
        app = await b.rest.get("/applications/@me")
        es = (await b.rest.get(f"/applications/{app['id']}/emojis")).get("items", [])
    else:
        es = await b.rest.get(f"/guilds/{await guild_id(b, guild)}/emojis")
    return {"count": len(es), "emojis": [{"id": e["id"], "name": e["name"],
                                          "use": f"<{'a' if e.get('animated') else ''}:{e['name']}:{e['id']}>",
                                          **({"roles": e["roles"]} if e.get("roles") else {})} for e in es]}


@tool("expressions", write=True)
async def emoji_create(name: str, image_path: str, roles: list[str] | None = None, application: bool = False,
                       reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Upload a custom emoji (PNG/GIF/WebP, max 256 KB) to the server, or to the bot application. roles limits
    who may use it."""
    b = bot_for(bot, write=True)
    if Path(image_path).stat().st_size > 256 * 1024:
        raise ValueError("emoji images must be 256 KB or smaller")
    if application:
        app = await b.rest.get("/applications/@me")
        e = await b.rest.post(f"/applications/{app['id']}/emojis", {"name": name, "image": data_uri(image_path)})
    else:
        gid = await guild_id(b, guild)
        body = {"name": name, "image": data_uri(image_path),
                "roles": [await role_id(b, gid, r) for r in roles or []]}
        e = await b.rest.post(f"/guilds/{gid}/emojis", body, reason=reason)
    return {"id": e["id"], "name": e["name"], "use": f"<{'a' if e.get('animated') else ''}:{e['name']}:{e['id']}>"}


@tool("expressions", write=True)
async def emoji_modify(emoji_id: str, name: str | None = None, roles: list[str] | None = None,
                       delete: bool = False, application: bool = False, reason: str | None = None,
                       guild: str | None = None, bot: str | None = None) -> dict:
    """Rename / restrict to roles / delete (delete=True) a custom emoji."""
    b = bot_for(bot, write=True)
    if application:
        app = await b.rest.get("/applications/@me")
        path = f"/applications/{app['id']}/emojis/{emoji_id}"
    else:
        gid = await guild_id(b, guild)
        path = f"/guilds/{gid}/emojis/{emoji_id}"
    if delete:
        await b.rest.delete(path, reason=reason)
        return {"deleted": emoji_id}
    body = drop_none({"name": name})
    if roles is not None and not application:
        body["roles"] = [await role_id(b, gid, r) for r in roles]
    return await b.rest.patch(path, body, reason=reason)


@tool("expressions", write=True)
async def sticker_create(name: str, file_path: str, emoji_tag: str, description: str = "",
                         reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Upload a server sticker (PNG/APNG/GIF/Lottie JSON, 320x320, max 512 KB). emoji_tag = a related emoji
    name used for suggestions."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    p = Path(file_path)
    import mimetypes

    files = {"file": (p.name, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "image/png")}
    data = {"name": name, "description": description, "tags": emoji_tag}
    client = b.rest._http()
    from urllib.parse import quote

    from .rest import API, USER_AGENT

    headers = {"Authorization": f"Bot {b.rest.token}", "User-Agent": USER_AGENT}
    if reason:
        headers["X-Audit-Log-Reason"] = quote(reason, safe=" ")
    r = await client.post(f"{API}/guilds/{gid}/stickers", data=data, files=files, headers=headers)
    if r.status_code >= 400:
        raise DiscordHTTPError(r.status_code, "POST", f"/guilds/{gid}/stickers", r.json())
    s = r.json()
    return {"id": s["id"], "name": s["name"]}


@tool("expressions", write=True, destructive=True)
async def sticker_delete(sticker_id: str, reason: str | None = None, guild: str | None = None,
                         bot: str | None = None) -> dict:
    """Delete a server sticker."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    await b.rest.delete(f"/guilds/{gid}/stickers/{sticker_id}", reason=reason)
    return {"deleted": sticker_id}


@tool("expressions", write=True)
async def soundboard_sound(action: str, name: str | None = None, sound_path: str | None = None,
                           sound_id: str | None = None, volume: float | None = None, emoji: str | None = None,
                           channel: str | None = None, reason: str | None = None, guild: str | None = None,
                           bot: str | None = None) -> Any:
    """Soundboard: action = create (name, sound_path mp3/ogg <=512 KB, 5.2 s), modify (sound_id, name/volume/
    emoji), delete (sound_id), play (sound_id in the voice `channel` the bot is connected to), defaults
    (Discord's built-in sounds)."""
    b = bot_for(bot, write=action not in ("defaults",))
    if action == "defaults":
        return await b.rest.get("/soundboard-default-sounds")
    gid = await guild_id(b, guild)
    if action == "create":
        body = drop_none({"name": name, "sound": data_uri(sound_path), "volume": volume, "emoji_name": emoji})
        return await b.rest.post(f"/guilds/{gid}/soundboard-sounds", body, reason=reason)
    if action == "modify":
        return await b.rest.patch(f"/guilds/{gid}/soundboard-sounds/{sound_id}",
                                  drop_none({"name": name, "volume": volume, "emoji_name": emoji}), reason=reason)
    if action == "delete":
        return await b.rest.delete(f"/guilds/{gid}/soundboard-sounds/{sound_id}", reason=reason)
    if action == "play":
        from .core import channel_id

        cid = await channel_id(b, channel, gid)
        return await b.rest.post(f"/channels/{cid}/send-soundboard-sound",
                                 {"sound_id": sound_id, "source_guild_id": gid})
    raise ValueError("action: create | modify | delete | play | defaults")
