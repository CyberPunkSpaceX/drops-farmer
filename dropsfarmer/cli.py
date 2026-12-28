"""Command line entry point. `python -m dropsfarmer --help` for the menu."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from logging.handlers import RotatingFileHandler

from . import __version__
from .accounts import AccountBook, Crew
from .alerts import Alerts
from .config import Config, PlatformConfig, Store, load_config
from .extras import FreeGames, Steam
from .games import GameSettings, Skips, Turns
from .engine import Farmer, Platform, claimable, rank_campaigns
from .http import Http
from .status import Status, serve
from .util import fmt_minutes, now
from .vpn import Vpn
from .webapi import build_api

BANNER = r"""
   ___                    ___
  |   \ _ _ ___ _ __ ___ | __|_ _ _ _ _ __  ___ _ _
  | |) | '_/ _ \ '_ (_-< | _/ _` | '_| '  \/ -_) '_|
  |___/|_| \___/ .__/__/ |_|\__,_|_| |_|_|_\___|_|
               |_|        Twitch + Kick   v{v}
   "Watching streams so you don't have to."
"""


class ColorFormatter(logging.Formatter):
    COLORS = {"DEBUG": "\033[90m", "INFO": "\033[0m", "WARNING": "\033[33m",
              "ERROR": "\033[31m", "CRITICAL": "\033[41m"}

    def __init__(self, color: bool):
        super().__init__("%(asctime)s %(message)s", datefmt="%H:%M:%S")
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        key = record.name.split(".")[1] if record.name.count(".") >= 1 else ""
        platform = key.split(":")[0]
        tag = f"[{key}]" if platform in ("twitch", "kick") else ""
        if self.color and tag:
            color = "\033[35m" if platform == "twitch" else "\033[32m"
            tag = f"{color}[{key}]\033[0m"
        msg = super().format(record)
        if tag:
            head, _, rest = msg.partition(" ")
            msg = f"{head} {tag} {rest}"
        if self.color and record.levelname in self.COLORS:
            msg = f"{self.COLORS[record.levelname]}{msg}\033[0m"
        return msg


def setup_logging(config: Config, verbose: bool) -> None:
    level = logging.DEBUG if verbose else getattr(logging, config.log_level, logging.INFO)
    root = logging.getLogger("dropsfarmer")
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(level)
    console.setFormatter(ColorFormatter(sys.stdout.isatty() and os.environ.get("NO_COLOR") is None))
    root.addHandler(console)
    try:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(config.data_dir / "farmer.log", maxBytes=2_000_000, backupCount=3,
                                 encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(fh)
    except OSError:
        pass


def make_platforms(config: Config, which: str | None, account: str | None = None) -> list[Platform]:
    store = Store(config.data_dir)
    out: list[Platform] = []
    for name in ("twitch", "kick"):
        if which not in (None, name):
            continue
        if not (getattr(config, name).enabled or which == name):
            continue
        for acct in config.accounts_for(name) + AccountBook(store, config).cfgs(name):
            if account and acct.account != account:
                continue
            out.append(make_platform(name, acct, config, store))
    return out


def make_platform(name: str, acct: PlatformConfig, config: Config, store: Store) -> Platform:
    if name == "twitch":
        from .twitch import TwitchPlatform
        return TwitchPlatform(acct, config, store)
    from .kick import KickPlatform
    return KickPlatform(acct, config, store)


def _pcfg(config: Config, p: Platform):
    return p.cfg  # type: ignore[attr-defined]


def _token_action(farmer: Farmer):
    async def action(data: dict) -> str:
        account = await farmer.p.set_token(str(data.get("token", "")))  # type: ignore[attr-defined]
        logging.getLogger(f"dropsfarmer.{farmer.p.key}").info("New login received from the login page: %s", account)
        farmer.wake.set()   # stop napping, log in now
        return account
    return action


async def cmd_run(config: Config, which: str | None) -> int:
    platforms = make_platforms(config, which)
    if not platforms:
        print("Both platforms are disabled in config. A farmer with no mine. Bold.")
        return 1
    hook_http = Http(proxy=config.proxy)
    store = Store(config.data_dir)
    alerts = Alerts(store, hook_http, config.discord_webhook)
    skips = Skips(store)
    free = FreeGames(store, hook_http, alerts)
    status = Status(store)
    status.alerts, status.free = alerts, free
    games = GameSettings(store)
    status.games = games
    for name in ("twitch", "kick"):
        pc = getattr(config, name)
        status.config_games[name] = {"mode": "only" if pc.priority_only else "all",
                                     "priority": list(pc.priority), "exclude": list(pc.exclude),
                                     "order": pc.order, "take_turns": pc.take_turns}
    book, turns = AccountBook(store, config), Turns()
    crew = Crew(status, book, lambda name, acct: make_platform(name, acct, config, store),
                lambda p, cfg: Farmer(p, cfg, config, alerts, status, games, skips, store, turns),
                _token_action, show=bool(config.status_port))
    added = {(name, e["name"]) for name in book.data for e in book.data[name]}
    farmers = [crew.make_farmer(p, _pcfg(config, p)) for p in platforms]
    for f in farmers:
        crew.enlist(f, added=(f.p.name, f.p.account) in added)
    status.api = build_api(status, alerts, free, Steam(store, hook_http), skips, crew, Vpn(config.proxy))
    server = None
    if config.status_port:
        server = await serve(status, config.status_port)
    interactive = sys.stdin.isatty()
    if interactive:
        # log in one at a time so terminal prompts don't trample each other
        ready = []
        for m in farmers:
            try:
                await m.p.login(interactive=True)
                ready.append(m)
            except Exception as exc:
                logging.getLogger("dropsfarmer").error("%s login failed: %s", m.p.key, exc)
                await m.p.close()
                crew.farmers.pop(m.p.key, None)
        farmers = ready
        if not farmers:
            return 1
    # headless (Docker): each farmer logs in on its own and retries; the status page shows prompts

    loop = asyncio.get_running_loop()

    def _stop(*_: object) -> None:
        logging.getLogger("dropsfarmer").info("Shutting down. The streams will miss you (they won't).")
        crew.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _stop)
        except (NotImplementedError, RuntimeError):  # Windows
            pass
    stop_extras = asyncio.Event()
    # the free games feed only exists for the web page and its alerts
    extras = asyncio.ensure_future(free.run(stop_extras)) if config.status_port else None
    try:
        for m in farmers:
            crew.start(m)
        await crew.run()
    finally:
        stop_extras.set()
        if extras is not None:
            extras.cancel()
            await asyncio.gather(extras, return_exceptions=True)
        await alerts.flush()
        await hook_http.close()
        if server is not None:
            server.close()
    return 0


async def cmd_login(config: Config, which: str, account: str | None = None) -> int:
    for p in make_platforms(config, which, account):
        try:
            name = await p.login(interactive=True)
            print(f"{p.key}: logged in as {name}")
        finally:
            await p.close()
    return 0


async def cmd_logout(config: Config, which: str, account: str | None = None) -> int:
    for p in make_platforms(config, which, account):
        p.logout()  # type: ignore[attr-defined]
        print(f"{p.key}: saved login deleted.")
        await p.close()
    return 0


async def cmd_campaigns(config: Config, which: str | None, show_all: bool) -> int:
    for p in make_platforms(config, which):
        try:
            await p.login(interactive=False)
            campaigns = await p.fetch_campaigns()
        except Exception as exc:
            print(f"[{p.key}] failed: {exc}")
            await p.close()
            continue
        pcfg = GameSettings(Store(config.data_dir)).apply(p.name, _pcfg(config, p))
        ranked = rank_campaigns(campaigns, pcfg)
        ranked_ids = {c.id: i for i, c in enumerate(ranked)}
        shown = campaigns if show_all else [c for c in campaigns if c.active()]
        shown.sort(key=lambda c: (ranked_ids.get(c.id, 10_000), c.ends_at))
        print(f"\n=== {p.key.upper()} : {len(shown)} campaign(s) ===")
        for c in shown:
            mark = f"#{ranked_ids[c.id] + 1}" if c.id in ranked_ids else "  -"
            left = (c.ends_at - now()).total_seconds() / 60
            link = "" if c.linked else "  [NOT LINKED]"
            print(f"{mark:>4} {c.game_name} :: {c.name}  (ends in {fmt_minutes(left)}){link}")
            for d in c.drops:
                state = "claimed" if d.claimed else ("READY TO CLAIM" if d.claimable else
                                                     f"{fmt_minutes(d.current_minutes)}/{fmt_minutes(d.required_minutes)}")
                print(f"        - {d.name}: {state}")
        await p.close()
    return 0


async def cmd_claim(config: Config, which: str | None) -> int:
    for p in make_platforms(config, which):
        try:
            await p.login(interactive=False)
            m = Farmer(p, _pcfg(config, p), config)
            m.campaigns = await p.fetch_campaigns()
            pending = claimable(m.campaigns)
            n = await m.claim_all()
            print(f"[{p.key}] claimed {n} of {len(pending)} ready drop(s).")
        except Exception as exc:
            print(f"[{p.key}] failed: {exc}")
        finally:
            await p.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dropsfarmer", description="Twitch + Kick drops farmer with auto-claim.")
    ap.add_argument("-c", "--config", default="config.toml", help="path to config.toml")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="mine drops (default)")
    r.add_argument("platform", nargs="?", choices=["twitch", "kick"], help="only this platform")
    li = sub.add_parser("login", help="log in and save the token")
    li.add_argument("platform", choices=["twitch", "kick"])
    li.add_argument("--account", help="only this account (name from [[<platform>.accounts]])")
    lo = sub.add_parser("logout", help="forget a saved login")
    lo.add_argument("platform", choices=["twitch", "kick"])
    lo.add_argument("--account", help="only this account")
    c = sub.add_parser("campaigns", help="list campaigns, progress and what would be mined")
    c.add_argument("platform", nargs="?", choices=["twitch", "kick"])
    c.add_argument("--all", action="store_true", help="include upcoming campaigns")
    cl = sub.add_parser("claim", help="claim everything that's ready, then exit")
    cl.add_argument("platform", nargs="?", choices=["twitch", "kick"])
    args = ap.parse_args(argv)

    try:
        config = load_config(args.config)
    except Exception as exc:
        print(f"Config error: {exc}")
        return 2
    setup_logging(config, args.verbose)
    cmd = args.cmd or "run"
    if cmd == "run":
        print(BANNER.format(v=__version__))
    if sys.platform == "win32" and sys.version_info < (3, 14):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # curl_cffi needs it
    coro = {
        "run": lambda: cmd_run(config, getattr(args, "platform", None)),
        "login": lambda: cmd_login(config, args.platform, args.account),
        "logout": lambda: cmd_logout(config, args.platform, args.account),
        "campaigns": lambda: cmd_campaigns(config, args.platform, args.all),
        "claim": lambda: cmd_claim(config, args.platform),
    }[cmd]
    try:
        return asyncio.run(coro())
    except KeyboardInterrupt:
        print("\nInterrupted. Your drops will wait. Probably.")
        return 130
