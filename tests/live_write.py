"""Write-path test against a real server, inside a temporary channel only the bot can see.

Usage: DISCORD_MCP_CONFIG=... python tests/live_write.py <profile>
Creates a hidden category-less text channel and forum, exercises send/edit/reply/react/pin/poll/thread/
forum/webhook/tag/close/purge, then deletes both channels (also on failure).
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

BOT = sys.argv[1] if len(sys.argv) > 1 else None


async def main():
    params = StdioServerParameters(command=sys.executable, args=["-m", "discord_mcp.server"], env=dict(os.environ))
    fails = 0
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            async def call(tool, expect_error=False, **args):
                nonlocal fails
                args.setdefault("bot", BOT)
                if tool in ("webhook_send", "webhook_info", "snowflake", "permissions_list"):
                    args.pop("bot")
                res = await s.call_tool(tool, args)
                text = "".join(getattr(c, "text", "") for c in res.content)
                ok = (not res.is_error) != expect_error
                fails += not ok
                print(f"{'OK  ' if ok else 'FAIL'} {tool} -> {text[:200]!r}", flush=True)
                try:
                    return json.loads(text) if not res.is_error else None
                except json.JSONDecodeError:
                    return None

            me = (await call("bot_info"))["user"]["id"]
            ch = await call("channel_create", name="mcp-selftest", topic="temporary, discord-mcp self test",
                            private_to=[me], reason="discord-mcp self test")
            fo = await call("channel_create", name="mcp-selftest-forum", type="forum", private_to=[me],
                            forum_tags=["Open", "Solved"], reason="discord-mcp self test")
            try:
                cid, fid = ch["id"], fo["id"]
                await call("permissions_explain", channel=cid, who="@everyone")
                m1 = await call("message_send", channel=cid, content="hello from discord-mcp",
                                embeds=[{"title": "Embed", "description": "desc", "color": 0x33AA55}])
                img = Path(tempfile.gettempdir()) / "mcp-selftest.txt"
                img.write_text("attachment body", encoding="utf-8")
                m2 = await call("message_send", channel=cid, content="reply with file", reply_to=m1["link"],
                                files=[str(img)], silent=True)
                await call("message_edit", message=m1["link"], content="hello (edited)")
                await call("reaction_add", message=m1["link"], emojis=["✅", "👀"])
                await call("reactions_list", message=m1["link"])
                await call("reaction_remove", message=m1["link"], emoji="👀")
                await call("message_pin", message=m1["link"])
                await call("pins_list", channel=cid)
                await call("message_pin", message=m1["link"], pin=False)
                d = Path(tempfile.gettempdir()) / "mcp-selftest-dl"
                await call("attachments_download", message=m2["link"], dest_dir=str(d))
                poll = await call("poll_create", channel=cid, question="Works?", answers=["✅ Yes", "No"],
                                  duration_hours=1)
                await call("poll_results", message=poll["link"])
                await call("poll_end", message=poll["link"])
                await call("message_send", channel=cid, content="buttons",
                           buttons=[{"label": "Docs", "url": "https://discord.com/developers/docs"},
                                    {"label": "Click", "custom_id": "mcp:test"}])
                th = await call("thread_create", channel=cid, name="selftest thread", message=m1["id"],
                                content="first in thread")
                await call("thread_read", thread=th["id"])
                await call("thread_modify", thread=th["id"], name="selftest thread renamed", slowmode=5)
                post = await call("forum_post", forum=fid, title="Selftest bug", content="it broke",
                                  tags=["Open"], files=[str(img)])
                await call("forum_threads", forum=fid, waiting_only=True)
                await call("link_open", link=post["link"])
                await call("thread_close", thread=post["id"], reply="Fixed, thanks!", tag="Solved",
                           remove_tags=["Open"], react="✅")
                await call("thread_read", thread=post["id"], limit=5)
                await call("forum_tags_set", forum=fid, tags=[{"name": "Open"}, {"name": "Solved", "emoji": "✅"},
                                                              {"name": "Duplicate"}])
                await call("channel_modify", channel=cid, topic="changed", slowmode=0)
                await call("channel_permissions_set", channel=cid, target="@everyone", deny=["add_reactions"])
                await call("channel_info", channel=cid)
                await call("typing_start", channel=cid)
                hook = await call("webhook_create", channel=cid, name="mcp-selftest-hook", reveal_url=True)
                wm = await call("webhook_send", webhook_url=hook["url"], content="via webhook", username="Tester")
                await call("webhook_send", webhook_url=hook["url"], content="via webhook (edited)",
                           edit_message_id=wm["id"])
                await call("webhook_info", webhook_url=hook["url"])
                await call("webhook_modify", webhook_id=hook["id"], delete=True)
                await call("messages_read", channel=cid, limit=20, contains="edited")
                await call("channel_export", channel=cid, path=str(d / "export.md"))
                await call("messages_purge", channel=cid, contains="buttons")
                await call("messages_purge", channel=cid, contains="buttons", dry_run=False)
                await call("message_delete", message=m2["link"])
                await call("wait_for_reply", channel=cid, timeout_seconds=3, poll_seconds=2)
                await call("gateway_start")
                await call("presence_set", status="online", activity="Testing discord-mcp")
                sent = await call("message_send", channel=cid, content="event please")
                ev = await call("events_read", types=["MESSAGE_CREATE"], channel=cid)
                print("   gateway saw our message:", any(e["message"]["id"] == sent["id"] for e in ev["events"]))
                ask = await call("ask_buttons", channel=cid, question="Timeout path", options=["A", "B"],
                                 timeout_seconds=3)
                print("   ask timed out as expected:", ask and ask["timed_out"])
                await call("presence_set", status="online")
                await call("gateway_status", stop=True)
                await call("message_send", expect_error=True, channel=cid, content="x" * 2001)
                await call("channel_info", expect_error=True, channel="no-such-channel-zz")
            finally:
                for c in (ch, fo):
                    if c:
                        await call("channel_delete", channel=c["id"], reason="discord-mcp self test done")
    print(f"failures: {fails}")
    sys.exit(1 if fails else 0)


asyncio.run(main())
