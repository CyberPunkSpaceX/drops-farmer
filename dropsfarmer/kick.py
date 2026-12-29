"""Kick: session-token login, drops campaigns, websocket 'watching', and claiming.

Kick has no device-code login, so we borrow the `session_token` cookie from your browser.
Watching works the way the Kick web player does it: grab a viewer token, open the viewer
websocket, say hello to the channel, ping it regularly and report a 'watch' event every
minute. Cloudflare guards the door, so requests go out wearing a Chrome disguise (curl_cffi).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
import urllib.parse
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from typing import Any

from .config import Config, PlatformConfig, Store
from .engine import Campaign, Channel, Drop, LoginRequired, Platform, shuffle_top
from .http import Http, HttpError, parse_json
from .util import dig, parse_time

log = logging.getLogger("dropsfarmer.kick")

WEB_API = "https://web.kick.com/api/v1"
SITE_API = "https://kick.com/api"
WS_TOKEN_URL = "https://websockets.kick.com/viewer/v1/token"
WS_URL = "wss://websockets.kick.com/viewer/v1/connect"
# Public token the Kick web client sends with every websocket/drops request.
CLIENT_TOKEN = "e1393935a959b4020a4491574f6490129f678acdaa92760471263db43487f823"
IMPERSONATE = "chrome"

BROWSER_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://kick.com",
    "Referer": "https://kick.com/",
}




def load_session_token_from_cookies(path: str | Path) -> str:
    jar = MozillaCookieJar(str(path))
    jar.load(ignore_discard=True, ignore_expires=True)
    for cookie in jar:
        if cookie.name == "session_token" and "kick.com" in (cookie.domain or ""):
            return cookie.value or ""
    for cookie in jar:
        if cookie.name == "session_token":
            return cookie.value or ""
    return ""


def clean_token(token: str) -> str:
    token = (token or "").strip().strip('"').strip("'")
    if token.lower().startswith("bearer "):
        token = token[7:]
    return urllib.parse.unquote(token)


class KickPlatform(Platform):
    name = "kick"
    heartbeat_seconds = 15.0
    probe_minutes = 5.0

    def __init__(self, cfg: PlatformConfig, config: Config, store: Store):
        self.cfg = cfg
        self.config = config
        self.store = store
        self.account = cfg.account
        self.proxy = cfg.proxy or config.proxy
        self.http = Http(impersonate=IMPERSONATE, headers=BROWSER_HEADERS, proxy=self.proxy)
        token = cfg.extra.get("session_token", "")
        # a token saved from the login page wins over an optional docker secret file
        if not token:
            token = store.load(self.store_key).get("session_token", "")
        token_file = cfg.extra.get("session_token_file", "")
        if not token and token_file and self.account == "default" and Path(token_file).exists():
            token = Path(token_file).read_text("utf-8").strip()
            if token.lower() == "none":
                token = ""
        cookies_file = cfg.extra.get("cookies_file", "")
        if not token and cookies_file:
            p = Path(cookies_file)
            if not p.is_absolute():
                p = config.data_dir.parent / p
            try:
                token = load_session_token_from_cookies(p)
            except OSError as exc:
                log.warning("Couldn't read Kick cookies file %s: %s", p, exc)
        if not token:
            token = store.load(self.store_key).get("session_token", "")
        self.token = clean_token(token)
        self.username = store.load(self.store_key).get("username", "")
        # watching state
        self._ws: Any = None
        self._ws_ctx: Any = None
        self._reader: asyncio.Task | None = None
        self._channel: Channel | None = None
        self._beats = 0
        self._last_track = 0.0

    # ------------------------------------------------------------------ auth
    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "X-Client-Token": CLIENT_TOKEN,
                "Accept": "application/json"}

    async def _validate(self) -> bool:
        if not self.token:
            return False
        try:
            resp = await self.http.request("GET", f"{SITE_API}/v1/user", headers=self._auth_headers(),
                                           ok_statuses=(401, 403, 419), retries=2)
        except HttpError as exc:
            log.warning("Couldn't verify Kick token (%s). Assuming it works; we'll find out.", exc)
            return True
        if resp.status_code in (401, 419):
            return False
        if resp.status_code == 403:
            log.warning("Kick returned 403 while checking login (Cloudflare mood swing?). Carrying on.")
            return True
        data = parse_json(resp) or {}
        self.username = data.get("username") or dig(data, "user", "username", default="") or self.username
        self.store.save(self.store_key, {"session_token": self.token, "username": self.username})
        return True

    async def login(self, interactive: bool = True) -> str:
        if await self._validate():
            return self.username or "(kick account)"
        if not interactive or not sys.stdin.isatty():
            raise LoginRequired("Kick login required. Open the status page's Log in page "
                                "(/login), or run `python -m dropsfarmer login kick`.")
        print("\n" + "=" * 64)
        print("  KICK LOGIN")
        print("  Kick has no app login, so we need your browser's session cookie:")
        print("  1. Log in on https://kick.com in your browser")
        print("  2. DevTools (F12) > Application/Storage > Cookies > https://kick.com")
        print("  3. Copy the value of the cookie named  session_token")
        print("  Treat it like a password. Anyone holding it IS you on Kick.")
        print("=" * 64)
        while True:
            token = await asyncio.to_thread(input, "Paste session_token: ")
            self.token = clean_token(token)
            if await self._validate():
                self.store.save(self.store_key, {"session_token": self.token, "username": self.username})
                return self.username or "(kick account)"
            print("That token didn't work. Expired or mis-copied. Try again (Ctrl+C to give up).")

    async def set_token(self, token: str) -> str:
        """Accept a session_token handed over by the login page. Returns the account name."""
        token = clean_token(token)
        if len(token) < 20 or any(c.isspace() for c in token):
            raise LoginRequired("That doesn't look like a Kick session_token.")
        old = self.token
        self.token = token
        if not await self._validate():
            self.token = old
            raise LoginRequired("Kick rejected that token (expired, or copied from a logged-out browser).")
        self.store.save(self.store_key, {"session_token": self.token, "username": self.username})
        return self.username or "(kick account)"

    async def forget(self) -> None:
        self.token = self.username = ""
        self.logout()

    def logout(self) -> None:
        self.store.delete(self.store_key)

    # ------------------------------------------------------------------ campaigns
    async def fetch_campaigns(self) -> list[Campaign]:
        public = await self.http.get_json(f"{WEB_API}/drops/campaigns", headers={"X-Client-Token": CLIENT_TOKEN})
        progress = await self._progress()
        return parse_campaigns(public, progress)

    async def _progress(self) -> Any:
        try:
            return await self.http.get_json(f"{WEB_API}/drops/progress", headers=self._auth_headers())
        except HttpError as exc:
            if exc.status in (401, 419):
                raise LoginRequired("Kick session expired. Run: python -m dropsfarmer login kick") from exc
            raise

    async def claim(self, campaign: Campaign, drop: Drop) -> bool:
        resp = await self.http.request("POST", f"{WEB_API}/drops/claim", headers=self._auth_headers(),
                                       json={"reward_id": drop.id, "campaign_id": campaign.id},
                                       ok_statuses=(400, 409, 422))
        data = parse_json(resp) or {}
        msg = str(data.get("message", "")).lower()
        if resp.status_code == 200 and (msg in ("success", "") or data.get("data")):
            return True
        if "already" in msg:
            return True
        log.debug("Kick claim response %s: %s", resp.status_code, data)
        return False

    # ------------------------------------------------------------------ channels
    async def _channel_info(self, slug: str) -> dict | None:
        try:
            return await self.http.get_json(f"{SITE_API}/v2/channels/{slug}", retries=2)
        except HttpError as exc:
            log.debug("Channel lookup %s failed: %s", slug, exc)
            return None

    async def find_channels(self, campaign: Campaign) -> list[Channel]:
        out: list[Channel] = []
        if campaign.channels:
            for slug in campaign.channels:
                info = await self._channel_info(slug)
                ch = channel_from_info(info) if info else None
                if ch and ch.live and ch.game_id == campaign.game_id:
                    out.append(ch)
        else:
            data = await self.http.get_json(
                f"{WEB_API}/livestreams",
                params={"limit": 24, "sort": "viewer_count_desc", "category_id": campaign.game_id})
            for ls in dig(data, "data", "livestreams", default=[]) or []:
                chan = ls.get("channel") or {}
                slug = chan.get("slug") or chan.get("username") or ""
                if not slug or not chan.get("id"):
                    continue
                out.append(Channel(id=str(chan["id"]), login=slug.lower(),
                                   display_name=chan.get("username") or slug,
                                   game_id=campaign.game_id, game_name=campaign.game_name,
                                   viewers=int(ls.get("viewer_count") or 0),
                                   stream_id=str(ls.get("id") or "")))
        out.sort(key=lambda c: c.viewers, reverse=True)
        # skip the very biggest streamer sometimes; spreading out looks more human
        return shuffle_top(out, top=4)

    async def check_channel(self, channel: Channel, campaign: Campaign) -> bool:
        info = await self._channel_info(channel.login)
        if info is None:
            return True  # lookup failed, not necessarily offline; heartbeats will tell
        ch = channel_from_info(info)
        if ch and ch.stream_id:
            channel.stream_id = ch.stream_id
        return bool(ch and ch.live and ch.game_id == campaign.game_id)

    # ------------------------------------------------------------------ watching
    async def _viewer_token(self) -> str:
        data = await self.http.get_json(WS_TOKEN_URL, headers=self._auth_headers())
        token = dig(data, "data", "token")
        if not token:
            raise HttpError(0, WS_TOKEN_URL, f"No viewer token in response: {str(data)[:200]}")
        return token

    async def start_watching(self, channel: Channel) -> None:
        await self.stop_watching()
        self._channel = channel
        if not channel.stream_id:
            info = await self._channel_info(channel.login)
            ch = channel_from_info(info) if info else None
            if ch:
                channel.stream_id = ch.stream_id
                channel.id = ch.id or channel.id
        await self._connect()

    async def _connect(self) -> None:
        assert self._channel is not None
        token = await self._viewer_token()
        self._ws = await self.http.session.ws_connect(f"{WS_URL}?token={urllib.parse.quote(token)}",
                                                      headers=BROWSER_HEADERS, impersonate=IMPERSONATE,
                                                      proxy=self.proxy or None)
        self._reader = asyncio.create_task(self._read_loop(self._ws))
        await self._handshake()
        self._last_track = 0.0
        self._beats = 0

    async def _read_loop(self, ws: Any) -> None:
        try:
            while True:
                msg = await ws.recv()
                log.debug("kick ws <- %s", str(msg)[:200])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("kick ws reader ended: %s", exc)

    async def _handshake(self) -> None:
        assert self._channel is not None
        await self._ws.send_json({"type": "channel_handshake",
                                  "data": {"message": {"channelId": int(self._channel.id)
                                                       if str(self._channel.id).isdigit() else self._channel.id}}})

    def _ws_alive(self) -> bool:
        if self._ws is None or self._reader is None or self._reader.done():
            return False
        closed = getattr(self._ws, "closed", False)
        return not closed

    async def heartbeat(self, channel: Channel) -> bool:
        if not self._ws_alive():
            log.debug("Kick websocket died, reconnecting")
            await self._close_ws()
            await self._connect()
        self._beats += 1
        if self._beats % 2:
            await self._ws.send_json({"type": "ping"})
        else:
            await self._handshake()
        if time.monotonic() - self._last_track >= 60 and channel.stream_id:
            await self._ws.send_json({"type": "user_event", "data": {"message": {
                "name": "tracking.user.watch.livestream",
                "channel_id": int(channel.id) if str(channel.id).isdigit() else channel.id,
                "livestream_id": int(channel.stream_id) if str(channel.stream_id).isdigit() else channel.stream_id,
            }}})
            self._last_track = time.monotonic()
        return True

    async def _close_ws(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):
                pass
            self._reader = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def stop_watching(self) -> None:
        await self._close_ws()
        self._channel = None

    async def probe_progress(self, channel: Channel, campaign: Campaign) -> float | None:
        progress = await self._progress()
        apply_progress([campaign], progress)
        return campaign.minutes_total

    async def close(self) -> None:
        await self.stop_watching()
        await self.http.close()


# ---------------------------------------------------------------------- parsing (pure, testable)

def _as_list(data: Any) -> list[dict]:
    if isinstance(data, list):
        return data
    inner = dig(data, "data")
    if isinstance(inner, list):
        return inner
    for key in ("campaigns", "items"):
        if isinstance(dig(inner, key), list):
            return dig(inner, key)
    return []


def channel_from_info(info: dict) -> Channel | None:
    if not isinstance(info, dict) or not info.get("id"):
        return None
    ls = info.get("livestream") or {}
    cats = ls.get("categories") or []
    cat = cats[0] if cats else (ls.get("category") or {})
    user = info.get("user") or {}
    slug = info.get("slug") or user.get("username", "")
    return Channel(id=str(info["id"]), login=str(slug).lower(), display_name=user.get("username") or slug,
                   game_id=str(cat.get("id", "")), game_name=cat.get("name", ""),
                   viewers=int(ls.get("viewer_count") or ls.get("viewers") or 0),
                   stream_id=str(ls.get("id") or ""), live=bool(ls and ls.get("is_live", True)))


def _reward_image(r: dict) -> str:
    url = str(r.get("image_url") or "")
    # Kick sends paths relative to its CDN; a wrong guess just means no picture on the page
    return url if not url or url.startswith("https://") else "https://ext.cdn.kick.com/" + url.lstrip("/")


def _reward_minutes(r: dict) -> float:
    for key in ("required_units", "required_minutes", "units_required"):
        if r.get(key) is not None:
            return float(r[key])
    return 0.0


def parse_campaigns(public: Any, progress: Any = None) -> list[Campaign]:
    campaigns: list[Campaign] = []
    for c in _as_list(public):
        if str(c.get("status", "")).lower() in ("expired", "ended", "inactive"):
            continue
        cat = c.get("category") or {}
        channels = []
        for ch in c.get("channels") or []:
            slug = ch.get("slug") or dig(ch, "user", "username") or ch.get("username")
            if slug:
                channels.append(str(slug).lower())
        starts = parse_time(c.get("starts_at") or c.get("start_at"))
        ends = parse_time(c.get("ends_at") or c.get("end_at"), default=parse_time("9999-01-01T00:00:00Z"))
        drops = [Drop(id=str(r["id"]), name=r.get("name", "Mystery loot"), required_minutes=_reward_minutes(r),
                      starts_at=starts, ends_at=ends, image=_reward_image(r))
                 for r in c.get("rewards") or [] if r.get("id") is not None]
        linked = True
        if c.get("is_connected") is False or c.get("connected") is False:
            linked = False
        campaigns.append(Campaign(platform="kick", id=str(c["id"]), name=c.get("name", "?"),
                                  game_id=str(cat.get("id", "")), game_name=cat.get("name", "?"),
                                  game_slug=cat.get("slug", ""), starts_at=starts, ends_at=ends,
                                  linked=linked, link_url=c.get("connect_url", "") or "",
                                  image=str(cat.get("image_url") or dig(cat, "banner", "url") or c.get("image_url") or ""),
                                  channels=channels, drops=drops, raw=c))
    if progress is not None:
        apply_progress(campaigns, progress)
    return campaigns


def apply_progress(campaigns: list[Campaign], progress: Any) -> None:
    by_id = {c.id: c for c in campaigns}
    for pc in _as_list(progress):
        camp = by_id.get(str(pc.get("id")))
        if camp is None:
            continue
        if pc.get("is_connected") is False:
            camp.linked = False
        elif pc.get("is_connected") is True:
            camp.linked = True
        for r in pc.get("rewards") or []:
            drop = camp.drop(str(r.get("id")))
            if drop is None:
                continue
            if _reward_minutes(r):
                drop.required_minutes = _reward_minutes(r)
            frac = r.get("progress")
            units = r.get("progress_units", r.get("current_units"))
            if units is not None:
                drop.current_minutes = float(units)
            elif frac is not None:
                frac = float(frac)
                drop.current_minutes = frac * drop.required_minutes if frac <= 1 else frac
            drop.claimed = bool(r.get("claimed"))
            complete = (frac is not None and float(frac) >= 1) or \
                (drop.required_minutes and drop.current_minutes >= drop.required_minutes)
            drop.claimable = bool(complete) and not drop.claimed
            if drop.claimable:
                drop.current_minutes = max(drop.current_minutes, drop.required_minutes)
