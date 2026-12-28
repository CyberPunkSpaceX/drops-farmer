"""Config loading. TOML in, dataclasses out."""

from __future__ import annotations

import json
import os
import tomllib
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any


ORDERS = ("priority", "soonest")


@dataclass
class PlatformConfig:
    enabled: bool = True
    # Games to mine, in priority order. Empty list = every game with an active campaign.
    priority: list[str] = field(default_factory=list)
    # If true, only games listed in `priority` are mined.
    priority_only: bool = False
    exclude: list[str] = field(default_factory=list)
    # Channels never to watch (login / slug).
    channel_blacklist: list[str] = field(default_factory=list)
    # Twitch: also mine campaigns whose game account isn't linked (you won't get the loot!).
    include_unlinked: bool = False
    # Skip drops that can no longer be finished before the campaign ends.
    skip_impossible: bool = True
    # Platform-specific extras (session tokens, GQL hash overrides...).
    extra: dict[str, Any] = field(default_factory=dict)
    # Which of your accounts this is ("default" when you only have one).
    account: str = "default"
    # Route this account's traffic through a proxy, e.g. a VPN container's HTTP proxy
    # ("http://vpn-main:8888") or SOCKS5 ("socks5h://host:1080"). Empty = general.proxy.
    proxy: str = ""
    # Set for accounts with their own game list: farm only these, whatever /games says.
    own_games: list[str] = field(default_factory=list)
    # "priority" = your game order first; "soonest" = whatever expires first, if it can still be finished.
    order: str = "priority"
    # Accounts on this platform farm a game one after another instead of all at once.
    take_turns: bool = False

    def __post_init__(self) -> None:
        if self.order not in ORDERS:
            raise ValueError(f"order must be one of {ORDERS}, not {self.order!r}")

    def wants_game(self, game_name: str) -> bool:
        name = _norm(game_name)
        if any(name == _norm(g) for g in self.exclude):
            return False
        if self.priority_only:
            return any(name == _norm(g) for g in self.priority)
        return True

    def game_rank(self, game_name: str) -> int:
        name = _norm(game_name)
        for i, g in enumerate(self.priority):
            if name == _norm(g):
                return i
        return len(self.priority)


def _norm(name: str) -> str:
    """Game names match ignoring case and punctuation: 'THE FINALS' == 'The Finals'."""
    return re.sub(r"[^a-z0-9]+", "", name.casefold())


@dataclass
class Config:
    data_dir: Path = Path("data")
    refresh_minutes: float = 15.0      # how often to refetch campaigns while watching
    idle_minutes: float = 5.0          # nap length when there's nothing to mine
    stall_minutes: float = 45.0        # no progress for this long -> ditch the channel
    log_level: str = "INFO"
    discord_webhook: str = ""
    proxy: str = ""
    status_port: int = 0               # 0 = no status page
    twitch: PlatformConfig = field(default_factory=PlatformConfig)
    kick: PlatformConfig = field(default_factory=PlatformConfig)
    # every account to farm, per platform; filled by load_config (one "default" if none listed)
    accounts: dict[str, list[PlatformConfig]] = field(default_factory=dict)

    def accounts_for(self, platform: str) -> list[PlatformConfig]:
        return self.accounts.get(platform) or [getattr(self, platform)]


_PLATFORM_KEYS = {"enabled", "priority", "priority_only", "exclude", "channel_blacklist",
                  "include_unlinked", "skip_impossible", "proxy", "order", "take_turns"}
ACCOUNT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def _platform(raw: dict[str, Any]) -> PlatformConfig:
    known = {k: v for k, v in raw.items() if k in _PLATFORM_KEYS}
    extra = {k: v for k, v in raw.items() if k not in _PLATFORM_KEYS and k != "accounts"}
    return PlatformConfig(**known, extra=extra)


def _accounts(platform: str, raw: dict[str, Any], base: PlatformConfig) -> list[PlatformConfig]:
    """[[twitch.accounts]] entries inherit the platform's settings and may override any of them."""
    entries = raw.get("accounts") or []
    if not entries:
        return [base]
    out: list[PlatformConfig] = []
    seen: set[str] = set()
    for entry in entries:
        name = str(entry.get("name", "")).strip().lower()
        if not ACCOUNT_NAME.match(name):
            raise ValueError(f"[[{platform}.accounts]] needs a name of lowercase letters, digits, "
                             f"'-' or '_' (got {entry.get('name')!r})")
        if name in seen:
            raise ValueError(f"Two {platform} accounts are both called {name!r}")
        seen.add(name)
        known = {k: v for k, v in entry.items() if k in _PLATFORM_KEYS}
        extra = {**base.extra, **{k: v for k, v in entry.items() if k not in _PLATFORM_KEYS and k != "name"}}
        acct = replace(base, **known, extra=extra, account=name)
        if acct.enabled:
            out.append(acct)
    return out


def mask_proxy(proxy: str) -> str:
    """Hide credentials in a proxy URL before it goes anywhere visible."""
    return re.sub(r"//[^/@]*@", "//***@", proxy or "")


def load_config(path: str | os.PathLike | None) -> Config:
    raw: dict[str, Any] = {}
    base = Path.cwd()
    if path:
        p = Path(path)
        if p.exists():
            with p.open("rb") as fh:
                raw = tomllib.load(fh)
            base = p.resolve().parent
        elif str(path) != "config.toml":
            raise FileNotFoundError(f"Config file not found: {p}")
    general = raw.get("general", {})
    data_dir = Path(os.environ.get("DROPSFARMER_DATA_DIR") or general.get("data_dir", "data"))
    if not data_dir.is_absolute():
        data_dir = base / data_dir
    twitch = _platform(raw.get("twitch", {}))
    kick = _platform(raw.get("kick", {}))
    return Config(
        data_dir=data_dir,
        refresh_minutes=float(general.get("refresh_minutes", 15)),
        idle_minutes=float(general.get("idle_minutes", 5)),
        stall_minutes=float(general.get("stall_minutes", 45)),
        log_level=str(general.get("log_level", "INFO")).upper(),
        discord_webhook=str(general.get("discord_webhook", "")),
        proxy=str(os.environ.get("DROPSFARMER_PROXY") or general.get("proxy", "")),
        status_port=int(os.environ.get("DROPSFARMER_STATUS_PORT") or general.get("status_port", 0)),
        twitch=twitch,
        kick=kick,
        accounts={"twitch": _accounts("twitch", raw.get("twitch", {}), twitch),
                  "kick": _accounts("kick", raw.get("kick", {}), kick)},
    )


class Store:
    """Tiny JSON file store for tokens. Lives in data_dir, which you should not commit."""

    def __init__(self, data_dir: Path):
        self.dir = data_dir

    def _path(self, name: str) -> Path:
        return self.dir / f"{name}.json"

    def load(self, name: str) -> dict[str, Any]:
        p = self._path(name)
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def save(self, name: str, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self._path(name)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), "utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(p)

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)
