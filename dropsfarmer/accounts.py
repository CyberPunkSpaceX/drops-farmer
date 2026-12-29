"""Accounts added on the Accounts page, on top of the ones in config.toml.

They're saved in accounts.json in the data volume and start or stop without a restart.
Each can have its own game list, so an EVE alt doesn't spend its evenings watching Rust."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from typing import Any, Callable

from .config import ACCOUNT_NAME, Config, PlatformConfig, Store, mask_proxy
from .engine import Farmer, Platform
from .games import _clean_list

log = logging.getLogger("dropsfarmer.accounts")
PLATFORMS = ("twitch", "kick")
MAX_ADDED = 10   # per platform
# Logins in config.toml belong to one account; an added account must never inherit them.
_LOGIN_KEYS = {"access_token", "session_token", "session_token_file", "cookies_file"}


class AccountBook:
    STORE_KEY = "accounts"

    def __init__(self, store: Store, config: Config):
        self.store = store
        self.config = config
        self.data: dict[str, list[dict[str, Any]]] = {p: [] for p in PLATFORMS}
        raw = store.load(self.STORE_KEY)
        for platform in PLATFORMS:
            for entry in raw.get(platform) or []:
                try:
                    self._insert(platform, entry.get("name", ""), entry.get("games") or [])
                except (ValueError, AttributeError) as exc:
                    log.warning("Ignoring a saved %s account: %s", platform, exc)

    def _insert(self, platform: str, name: Any, games: Any) -> dict[str, Any]:
        if platform not in PLATFORMS:
            raise ValueError("Pick Twitch or Kick.")
        name = str(name).strip().lower()
        if not ACCOUNT_NAME.match(name):
            raise ValueError("Use a short name with only letters, digits, - or _ (like eve-2).")
        taken = {a.account for a in self.config.accounts_for(platform)} | {e["name"] for e in self.data[platform]}
        if name in taken or name == "default":
            raise ValueError(f"There's already a {platform.capitalize()} account called {name}.")
        if len(self.data[platform]) >= MAX_ADDED:
            raise ValueError(f"That's the limit: {MAX_ADDED} added accounts per platform.")
        entry = {"name": name, "games": _clean_list(games)}
        self.data[platform].append(entry)
        return entry

    def _save(self) -> None:
        self.store.save(self.STORE_KEY, self.data)

    def add(self, platform: str, name: Any, games: Any) -> PlatformConfig:
        if platform in PLATFORMS and not getattr(self.config, platform).enabled:
            raise ValueError(f"{platform.capitalize()} is switched off in this farmer's config.toml.")
        name = re.sub(r"[^a-z0-9_-]+", "-", str(name).strip().lower()).strip("-_")[:32]   # "EVE 2" -> "eve-2"
        if not name and platform in PLATFORMS:
            taken = {a.account for a in self.config.accounts_for(platform)} | {e["name"] for e in self.data[platform]}
            name = next(n for n in (f"account-{i}" for i in range(2, 99)) if n not in taken)
        entry = self._insert(platform, name, games)
        self._save()
        return self.cfg(platform, entry)

    def remove(self, platform: str, name: str) -> None:
        left = [e for e in self.data.get(platform, []) if e["name"] != name]
        if platform not in PLATFORMS or len(left) == len(self.data[platform]):
            raise ValueError("Only accounts added on this page can be removed here.")
        self.data[platform] = left
        self._save()

    def set_games(self, platform: str, name: str, games: Any) -> list[str]:
        for e in self.data.get(platform, []):
            if e["name"] == name:
                e["games"] = _clean_list(games)
                self._save()
                return e["games"]
        raise ValueError("Only accounts added on this page have their own game list here.")

    def cfg(self, platform: str, entry: dict[str, Any]) -> PlatformConfig:
        base: PlatformConfig = getattr(self.config, platform)
        extra = {k: v for k, v in base.extra.items() if k not in _LOGIN_KEYS}
        return replace(base, account=entry["name"], extra=extra, own_games=list(entry["games"]))

    def cfgs(self, platform: str) -> list[PlatformConfig]:
        return [self.cfg(platform, e) for e in self.data[platform]]


class Crew:
    """The running farmers. Accounts can join and leave while the others keep working."""

    def __init__(self, status: Any, book: AccountBook, make_platform: Callable[[str, PlatformConfig], Platform],
                 make_farmer: Callable[[Platform, PlatformConfig], Farmer],
                 token_action: Callable[[Farmer], Any], show: bool = True):
        self.status, self.book, self.show = status, book, show
        self.make_platform, self.make_farmer, self.token_action = make_platform, make_farmer, token_action
        self.farmers: dict[str, Farmer] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.stopping = False
        self._changed = asyncio.Event()
        status.on_reselect.append(self.reselect)

    def reselect(self) -> None:
        for f in self.farmers.values():
            f.request_reselect()

    def enlist(self, f: Farmer, added: bool = False) -> None:
        self.farmers[f.p.key] = f
        if hasattr(f.p, "set_token"):
            self.status.actions[f"kick_token:{f.p.account}"] = self.token_action(f)
        if self.show:
            self.status.set(f.p.key, platform=f.p.name, account_name=f.p.account, added=added,
                            games=list(f.cfg.own_games), proxy=mask_proxy(getattr(f.p, "proxy", "")))

    def start(self, f: Farmer) -> None:
        self.tasks[f.p.key] = asyncio.ensure_future(f.run(interactive=False))
        self._changed.set()

    def stop(self) -> None:
        self.stopping = True
        for f in self.farmers.values():
            f.stop.set()

    async def run(self) -> None:
        """Until every farmer has finished."""
        while self.tasks:
            self._changed.clear()
            changed = asyncio.ensure_future(self._changed.wait())
            try:
                await asyncio.wait({changed, *self.tasks.values()}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                changed.cancel()
            for key, task in list(self.tasks.items()):
                if task.done():
                    del self.tasks[key]
                    if not task.cancelled() and task.exception():
                        logging.getLogger("dropsfarmer").error("%s farmer died: %s", key, task.exception())

    # ----- the Accounts page
    async def add(self, platform: str, name: Any, games: Any) -> str:
        if self.stopping:
            raise ValueError("The farmer is shutting down. Try again in a minute.")
        try:
            cfg = self.book.add(platform, name, games)
        except ValueError as exc:
            log.warning("Didn't add a %s account: %s", platform, exc)
            raise
        log.info("Added %s account %s. It needs a login next.", platform, cfg.account)
        f = self.make_farmer(self.make_platform(platform, cfg), cfg)
        self.enlist(f, added=True)
        self.start(f)
        return cfg.account

    async def remove(self, platform: str, name: str) -> None:
        self.book.remove(platform, name)
        log.info("Removed %s account %s.", platform, name)
        key = f"{platform}:{name}"
        f, task = self.farmers.pop(key, None), self.tasks.get(key)
        self.status.actions.pop(f"{platform}_token:{name}", None)
        if f is not None:
            f.stop.set()
            if task is not None:
                await asyncio.wait({task}, timeout=30)
                task.cancel()
            f.p.logout()   # type: ignore[attr-defined]
        self.status.platforms.pop(key, None)

    async def disconnect(self, platform: str, name: str) -> bool:
        """Log an account out but keep it on the list. False = still finishing up."""
        f = self.farmers.get(platform if name == "default" else f"{platform}:{name}")
        if f is None or not self.status.p(f.p.key).get("account"):
            raise ValueError("That account isn't logged in.")
        try:
            await asyncio.wait_for(f.disconnect().wait(), 40)   # a heartbeat takes about 20 seconds
        except asyncio.TimeoutError:
            return False
        return True

    async def set_games(self, platform: str, name: str, games: Any) -> None:
        saved = self.book.set_games(platform, name, games)
        key = f"{platform}:{name}"
        f = self.farmers.get(key)
        if f is not None:
            f.cfg = replace(f.cfg, own_games=saved)
            f.request_reselect()
            self.status.set(key, games=saved)
