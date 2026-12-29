"""The platform-agnostic brain: pick a campaign, find a channel, watch, claim, repeat until heat death."""

from __future__ import annotations

import abc
import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from .alerts import Alert
from .config import Config, PlatformConfig
from .util import FAR_FUTURE, FAR_PAST, fmt_minutes, jitter, now, sleep_or_stop


# --------------------------------------------------------------------------- models

# A trial watch for campaigns the platform hides from us
SCOUT_MINUTES = 8.0
SCOUT_CHECK_MINUTES = 2.0
SCOUT_AGAIN_HOURS = 3.0


@dataclass
class Drop:
    id: str
    name: str
    required_minutes: float
    current_minutes: float = 0.0
    claimed: bool = False
    claimable: bool = False          # earned and waiting for a claim click
    claim_ref: Any = None            # whatever the platform needs to claim it
    starts_at: datetime = FAR_PAST
    ends_at: datetime = FAR_FUTURE
    preconditions: list[str] = field(default_factory=list)
    image: str = ""                  # picture of the loot, for the web pages
    needs_sub: bool = False          # bought with a sub, so watching can't earn it

    @property
    def remaining_minutes(self) -> float:
        return max(0.0, self.required_minutes - self.current_minutes)

    @property
    def done(self) -> bool:
        return self.claimed or self.claimable or self.remaining_minutes <= 0


@dataclass
class Campaign:
    platform: str
    id: str
    name: str
    game_id: str
    game_name: str
    game_slug: str = ""
    starts_at: datetime = FAR_PAST
    ends_at: datetime = FAR_FUTURE
    linked: bool = True
    link_url: str = ""
    image: str = ""                  # game box art, for the web pages
    channels: list[str] = field(default_factory=list)   # empty = any channel in the game
    drops: list[Drop] = field(default_factory=list)
    raw: Any = None

    def active(self, at: datetime | None = None) -> bool:
        at = at or now()
        return self.starts_at <= at < self.ends_at

    def drop(self, drop_id: str) -> Drop | None:
        return next((d for d in self.drops if d.id == drop_id), None)

    def earnable_drops(self, at: datetime | None = None, skip_impossible: bool = True) -> list[Drop]:
        at = at or now()
        by_id = {d.id: d for d in self.drops}
        out = []
        for d in self.drops:
            if d.done or not (d.starts_at <= at < d.ends_at):
                continue
            # chained drops only start counting once their prerequisites are claimed
            if any(p in by_id and not by_id[p].claimed for p in d.preconditions):
                continue
            if skip_impossible:
                minutes_left = (min(d.ends_at, self.ends_at) - at).total_seconds() / 60
                if d.remaining_minutes > minutes_left:
                    continue
            out.append(d)
        return out

    def next_drop(self, at: datetime | None = None, skip_impossible: bool = True) -> Drop | None:
        drops = self.earnable_drops(at, skip_impossible)
        return min(drops, key=lambda d: d.remaining_minutes) if drops else None

    def finishable(self, at: datetime | None = None) -> bool:
        """Can every reward that's left still be earned before it expires?"""
        at = at or now()
        by_id = {d.id: d for d in self.drops}

        def needed(d: Drop, path: frozenset[str] = frozenset()) -> float:
            if d.done or d.id in path:
                return 0.0
            before = [needed(by_id[p], path | {d.id}) for p in d.preconditions if p in by_id]
            return d.remaining_minutes + max(before, default=0.0)   # chained drops run one after another
        return all(needed(d) <= (min(d.ends_at, self.ends_at) - max(at, d.starts_at)).total_seconds() / 60
                   for d in self.drops if not d.done)

    @property
    def minutes_total(self) -> float:
        return sum(d.current_minutes for d in self.drops)


@dataclass
class Channel:
    id: str
    login: str
    display_name: str = ""
    game_id: str = ""
    game_name: str = ""
    viewers: int = 0
    stream_id: str = ""
    live: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.display_name or self.login


# --------------------------------------------------------------------------- platform API

class LoginRequired(Exception):
    """Raised by a platform when it has no (valid) login. The farmer goes back to logging in."""


