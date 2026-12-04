"""Offline unit tests (no Discord access): parsing, permissions, config, rate-limit keys, tool registry."""
import json

import pytest

from discord_mcp import util
from discord_mcp.config import Config, ConfigError
from discord_mcp.rest import _multipart, _route_key


def test_parse_link():
    p = util.parse_link("see https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333 ok")
    assert p == {"guild_id": "111111111111111111", "channel_id": "222222222222222222", "message_id": "333333333333333333"}
    assert util.parse_link("https://ptb.discord.com/channels/@me/222222222222222222")["guild_id"] is None
    assert util.parse_link("nope") is None


def test_snowflake_roundtrip():
    sf = "1577359448656191604"
    t = util.snowflake_time(sf)
    assert abs(int(util.time_snowflake(t)) - int(sf)) < (1 << 22) * 2


def test_relative_time_bounds():
    assert util.to_snowflake_bound("3d").isdigit()
    assert util.to_snowflake_bound("1577359448656191604") == "1577359448656191604"
    assert util.to_snowflake_bound(None) is None


def test_permissions():
    v = util.perms_to_int(["view_channel", "send_messages"])
    assert v == str((1 << 10) | (1 << 11))
    assert util.int_to_perms(v) == ["view_channel", "send_messages"]
    assert util.perms_to_int("view_channel, send_messages") == v
    with pytest.raises(ValueError):
        util.perms_to_int(["fly"])


def test_emoji_path():
    assert util.emoji_path("✅") == "%E2%9C%85"
    assert util.emoji_path("<:pepe:123456789012345678>") == "pepe%3A123456789012345678"
    assert util.emoji_path("pepe:123456789012345678") == "pepe%3A123456789012345678"


def test_route_key_groups_by_major_param():
    a = _route_key("GET", "/channels/111111111111111111/messages/222222222222222222")
    b = _route_key("GET", "/channels/111111111111111111/messages/333333333333333333")
    c = _route_key("GET", "/channels/444444444444444444/messages/333333333333333333")
    assert a == b and a != c


def test_multipart_attachment_ids(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    parts, payload = _multipart([str(f), ("b.png", b"\x89PNG")], {"content": "hi"})
    assert [p[0] for p in parts] == ["files[0]", "files[1]"]
    assert payload["attachments"] == [{"id": 0, "filename": "a.txt"}, {"id": 1, "filename": "b.png"}]


def test_config_profiles(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# c\nDISCORD_BOT_TOKEN="Bot abc.def"\nOTHER=1\n')
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"default": "b", "profiles": {
        "a": {"env_file": ".env", "env_key": "DISCORD_BOT_TOKEN", "guild_id": 1, "channels": {"#Deploys": "9"}},
        "b": {"token_env": "MISSING_TOKEN_ENV"}}}))
    monkeypatch.setenv("DISCORD_MCP_CONFIG", str(cfg))
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    c = Config()
    assert c.profiles["a"].token == "abc.def"
    assert c.profiles["a"].channels == {"deploys": "9"}
    assert "b" in c.errors and c.default == "a"
    with pytest.raises(ConfigError):
        c.get("b")
    monkeypatch.setenv("DISCORD_MCP_DEFAULT_PROFILE", "a")
    assert Config().default == "a"


def test_tools_registered():
    from discord_mcp import server  # noqa: F401
    from discord_mcp.core import REGISTERED

    assert len(REGISTERED) >= 100
    for must in ("messages_read", "link_open", "forum_threads", "thread_close", "ask_buttons", "discord_api"):
        assert must in REGISTERED


def test_every_tool_has_all_four_hints():
    import asyncio

    from discord_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    assert len(tools) >= 100
    for t in tools:
        a = t.annotations
        for hint in ("read_only_hint", "destructive_hint", "idempotent_hint", "open_world_hint"):
            assert isinstance(getattr(a, hint), bool), f"{t.name}: {hint} is {getattr(a, hint)!r}"
        if a.read_only_hint:
            assert a.destructive_hint is False and a.idempotent_hint is True, t.name
