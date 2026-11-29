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

from .config import Config, PlatformConfig
from .util import FAR_FUTURE, FAR_PAST, fmt_minutes, jitter, now, sleep_or_stop


# --------------------------------------------------------------------------- models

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

    async def close(self) -> None:
        await self.stop_watching()


# --------------------------------------------------------------------------- selection

def rank_campaigns(campaigns: list[Campaign], cfg: PlatformConfig,
                   at: datetime | None = None) -> list[Campaign]:
    """Campaigns worth mining, best first: config priority, then whichever ends soonest."""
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
    return sorted(picked, key=lambda c: (cfg.game_rank(c.game_name), c.ends_at, c.name))


def claimable(campaigns: list[Campaign]) -> list[tuple[Campaign, Drop]]:
    return [(c, d) for c in campaigns for d in c.drops if d.claimable and not d.claimed]


# --------------------------------------------------------------------------- the farmer

class Farmer:
    def __init__(self, platform: Platform, cfg: PlatformConfig, config: Config,
                 notifier: "Notifier | None" = None, status: Any = None):
        self.p = platform
        self.status = status
        self.cfg = cfg
        self.config = config
        self.log = logging.getLogger(f"dropsfarmer.{platform.key}")
        self.notifier = notifier
        self.stop = asyncio.Event()
        self.campaigns: list[Campaign] = []
        self.bad_channels: dict[str, float] = {}   # login -> monotonic time it's banned until
        self.current: Channel | None = None
        self._warned_unlinked: set[str] = set()
        self.wake = asyncio.Event()   # set when new credentials arrive (e.g. from the login page)

    # ----- helpers
    def _st(self, **fields: Any) -> None:
        if self.status is not None:
            self.status.set(self.p.key, **fields)

    def _publish_campaigns(self) -> None:
        if self.status is None:
            return
        rows = []
        for c in rank_campaigns(self.campaigns, self.cfg):
            d = c.next_drop(skip_impossible=self.cfg.skip_impossible)
            rows.append({"game": c.game_name, "name": c.name,
                         "progress": f"{d.name}: {fmt_minutes(d.current_minutes)}/{fmt_minutes(d.required_minutes)}" if d else "-",
                         "ends": c.ends_at.strftime("%Y-%m-%d %H:%M UTC")})
        self._st(campaigns=rows)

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
        self.campaigns = await self.p.fetch_campaigns()
        for c in self.campaigns:
            if c.active() and not c.linked and c.id not in self._warned_unlinked \
                    and self.cfg.wants_game(c.game_name) and c.next_drop() is not None:
                self._warned_unlinked.add(c.id)
                self.log.warning("Campaign '%s' (%s) needs a linked game account. Link it here "
                                 "or the loot goes straight to the void: %s",
                                 c.name, c.game_name, c.link_url or "(no link given)")
        await self.claim_all()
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
                    self.status.claimed(self.p.key, drop.name, campaign.name, campaign.game_name)
                if self.notifier:
                    await self.notifier.send(f"[{self.p.key}] Claimed **{drop.name}** "
                                             f"({campaign.game_name} - {campaign.name})")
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
                if await self._wait_for_credentials(600):
                    return None
        return None

    async def run(self, interactive: bool = False) -> None:
        if self.status is not None:
            self.p.on_login_prompt = lambda prompt: self._st(login=prompt)
        try:
            while not self.stop.is_set():
                account = await self._login(interactive)
                if account is None:
                    return
                self.log.info("Logged in as %s. Let the grind begin.", account)
                self._st(state="running", account=account, login=None, error="")
                await self._mine()
        finally:
            await self.p.close()

    async def _mine(self) -> None:
        """Mine until stopped, or until the platform says our login died."""
        while not self.stop.is_set():
            try:
                await self._cycle()
            except asyncio.CancelledError:
                raise
            except LoginRequired as exc:
                self.log.error("Login expired: %s", exc)
                await self.p.stop_watching()
                self.current = None
                self._st(state="needs login", error=str(exc), watching=None, account="")
                return
            except Exception as exc:
                self.log.exception("Cycle crashed (%s). Rising from the grave in 60s.", exc)
                self._st(state="error, retrying", error=str(exc), watching=None)
                await self.p.stop_watching()
                self.current = None
                if await sleep_or_stop(60, self.stop):
                    break

    async def _cycle(self) -> None:
        await self.refresh()
        ranked = rank_campaigns(self.campaigns, self.cfg)
        if not ranked:
            await self.p.stop_watching()
            self.current = None
            self._st(state="idle: nothing to mine", watching=None, error="")
            self.log.info("Nothing to mine right now. Napping %s like a cat on a server rack.",
                          fmt_minutes(self.config.idle_minutes))
            await sleep_or_stop(self.config.idle_minutes * 60, self.stop)
            return
        for campaign in ranked:
            channel = await self._pick_channel(campaign)
            if channel is None:
                self.log.debug("No live channel for '%s' (%s).", campaign.name, campaign.game_name)
                continue
            await self.watch(campaign, channel)
            return
        await self.p.stop_watching()
        self.current = None
        names = ", ".join(sorted({c.game_name for c in ranked}))
        self._st(state="waiting: no eligible streamer live", watching=None, error="")
        self.log.info("Campaigns exist (%s) but every eligible streamer is offline. Checking "
                      "again in %s.", names, fmt_minutes(self.config.idle_minutes))
        await sleep_or_stop(self.config.idle_minutes * 60, self.stop)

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
        drop = campaign.next_drop(skip_impossible=self.cfg.skip_impossible)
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
                "drop": drop.name,
                "progress": f"{fmt_minutes(drop.current_minutes)}/{fmt_minutes(drop.required_minutes)}"})

        publish()
        started = time.monotonic()
        last_check = started
        last_probe = started
        last_progress_at = started
        last_progress_val: float | None = None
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
                    if last_progress_val is None or value > last_progress_val + 1e-6:
                        if last_progress_val is not None:
                            self.log.info("⛏  %s: +%s on '%s' (at %s).", channel.name,
                                          fmt_minutes(value - last_progress_val), campaign.name,
                                          fmt_minutes(value))
                        last_progress_val = value
                        last_progress_at = t
                    elif t - last_progress_at >= self.config.stall_minutes * 60:
                        self.log.warning("No progress on %s for %s. Either drops aren't enabled "
                                         "there or the platform is ghosting us. Switching.",
                                         channel.name, fmt_minutes(self.config.stall_minutes))
                        await self._drop_channel(minutes=60)
                        return

            if t >= deadline:
                return  # outer loop refreshes campaigns, claims, and maybe comes right back

    async def _drop_channel(self, minutes: float) -> None:
        if self.current is not None:
            self.mark_bad(self.current.login, minutes)
        await self.p.stop_watching()
        self.current = None


class Notifier:
    """Optional Discord webhook ping on claims."""

    def __init__(self, webhook: str, http: Any):
        self.webhook = webhook
        self.http = http

    async def send(self, text: str) -> None:
        if not self.webhook:
            return
        try:
            await self.http.request("POST", self.webhook, json={"content": text}, retries=1)
        except Exception as exc:
            logging.getLogger("dropsfarmer").debug("Discord webhook failed: %s", exc)


def shuffle_top(channels: list[Channel], top: int = 3) -> list[Channel]:
    """Randomise the top few so we don't always dogpile the biggest streamer."""
    head, tail = channels[:top], channels[top:]
    random.shuffle(head)
    return head + tail


def minutes_until(dt: datetime) -> float:
    return (dt - now()) / timedelta(minutes=1)
