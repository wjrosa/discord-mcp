"""Read-only smoke test against real Discord servers over MCP stdio.

Usage: DISCORD_MCP_CONFIG=... python tests/live_readonly.py [profile ...]
Starts the server with DISCORD_MCP_READ_ONLY=1, so nothing can be changed, and calls the read tools on
every profile given (default: all configured).
"""
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters, stdio_client


async def main():
    env = dict(os.environ) | {"DISCORD_MCP_READ_ONLY": "1"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "discord_mcp.server"], env=env)
    fails = 0
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            print(f"{len(tools)} tools in read-only mode; message_send present: {'message_send' in tools}")

            async def call(tool, **args):
                nonlocal fails
                res = await s.call_tool(tool, args)
                text = "".join(getattr(c, "text", "") for c in res.content)
                ok = not res.is_error
                fails += not ok
                print(f"{'OK  ' if ok else 'FAIL'} {tool} {json.dumps(args)[:80]} -> {text[:160]!r}", flush=True)
                try:
                    return json.loads(text) if ok else None
                except json.JSONDecodeError:
                    return None

            prof = await call("bot_profiles")
            names = sys.argv[1:] or [p["name"] for p in prof["profiles"]]
            for n in names:
                print(f"=== {n}")
                await call("bot_info", bot=n)
                ov = await call("guild_overview", bot=n)
                await call("channels_list", bot=n, type="forum")
                await call("roles_list", bot=n)
                ch = await call("channels_list", bot=n, type="text")
                first_text = next((c["id"] for grp in (ch or {}).get("tree", []) for c in grp["channels"]
                                   if c.get("last_message_id")), None)
                if first_text:
                    msgs = await call("messages_read", bot=n, channel=first_text, limit=5)
                    if msgs and msgs["messages"]:
                        await call("link_open", bot=n, link=msgs["messages"][-1]["link"], context=2)
                    await call("permissions_explain", bot=n, channel=first_text, who="me")
                await call("threads_list", bot=n)
                forums = await call("channels_list", bot=n, type="forum")
                for grp in (forums or {}).get("tree", []):
                    for f in grp["channels"][:1]:
                        ft = await call("forum_threads", bot=n, forum=f["id"], limit=5)
                        if ft and ft["threads"]:
                            await call("thread_read", bot=n, thread=ft["threads"][0]["id"], limit=5)
                await call("events_list", bot=n)
                await call("invites_list", bot=n)
                await call("webhooks_list", bot=n)
                await call("emojis_list", bot=n)
                await call("audit_log", bot=n, limit=5)
                await call("members_search", bot=n, query="a", limit=3)
                await call("pins_list", bot=n, channel=first_text) if first_text else None
                await call("commands_list", bot=n)
                await call("discord_api", bot=n, method="GET", path="/users/@me")
            await call("snowflake", value="3d")
    print(f"failures: {fails}")
    sys.exit(1 if fails else 0)


asyncio.run(main())
