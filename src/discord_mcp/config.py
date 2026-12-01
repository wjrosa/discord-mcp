"""Bot profiles: which token, which default server, which channel aliases.

Simple setup: DISCORD_TOKEN (+ optional DISCORD_GUILD_ID) gives one profile named "default".

Several bots: point DISCORD_MCP_CONFIG at a JSON file:

    {
      "default": "game1",
      "profiles": {
        "game1": {
          "token_env": "GAME1_DISCORD_TOKEN",          # or "token_file": "path/with/only/the/token"
          "env_file": "C:/game1/.env", "env_key": "DISCORD_BOT_TOKEN",   # or read KEY=value from a .env
          "guild_id": "123456789012345678",
          "channels": {"deploys": "123...", "bugs": "456..."},  # aliases usable wherever a channel is asked
          "read_only": false
        }
      }
    }

Tokens are never returned by any tool.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass
class Profile:
    name: str
    token: str = field(repr=False)
    guild_id: str | None = None
    channels: dict[str, str] = field(default_factory=dict)
    read_only: bool = False
    description: str = ""


def _read_env_file(path: Path, key: str) -> str | None:
    if not path.exists():
        raise ConfigError(f"env_file {path} does not exist")
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:]
        k, v = line.split("=", 1)
        if k.strip() == key:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            return v or None
    return None


def _token_for(name: str, spec: dict, base: Path) -> str:
    def rel(p: str) -> Path:
        q = Path(os.path.expandvars(os.path.expanduser(p)))
        return q if q.is_absolute() else base / q

    tok = None
    if spec.get("token_env"):
        tok = os.environ.get(spec["token_env"])
    if not tok and spec.get("env_file"):
        tok = _read_env_file(rel(spec["env_file"]), spec.get("env_key", "DISCORD_TOKEN"))
    if not tok and spec.get("token_file"):
        p = rel(spec["token_file"])
        if p.exists():
            tok = p.read_text(encoding="utf-8-sig").strip()
    if not tok and spec.get("token"):
        tok = spec["token"]
    if not tok:
        raise ConfigError(f"profile {name!r}: no token found (token_env / env_file+env_key / token_file / token)")
    tok = tok.strip()
    if tok.lower().startswith("bot "):
        tok = tok[4:].strip()
    return tok


class Config:
    def __init__(self) -> None:
        self.profiles: dict[str, Profile] = {}
        self.errors: dict[str, str] = {}
        self.default: str | None = None
        self.load()

    def load(self) -> None:
        self.profiles.clear()
        self.errors.clear()
        path = os.environ.get("DISCORD_MCP_CONFIG")
        if path:
            p = Path(os.path.expandvars(os.path.expanduser(path)))
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
            except Exception as e:  # noqa: BLE001
                raise ConfigError(f"cannot read DISCORD_MCP_CONFIG {p}: {e}") from e
            for name, spec in (data.get("profiles") or {}).items():
                try:
                    self.profiles[name] = Profile(
                        name=name,
                        token=_token_for(name, spec, p.parent),
                        guild_id=str(spec["guild_id"]) if spec.get("guild_id") else None,
                        channels={k.lower().lstrip("#"): str(v) for k, v in (spec.get("channels") or {}).items()},
                        read_only=bool(spec.get("read_only", False)),
                        description=spec.get("description", ""),
                    )
                except ConfigError as e:
                    # One broken profile must not take the others down.
                    self.errors[name] = str(e)
            self.default = data.get("default")
        tok = os.environ.get("DISCORD_TOKEN") or os.environ.get("DISCORD_BOT_TOKEN")
        if tok and "default" not in self.profiles:
            self.profiles["default"] = Profile(
                name="default",
                token=tok.strip().removeprefix("Bot ").strip(),
                guild_id=os.environ.get("DISCORD_GUILD_ID") or None,
            )
        override = os.environ.get("DISCORD_MCP_DEFAULT_PROFILE")
        self.require_bot = (override or "").lower() == "none"
        if self.require_bot:
            # Several bots and no safe default: every call must name its bot.
            self.default = None
            return
        if override and override in self.profiles:
            self.default = override
        if not self.default or self.default not in self.profiles:
            self.default = next(iter(self.profiles), None)

    def get(self, name: str | None) -> Profile:
        if not self.profiles:
            hint = "; ".join(f"{k}: {v}" for k, v in self.errors.items())
            raise ConfigError("No Discord bot configured. Set DISCORD_TOKEN or DISCORD_MCP_CONFIG." +
                              (f" Broken profiles: {hint}" if hint else ""))
        key = name or self.default
        if key is None and getattr(self, "require_bot", False):
            raise ConfigError(f"pass `bot` (no default bot here); profiles: {sorted(self.profiles)}")
        if key not in self.profiles:
            if key in self.errors:
                raise ConfigError(f"profile {key!r} is broken: {self.errors[key]}")
            raise ConfigError(f"unknown bot profile {key!r}; known: {sorted(self.profiles)}")
        return self.profiles[key]
