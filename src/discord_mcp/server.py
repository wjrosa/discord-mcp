"""discord-mcp entry point: registers every tool module and runs the MCP server over stdio (default) or
streamable HTTP (`discord-mcp --http [--port 8765]`)."""
from __future__ import annotations

import argparse
import logging
import sys

from . import __version__
from . import (tools_channels, tools_guild, tools_integrations, tools_live, tools_members,  # noqa: F401
               tools_messages, tools_threads)
from .core import REGISTERED, TOOLSETS, config, mcp


def main() -> None:
    ap = argparse.ArgumentParser(prog="discord-mcp", description="MCP server for the Discord bot API")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--list-tools", action="store_true", help="print the registered tools and exit")
    ap.add_argument("--check", action="store_true", help="print configured profiles and exit")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if a.list_tools:
        by: dict[str, list[str]] = {}
        for name, ts in REGISTERED.items():
            by.setdefault(ts, []).append(name)
        for ts in TOOLSETS:
            if ts in by:
                print(f"{ts} ({len(by[ts])}): {', '.join(by[ts])}")
        print(f"total: {len(REGISTERED)}")
        return
    if a.check:
        for p in config.profiles.values():
            print(f"{p.name}: guild={p.guild_id} aliases={len(p.channels)} read_only={p.read_only}"
                  f"{' (default)' if p.name == config.default else ''}")
        for k, v in config.errors.items():
            print(f"{k}: BROKEN {v}")
        return
    if a.http:
        mcp.run(transport="streamable-http", host=a.host, port=a.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