class Platform(abc.ABC):
    """Everything the engine needs from a streaming site."""

    name: str = "platform"
    heartbeat_seconds: float = 20.0
    # set by the farmer; platforms call it to show a login prompt (or None to clear it)
    on_login_prompt: Any = None
    # can login() finish without a terminal? (Twitch's device code can; Kick's paste prompt can't)
    headless_login: bool = False
    account: str = "default"
    # games the farmer wants, set before each fetch_campaigns(): lets a platform go looking
    # for campaigns itself when its campaign list is hidden
    discovery_games: list[str] = []

    @property
    def key(self) -> str:
        """Unique per account: 'twitch' for the default account, 'twitch:alt' for others."""
        return self.name if self.account == "default" else f"{self.name}:{self.account}"

    @property
    def store_key(self) -> str:
        # the default account keeps the original file names, so upgrades keep their logins
        return self.name if self.account == "default" else f"{self.name}-{self.account}"
    probe_minutes: float = 5.0   # how often probe_progress() is called while watching

    @abc.abstractmethod
    async def login(self, interactive: bool = True) -> str:
        """Make sure we're authenticated; returns the account name."""

    @abc.abstractmethod
    async def fetch_campaigns(self) -> list[Campaign]:
        ...

    @abc.abstractmethod
    async def claim(self, campaign: Campaign, drop: Drop) -> bool:
        ...

    @abc.abstractmethod
    async def find_channels(self, campaign: Campaign) -> list[Channel]:
        """Live channels where `campaign` can progress, best first."""

    @abc.abstractmethod
    async def check_channel(self, channel: Channel, campaign: Campaign) -> bool:
        """Still live, still the right game?"""

    @abc.abstractmethod
    async def start_watching(self, channel: Channel) -> None:
        ...

    @abc.abstractmethod
    async def heartbeat(self, channel: Channel) -> bool:
        """One 'I am totally watching this' ping. False = something's wrong."""

    @abc.abstractmethod
    async def stop_watching(self) -> None:
        ...

    async def probe_progress(self, channel: Channel, campaign: Campaign) -> float | None:
        """Return the minutes accumulated for this campaign (or current drop); None if unknown."""
        return None

    async def scout_channels(self, game: str) -> list[Channel]:
        """Channels worth a short trial, for platforms that can hide a game's campaigns from us."""
        return []

    async def scout_minutes(self, game: str) -> dict[str, float]:
        """Minutes earned per unfinished campaign of this game, straight from the platform."""
        return {}

    def scouted(self, campaign_id: str) -> None:
        """A trial on this game's channels earned minutes for this campaign."""

    async def forget(self) -> None:
        """Drop this account's login, in memory and on disk."""

    async def close(self) -> None:
        await self.stop_watching()


# --------------------------------------------------------------------------- selection

def rank_campaigns(campaigns: list[Campaign], cfg: PlatformConfig,
                   at: datetime | None = None) -> list[Campaign]:
    """Campaigns worth mining, best first: config priority, then whichever ends soonest.

    With order = "soonest" the end date decides. Campaigns that can only be finished in part
    come after all the ones that can be finished completely."""
    at = at or now()
    picked = []
    for c in campaigns:
        if not c.active(at) or not cfg.wants_game(c.game_name):
            continue
        if not c.linked and not cfg.include_unlinked:
            continue
        if c.next_drop(at, cfg.skip_impossible) is None:
            continue
        picked.append(c)
    if cfg.order == "soonest":
        return sorted(picked, key=lambda c: (not c.finishable(at), c.ends_at, cfg.game_rank(c.game_name), c.name))
    return sorted(picked, key=lambda c: (cfg.game_rank(c.game_name), c.ends_at, c.name))


def channel_url(platform: str, login: str) -> str:
    site = {"twitch": "https://www.twitch.tv", "kick": "https://kick.com"}.get(platform)
    return f"{site}/{quote(login)}" if site else ""


def campaign_links(c: Campaign) -> dict[str, str]:
    """Where a human would go to watch for, or claim, this campaign."""
    site = {"twitch": "https://www.twitch.tv", "kick": "https://kick.com"}.get(c.platform)
    if not site:
        return {"watch_url": "", "claim_url": ""}
    if c.channels:
        watch = f"{site}/{quote(c.channels[0])}"
    elif c.game_slug:
        watch = (f"{site}/directory/category/{quote(c.game_slug)}?filter=drops" if c.platform == "twitch"
                 else f"{site}/category/{quote(c.game_slug)}")
    else:
        watch = site
    return {"watch_url": watch, "claim_url": f"{site}/drops/inventory"}


def inventory_rows(campaigns: list[Campaign], ranked: list[Campaign], cfg: PlatformConfig,
                   at: datetime | None = None, skipped: set[str] | frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """Every current or upcoming campaign with per-drop progress, for the /inventory page."""
    at = at or now()
    order = {c.id: i for i, c in enumerate(ranked)}
    rows = []
    for c in campaigns:
        if c.ends_at <= at:
            continue
        state = "active" if c.active(at) else "upcoming"
        if state == "active" and all(d.claimed for d in c.drops):
            state = "finished"
        if c.id in order:
            why = ""
        elif c.id in skipped:
            why = "skipped by you"
        elif state != "active":
            why = state
        elif not cfg.wants_game(c.game_name):
            why = "game not picked"
        elif not c.linked and not cfg.include_unlinked:
            why = "account not linked"
        elif any(d.needs_sub and not d.claimed for d in c.drops) and \
                all(d.claimed or d.needs_sub for d in c.drops):
            why = "needs a paid or gifted sub, watching can't earn it"
        else:
            why = "nothing left to earn"
        rows.append({
            "id": c.id, "game": c.game_name, "name": c.name, "state": state, "image": c.image,
            "linked": c.linked, "link_url": c.link_url, "rank": order.get(c.id), "skip_reason": why,
            "picked": cfg.wants_game(c.game_name), "skipped": c.id in skipped, **campaign_links(c),
            "starts": c.starts_at.isoformat(timespec="minutes") if c.starts_at.year > 1971 else "",
            "ends": c.ends_at.isoformat(timespec="minutes") if c.ends_at.year < 9000 else "",
            "drops": [{"name": d.name, "minutes": round(d.current_minutes, 1),
                       "required": round(d.required_minutes, 1), "claimed": d.claimed,
                       "claimable": d.claimable, "image": d.image} for d in c.drops]})
    rows.sort(key=lambda r: (r["rank"] if r["rank"] is not None else 10_000, r["state"] != "active", r["ends"] or "~"))
    return rows


def claimable(campaigns: list[Campaign]) -> list[tuple[Campaign, Drop]]:
    return [(c, d) for c in campaigns for d in c.drops if d.claimable and not d.claimed]


# --------------------------------------------------------------------------- the farmer

class Farmer:
    def __init__(self, platform: Platform, cfg: PlatformConfig, config: Config,
                 notifier: Any = None, status: Any = None, games: Any = None, skips: Any = None,
                 seen: Any = None, turns: Any = None):
        self.p = platform
        self.turns = turns            # games.Turns shared by all farmers, or None
        self.status = status
        self.cfg = cfg
        self.config = config
        self.log = logging.getLogger(f"dropsfarmer.{platform.key}")
        self.notifier = notifier      # alerts.Alerts, or None
        self.skips = skips            # games.Skips, or None
        self.seen = seen              # Store remembering which campaigns were already announced
        self._login_alerted = False
        self.stop = asyncio.Event()
        self.campaigns: list[Campaign] = []
        self.bad_channels: dict[str, float] = {}   # login -> monotonic time it's banned until
        self.current: Channel | None = None
        self._scout_after: dict[str, float] = {}   # game -> when it may be scouted again
        self._warned_unlinked: set[str] = set()
        self._disconnecting = False
        self.disconnected = asyncio.Event()   # set once a requested disconnect is done
        self.wake = asyncio.Event()   # set when new credentials arrive (e.g. from the login page)
        self.games = games            # GameSettings from the /games page, or None
        self.reselect = asyncio.Event()   # set when game picks change or "refresh now" is pressed
        # (channel login, last progress value, monotonic time it last moved). Kept across
        # watch() calls: those end every refresh_minutes, which is shorter than stall_minutes,
        # so a per-call tracker could never notice a channel that stopped paying out.
        self._stall: tuple[str, float, float] | None = None

    def pcfg(self) -> PlatformConfig:
        """This account's settings with the /games page picks applied."""
        return self.games.apply(self.p.name, self.cfg) if self.games is not None else self.cfg

    def request_reselect(self) -> None:
        self.reselect.set()

    async def _nap(self, seconds: float) -> bool:
        """Sleep until the timeout, a stop, or a reselect request. True if stopping."""
        stop_task = asyncio.ensure_future(self.stop.wait())
        re_task = asyncio.ensure_future(self.reselect.wait())
        try:
            await asyncio.wait({stop_task, re_task}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop_task.cancel()
            re_task.cancel()
        return self.stop.is_set()

    # ----- helpers
    def _st(self, **fields: Any) -> None:
        if self.status is not None:
            self.status.set(self.p.key, **fields)

    def _ranked(self, cfg: PlatformConfig) -> list[Campaign]:
        skipped = self.skips.ids() if self.skips is not None else set()
        return rank_campaigns([c for c in self.campaigns if c.id not in skipped], cfg)

    def _alert(self, event: str, title: str, text: str, url: str = "", image: str = "") -> None:
        if self.notifier is not None:
            self.notifier.notify(Alert(event, title, text, url, image))

    def _alert_login(self) -> None:
        """Once per lost login, not on every retry."""
        if not self._login_alerted:
            self._login_alerted = True
            self._alert("login", f"{self.p.key} needs you to log in",
                        "The farmer lost its login and has stopped farming there. Open the farmer's "
                        "Accounts page to log in again.")

    def _announce_new(self) -> None:
        """Alert about campaigns that just went live for picked games. The very first look at a
        platform only takes notes, or you'd be told about every drop on the site at once."""
        if self.seen is None or self.notifier is None:
            return
        cfg = self.pcfg()
        data = self.seen.load("campaigns_seen")   # shared by all accounts on the platform
        known = data.get(self.p.name)
        skipped = self.skips.ids() if self.skips is not None else set()
        live = [c for c in self.campaigns if c.active()]
        fresh = [c for c in live if c.id not in (known or [])]
        if not fresh:
            return
        data[self.p.name] = ((known or []) + [c.id for c in fresh])[-2000:]
        self.seen.save("campaigns_seen", data)
        if known is None:
            return
        for c in fresh:
            if c.id in skipped or not cfg.wants_game(c.game_name) or cfg.game_rank(c.game_name) >= len(cfg.priority) \
                    or all(d.claimed for d in c.drops):
                continue
            loot = "\n".join(f"• {d.name} ({fmt_minutes(d.required_minutes)})" for d in c.drops[:12])
            link = "" if c.linked else f"\n\nLink your game account first: {c.link_url or 'see the campaign page'}"
            self._alert("new_campaign", f"New {self.p.name.title()} drop: {c.game_name}",
                        f"{c.name}\n{loot}{link}", campaign_links(c)["watch_url"],
                        c.image.replace("{width}", "144").replace("{height}", "192"))

    def _publish_campaigns(self) -> None:
        if self.status is None:
            return
        cfg = self.pcfg()
        rows = []
        ranked = self._ranked(cfg)
        for c in ranked:
            d = c.next_drop(skip_impossible=cfg.skip_impossible)
            rows.append({"game": c.game_name, "name": c.name,
                         "progress": f"{d.name}: {fmt_minutes(d.current_minutes)}/{fmt_minutes(d.required_minutes)}" if d else "-",
                         "ends": c.ends_at.strftime("%Y-%m-%d %H:%M UTC")})
        self._st(campaigns=rows, inventory=inventory_rows(
            self.campaigns, ranked, cfg, skipped=self.skips.ids() if self.skips is not None else set()))

    def _is_bad(self, login: str) -> bool:
        until = self.bad_channels.get(login.casefold())
        if until is None:
            return False
        if time.monotonic() >= until:
            del self.bad_channels[login.casefold()]
            return False
        return True

    def mark_bad(self, login: str, minutes: float = 60) -> None:
        self.bad_channels[login.casefold()] = time.monotonic() + minutes * 60

    async def refresh(self) -> list[Campaign]:
        cfg = self.pcfg()
        self.p.discovery_games = [g for g in cfg.priority if cfg.wants_game(g)]
        self.campaigns = await self.p.fetch_campaigns()
        for c in self.campaigns:
            if c.active() and not c.linked and c.id not in self._warned_unlinked \
                    and self.pcfg().wants_game(c.game_name) and c.next_drop() is not None:
                self._warned_unlinked.add(c.id)
                self.log.warning("Campaign '%s' (%s) needs a linked game account. Link it here "
                                 "or the loot goes straight to the void: %s",
                                 c.name, c.game_name, c.link_url or "(no link given)")
        await self.claim_all()
        self._announce_new()
        self._publish_campaigns()
        return self.campaigns

    async def claim_all(self) -> int:
        count = 0
        for campaign, drop in claimable(self.campaigns):
            try:
                ok = await self.p.claim(campaign, drop)
            except Exception as exc:  # claiming should never crash the farm
                self.log.error("Claim of '%s' blew up: %s", drop.name, exc)
                ok = False
            if ok:
                drop.claimed = True
                drop.claimable = False
                count += 1
                self.log.info("🎁 CLAIMED '%s' from %s (%s). Another trinket for the hoard.",
                              drop.name, campaign.name, campaign.game_name)
                if self.status is not None:
                    self.status.claimed(self.p.key, drop.name, campaign.name, campaign.game_name,
                                        drop.image)
                self._alert("claimed", f"Claimed: {drop.name}",
                            f"{campaign.game_name}: {campaign.name} ({self.p.key})",
                            campaign_links(campaign)["claim_url"], drop.image)
            else:
                self.log.warning("Couldn't claim '%s' yet. Will try again later.", drop.name)
        return count

    # ----- main loop
    async def _wait_for_credentials(self, seconds: float) -> bool:
        """Nap until new credentials arrive, the timeout passes, or we're told to stop.
        Returns True if stopping."""
        self.wake.clear()
        stop_task = asyncio.ensure_future(self.stop.wait())
        wake_task = asyncio.ensure_future(self.wake.wait())
        try:
            await asyncio.wait({stop_task, wake_task}, timeout=seconds,
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop_task.cancel()
            wake_task.cancel()
        return self.stop.is_set()

    async def _login(self, interactive: bool) -> str | None:
        while not self.stop.is_set():
            self._st(state="logging in")
            login = asyncio.ensure_future(self.p.login(interactive=interactive or self.p.headless_login))
            stopper = asyncio.ensure_future(self.stop.wait())
            try:
                await asyncio.wait({login, stopper}, return_when=asyncio.FIRST_COMPLETED)
                if not login.done():   # stopping in the middle of a login (e.g. waiting on a Twitch code)
                    login.cancel()
                    return None
                stopper.cancel()
                return login.result()
            except asyncio.CancelledError:
                login.cancel()
                raise
            except Exception as exc:
                stopper.cancel()
                self.log.error("Login failed: %s (retrying in 10 minutes, or as soon as you log "
                               "in on the status page)", exc)
                self._st(state="needs login", error=str(exc))
                self._alert_login()
                if await self._wait_for_credentials(600):
                    return None
        return None

    async def run(self, interactive: bool = False) -> None:
        if self.status is not None:
            def on_prompt(prompt: Any) -> None:
                self._st(login=prompt)
                if prompt:
                    self._alert_login()
            self.p.on_login_prompt = on_prompt
        try:
            while not self.stop.is_set():
                account = await self._login(interactive)
                if account is None:
                    return
                self.log.info("Logged in as %s. Let the grind begin.", account)
                self._st(state="running", account=account, login=None, error="")
                self._login_alerted = False
                await self._mine()
        finally:
            self._release()
            await self.p.close()

    def disconnect(self) -> asyncio.Event:
        """Log this account out as soon as the current heartbeat is over. Farming resumes after a new login."""
        self.disconnected.clear()
        self._disconnecting = True
        self.reselect.set()   # ends a nap or the current watch
        return self.disconnected

    async def _forget_login(self) -> None:
        await self.p.stop_watching()
        self.current = self._stall = None
        self.campaigns = []
        self._release()
        await self.p.forget()
        self._disconnecting = False
        self._login_alerted = True   # you know, you did it
        self.log.info("Disconnected. Waiting for a new login on the Accounts page.")
        self._st(state="disconnected", account="", login=None, error="", watching=None, campaigns=[], inventory=[])
        self.disconnected.set()

    def _release(self, keep: str | None = None) -> None:
        if self.turns is not None:
            self.turns.release(self, keep)

    async def _mine(self) -> None:
        """Mine until stopped, or until the platform says our login died."""
        while not self.stop.is_set():
            if self._disconnecting:
                await self._forget_login()
                return
            try:
                await self._cycle()
            except asyncio.CancelledError:
                raise
            except LoginRequired as exc:
                self.log.error("Login expired: %s", exc)
                self._release()
                await self.p.stop_watching()
                self.current = None
                self._st(state="needs login", error=str(exc), watching=None, account="")
                return
            except Exception as exc:
                self.log.exception("Cycle crashed (%s). Rising from the grave in 60s.", exc)
                self._st(state="error, retrying", error=str(exc), watching=None)
                self._release()
                await self.p.stop_watching()
                self.current = None
                if await sleep_or_stop(60, self.stop):
                    break

    async def _cycle(self) -> None:
        self.reselect.clear()
        await self.refresh()
        cfg = self.pcfg()
        ranked = self._ranked(cfg)
        turns = self.turns if cfg.take_turns else None
        if not ranked or turns is None:
            self._release()
        if not ranked:
            if await self._scout(cfg, turns):
                return
            await self.p.stop_watching()
            self.current = None
            if cfg.priority_only and not cfg.priority:
                self._st(state="idle: no games picked yet (pick some in the Game Library)",
                         watching=None, error="")
                self.log.info("No games picked, so no farming. Pick some on the /games page.")
                await self._nap(self.config.idle_minutes * 60)
                return
            only = f" (this account only farms {', '.join(cfg.own_games)})" if cfg.own_games else ""
            self._st(state="idle: nothing to mine" + only, watching=None, error="")
            self.log.info("Nothing to mine right now%s. Napping %s like a cat on a server rack.",
                          only, fmt_minutes(self.config.idle_minutes))
            await self._nap(self.config.idle_minutes * 60)
            return
        blocked: dict[str, str] = {}   # game -> the account whose turn it is
        for campaign in ranked:
            game = campaign.game_name
            if turns is not None and not turns.take(self, self.p.name, game):
                blocked[game] = turns.holder(self.p.name, game).p.account
                continue
            channel = await self._pick_channel(campaign)
            if channel is None:
                self.log.debug("No live channel for '%s' (%s).", campaign.name, campaign.game_name)
                continue
            self._release(keep=game)
            await self.watch(campaign, channel)
            return
        if await self._scout(cfg, turns):
            return
        await self.p.stop_watching()
        self.current = None
        self._release()
        if blocked:
            who = ", ".join(f"{game} ({acct} is on it)" for game, acct in blocked.items())
            self._st(state=f"waiting for its turn: {who}", watching=None, error="")
            self.log.info("Waiting for a turn: %s. Checking again in %s.", who, fmt_minutes(self.config.idle_minutes))
            await self._nap(self.config.idle_minutes * 60)
            return
        names = ", ".join(sorted({c.game_name for c in ranked}))
        self._st(state="waiting: no eligible streamer live", watching=None, error="")
        self.log.info("Campaigns exist (%s) but every eligible streamer is offline. Checking "
                      "again in %s.", names, fmt_minutes(self.config.idle_minutes))
        await self._nap(self.config.idle_minutes * 60)

    async def _scout(self, cfg: PlatformConfig, turns: Any) -> bool:
        """With nothing else to do, watch a picked game for a few minutes to see whether it earns
        minutes for a campaign the platform isn't showing us. True = look at the campaigns again."""
        for game in cfg.priority:
            key = game.casefold()
            if not cfg.wants_game(game) or time.monotonic() < self._scout_after.get(key, 0.0):
                continue
            if turns is not None and not turns.take(self, self.p.name, game):
                continue
            blacklist = {b.casefold() for b in self.cfg.channel_blacklist}
            try:
                channels = [c for c in await self.p.scout_channels(game)
                            if c.login.casefold() not in blacklist and not self._is_bad(c.login)]
                if not channels:
                    continue
                before = await self.p.scout_minutes(game)
            except Exception as exc:
                self.log.debug("Couldn't scout %s: %s", game, exc)
                continue
            self._scout_after[key] = time.monotonic() + SCOUT_AGAIN_HOURS * 3600
            if await self._trial(game, channels[0], before):
                return True
            if self.stop.is_set() or self.reselect.is_set():
                return True
        return False

    async def _trial(self, game: str, channel: Channel, before: dict[str, float]) -> bool:
        self.log.info("Nothing visible to farm, so checking whether %s on %s earns a hidden drop (up to %s).",
                      game, channel.name, fmt_minutes(SCOUT_MINUTES))
        self._st(state=f"checking {game} for hidden drops", watching=None, error="")
        await self.p.stop_watching()
        await self.p.start_watching(channel)
        self.current = channel
        started = checked = time.monotonic()
        failures = 0
        while time.monotonic() - started < SCOUT_MINUTES * 60 and failures < 3:
            try:
                ok = await self.p.heartbeat(channel)
            except Exception as exc:
                self.log.debug("Heartbeat error on %s: %s", channel.login, exc)
                ok = False
            failures = 0 if ok else failures + 1
            if await sleep_or_stop(jitter(self.p.heartbeat_seconds, 0.1), self.stop) or self.reselect.is_set():
                break
            if time.monotonic() - checked < SCOUT_CHECK_MINUTES * 60:
                continue
            checked = time.monotonic()
            try:
                found = await self.p.scout_minutes(game)
            except Exception as exc:
                self.log.debug("Couldn't read the minutes for %s: %s", game, exc)
                continue
            hits = [cid for cid, minutes in found.items() if minutes > before.get(cid, 0.0)]
            if hits:
                self.log.info("Found a hidden %s campaign on %s. Farming it.", game, channel.name)
                for cid in hits:
                    self.p.scouted(cid)
                return True   # stay on this channel; the next round picks the campaign up
        await self.p.stop_watching()
        self.current = None
        if not self.stop.is_set() and not self.reselect.is_set():
            self.log.info("No hidden %s drops on %s. Trying again in %s.", game, channel.name,
                          fmt_minutes(SCOUT_AGAIN_HOURS * 60))
        return False

    async def _pick_channel(self, campaign: Campaign) -> Channel | None:
        blacklist = {b.casefold() for b in self.cfg.channel_blacklist}
        # stick with the current channel if it still qualifies: no pointless hopping
        if self.current is not None and self.current.login.casefold() not in blacklist \
                and not self._is_bad(self.current.login):
            if not campaign.channels or self.current.login.casefold() in {c.casefold() for c in campaign.channels}:
                try:
                    if await self.p.check_channel(self.current, campaign):
                        return self.current
                except Exception as exc:
                    self.log.debug("check_channel failed: %s", exc)
        channels = await self.p.find_channels(campaign)
        for ch in channels:
            if ch.login.casefold() in blacklist or self._is_bad(ch.login):
                continue
            return ch
        return None

    async def watch(self, campaign: Campaign, channel: Channel) -> None:
        drop = campaign.next_drop(skip_impossible=self.pcfg().skip_impossible)
        assert drop is not None
        if self.current is None or self.current.login != channel.login:
            if self.current is not None:
                await self.p.stop_watching()
            self.log.info("📺 Watching %s for '%s' (%s): next drop '%s', %s to go.",
                          channel.name, campaign.name, campaign.game_name,
                          drop.name, fmt_minutes(drop.remaining_minutes))
            await self.p.start_watching(channel)
            self.current = channel
        else:
            self.log.info("Still on %s. '%s' at %s/%s.", channel.name, drop.name,
                          fmt_minutes(drop.current_minutes), fmt_minutes(drop.required_minutes))

        def publish() -> None:
            self._st(state="watching", error="", watching={
                "channel": channel.name, "campaign": campaign.name, "game": campaign.game_name,
                "drop": drop.name, "image": campaign.image, "drop_image": drop.image,
                "minutes": round(drop.current_minutes, 1), "required": round(drop.required_minutes, 1),
                "url": channel_url(campaign.platform, channel.login),
                "progress": f"{fmt_minutes(drop.current_minutes)}/{fmt_minutes(drop.required_minutes)}"})

        publish()
        started = time.monotonic()
        last_check = started
        last_probe = started
        if self._stall is None or self._stall[0] != channel.login:
            self._stall = None
        failures = 0
        # leave the inner loop at the next refresh, or when the drop should be done
        deadline = started + min(self.config.refresh_minutes * 60, drop.remaining_minutes * 60 + 90)

        while not self.stop.is_set():
            ok = False
            try:
                ok = await self.p.heartbeat(channel)
            except Exception as exc:
                self.log.debug("Heartbeat error on %s: %s", channel.login, exc)
            failures = 0 if ok else failures + 1
            if failures >= 3:
                self.log.warning("%s stopped answering heartbeats. Probably offline. Moving on.",
                                 channel.name)
                await self._drop_channel(minutes=10)
                return

            if await sleep_or_stop(jitter(self.p.heartbeat_seconds, 0.1), self.stop):
                return
            t = time.monotonic()

            if t - last_check >= 60:
                last_check = t
                try:
                    still_ok = await self.p.check_channel(channel, campaign)
                except Exception as exc:
                    self.log.debug("check_channel error: %s", exc)
                    still_ok = True  # benefit of the doubt; heartbeats will tell
                if not still_ok:
                    self.log.info("%s went offline or switched games. Rest in peace. "
                                  "Finding a replacement...", channel.name)
                    await self._drop_channel(minutes=5)
                    return

            if t - last_probe >= self.p.probe_minutes * 60:
                last_probe = t
                try:
                    value = await self.p.probe_progress(channel, campaign)
                except Exception as exc:
                    self.log.debug("probe_progress error: %s", exc)
                    value = None
                if value is not None:
                    publish()
                    if self._stall is None or value > self._stall[1] + 1e-6:
                        if self._stall is not None:
                            self.log.info("⛏  %s: +%s on '%s' (at %s).", channel.name,
                                          fmt_minutes(value - self._stall[1]), campaign.name,
                                          fmt_minutes(value))
                        self._stall = (channel.login, value, t)
                    elif t - self._stall[2] >= self.config.stall_minutes * 60:
                        self.log.warning("No progress on %s for %s. Either drops aren't enabled "
                                         "there or the platform is ghosting us. Switching.",
                                         channel.name, fmt_minutes(self.config.stall_minutes))
                        self._stall = None
                        await self._drop_channel(minutes=60)
                        return
                # earned something? claim it now: Twitch won't start the next drop until we do
                if claimable(self.campaigns) or drop.done:
                    if await self.claim_all():
                        self._publish_campaigns()
                    if drop.done:
                        return   # re-choose: next drop, or a better campaign

            if self.reselect.is_set():
                self.log.info("Game picks changed (or a refresh was asked for). Re-choosing...")
                return
            if t >= deadline:
                return  # outer loop refreshes campaigns, claims, and maybe comes right back

    async def _drop_channel(self, minutes: float) -> None:
        if self.current is not None:
            self.mark_bad(self.current.login, minutes)
        await self.p.stop_watching()
        self.current = None


def shuffle_top(channels: list[Channel], top: int = 3) -> list[Channel]:
    """Randomise the top few so we don't always dogpile the biggest streamer."""
    head, tail = channels[:top], channels[top:]
    random.shuffle(head)
    return head + tail


def minutes_until(dt: datetime) -> float:
    return (dt - now()) / timedelta(minutes=1)
