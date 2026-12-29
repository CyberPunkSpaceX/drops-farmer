"""Twitch: device-code login, GQL campaigns, HLS-chunk 'watching', and claiming.

Approach borrowed from the open-source TwitchDropsMiner: we pretend to be one of Twitch's
own apps (the Android TV app by default, since it supports code logins), ask GQL for campaigns, and 'watch' by HEAD-requesting the lowest quality stream
chunks every ~20 seconds. No video is downloaded; your bandwidth lives to see another day.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import random
import re
import secrets
import sys
import webbrowser
from typing import Any, Iterable

from .config import Config, PlatformConfig, Store
from .engine import Campaign, Channel, Drop, LoginRequired, Platform, shuffle_top
from .http import Http, HttpError, parse_json
from .util import chunked, dig, deep_merge, now, parse_time, slugify

log = logging.getLogger("dropsfarmer.twitch")

GQL_URL = "https://gql.twitch.tv/gql"


class ClientProfile:
    def __init__(self, client_id: str, url: str, user_agents: list[str]):
        self.client_id = client_id
        self.url = url
        self.user_agents = user_agents


# Which Twitch app we pretend to be. The login uses Twitch's device-code flow
# ("type this code at twitch.tv/activate"), and only some first-party clients may use it:
# the Android app and the website answer "invalid client" (checked 2026-11-29).
CLIENTS: dict[str, ClientProfile] = {
    "smartbox": ClientProfile(  # Twitch's Android TV app: made for typing codes on a TV
        "ue6666qo983tsx6so1t0vnawi233wa", "https://android.tv.twitch.tv",
        ["Mozilla/5.0 (Linux; Android 7.1; Smart Box C1) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"]),
    "mobile_web": ClientProfile(
        "r8s4dac0uhzifbpu9sjdiwzctle17ff", "https://m.twitch.tv",
        ["Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/156.0.8078.54 Mobile Safari/537.36",
         "Mozilla/5.0 (Linux; Android 16; SM-A205U) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/156.0.8078.54 Mobile Safari/537.36"]),
}
DEFAULT_CLIENT = "smartbox"
INVENTORY_PROBE_SECONDS = 300   # how often the inventory stands in for a useless CurrentDrop

# Persisted GQL queries. Twitch rotates these hashes occasionally; override any of them
# in config.toml under [twitch.gql_hashes] without touching code.
GQL_OPS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "Inventory": ("Inventory", "8337eb8541b314040b0edde0c09c5c7a2783ba1960aa9edfbf3bac16d0fec404",
                  {"fetchRewardCampaigns": False}),
    "Campaigns": ("ViewerDropsDashboard", "c16bb890cc8ce7647a96ee69cd313d423a378a3dedadf630a1017cde18975feb",
                  {"fetchRewardCampaigns": False}),
    "CampaignDetails": ("DropCampaignDetails", "039277bf98f3130929262cc7c6efd9c141ca3749cb6dca442fc8ead9a53f77c1",
                        {"channelLogin": "", "dropID": ""}),
    "CurrentDrop": ("DropCurrentSessionContext", "4d06b702d25d652afb9ef835d2a550031f1cf762b193523a92166f40ea3d142b",
                    {"channelID": "", "channelLogin": ""}),
    "ClaimDrop": ("DropsPage_ClaimDropRewards", "a455deea71bdc9015b78eb49f4acfbce8baa7ccbedd28e549bb025bd0f751930",
                  {"input": {"dropInstanceID": ""}}),
    "GetStreamInfo": ("VideoPlayerStreamInfoOverlayChannel",
                      "198492e0857f6aedead9665c81c5a06d67b25b58034649687124083ff288597d",
                      {"channel": ""}),
    "PlaybackAccessToken": ("PlaybackAccessToken", "ed230aa1e33e07eebb8928504583da78a5173989fadfb1ac94be06a04f3cdbe9",
                            {"isLive": True, "isVod": False, "login": "", "platform": "web",
                             "playerType": "site", "vodID": ""}),
    # what a live channel can earn right now; still answers TV logins after Twitch hid the dashboard
    "AvailableDrops": ("DropsHighlightService_AvailableDrops",
                       "782dad0f032942260171d2d80a654f88bdd0c5a9dddc392e9bc92218a0f42d20",
                       {"channelID": ""}),
    "GameDirectory": ("DirectoryPage_Game", "86bcceb4e8b1a51256ff8eed8bd8aae4acacf80d737efe904f84f3aeadf8cafd",
                      {"limit": 30, "slug": "", "imageWidth": 50, "includeCostreaming": False,
                       "options": {"broadcasterLanguages": [], "freeformTags": None,
                                   "includeRestricted": ["SUB_ONLY_LIVE"],
                                   "recommendationsContext": {"platform": "web"},
                                   "sort": "RELEVANCE", "systemFilters": ["DROPS_ENABLED"],
                                   "tags": [], "requestID": "JIRA-VXP-2397"},
                       "sortTypeIsRecency": False}),
}


class GQLError(Exception):
    pass




def _merge_vars(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_vars(out[k], v)
        else:
            out[k] = v
    return out


class TwitchPlatform(Platform):
    name = "twitch"
    heartbeat_seconds = 20.0
    probe_minutes = 1.0
    headless_login = True   # device-code login only needs a browser somewhere, not a terminal

    def __init__(self, cfg: PlatformConfig, config: Config, store: Store):
        self.cfg = cfg
        self.config = config
        self.store = store
        self.account = cfg.account
        self.proxy = cfg.proxy or config.proxy
        client_name = str(cfg.extra.get("client", DEFAULT_CLIENT))
        if client_name not in CLIENTS:
            raise ValueError(f"[twitch] client must be one of {sorted(CLIENTS)}, not {client_name!r}")
        self.client = CLIENTS[client_name]
        self.user_agent = random.choice(self.client.user_agents)
        self.http = Http(headers={"User-Agent": self.user_agent, "Accept-Language": "en-US"},
                         proxy=self.proxy)
        self.hashes: dict[str, str] = dict(cfg.extra.get("gql_hashes", {}) or {})
        self.session_id = secrets.token_hex(8)
        state = store.load(self.store_key)
        self.access_token: str = cfg.extra.get("access_token") or state.get("access_token", "")
        self.device_id: str = state.get("device_id") or secrets.token_hex(16)
        self.user_id: str = state.get("user_id", "")
        self.login_name: str = state.get("login", "")
        self._stream_url: str | None = None
        self._watching: Channel | None = None
        self._campaigns: list[Campaign] = []
        self._spade_url: str | None = None
        self._last_inventory = 0.0
        self._scouted: set[str] = set()  # hidden campaigns proven to count on any drops channel
        self._last_spade = 0.0
        self._discovery = False          # True while Twitch hides the drops dashboard from us
        self._warned_discovery = False

    # ------------------------------------------------------------------ auth
    def _auth_headers(self) -> dict[str, str]:
        return {
            "Client-Id": self.client.client_id,
            "Authorization": f"OAuth {self.access_token}",
            "X-Device-Id": self.device_id,
            "Client-Session-Id": self.session_id,
            "Origin": self.client.url,
            "Referer": self.client.url + "/",
        }

    async def _validate(self) -> bool:
        if not self.access_token:
            return False
        resp = await self.http.request("GET", "https://id.twitch.tv/oauth2/validate",
                                       headers={"Authorization": f"OAuth {self.access_token}"},
                                       ok_statuses=(401,))
        if resp.status_code == 401:
            return False
        data = parse_json(resp) or {}
        if data.get("client_id") and data["client_id"] != self.client.client_id:
            log.warning("Saved Twitch login was made for a different Twitch app; logging in again.")
            self.access_token = ""
            return False
        self.user_id = str(data.get("user_id", ""))
        self.login_name = data.get("login", self.login_name)
        self._save()
        return bool(self.user_id)

    def _save(self) -> None:
        self.store.save(self.store_key, {"access_token": self.access_token, "device_id": self.device_id,
                                   "user_id": self.user_id, "login": self.login_name})

    async def login(self, interactive: bool = True) -> str:
        if await self._validate():
            return self.login_name or self.user_id
        if not interactive:
            raise LoginRequired("Twitch login required. Run: python -m dropsfarmer login twitch")
        await self._device_flow()
        if not await self._validate():
            raise LoginRequired("Twitch accepted the code but the token doesn't validate. Weird. Try again.")
        return self.login_name or self.user_id

    async def _device_flow(self) -> None:
        headers = {"Client-Id": self.client.client_id, "X-Device-Id": self.device_id,
                   "Origin": self.client.url, "Referer": self.client.url + "/",
                   "Accept": "application/json"}
        while True:
            data = await self.http.post_json("https://id.twitch.tv/oauth2/device", headers=headers,
                                             data={"client_id": self.client.client_id, "scopes": ""})
            uri = data["verification_uri"]
            code = data["user_code"]
            interval = int(data.get("interval", 5))
            expires = int(data.get("expires_in", 1800))
            print("\n" + "=" * 60)
            print("  TWITCH LOGIN")
            print(f"  1. Open {uri}")
            print(f"  2. Enter the code: {code}")
            print("  (You have 30 minutes. No pressure. Well, some pressure.)")
            print("=" * 60 + "\n")
            log.warning("Twitch login needed: open %s and enter code %s", uri, code)
            if self.on_login_prompt:
                self.on_login_prompt({"uri": uri, "code": code})
            if sys.stdout.isatty():
                try:
                    webbrowser.open(uri)
                except Exception:
                    pass
            waited = 0
            while waited < expires:
                await asyncio.sleep(interval)
                waited += interval
                resp = await self.http.request(
                    "POST", "https://id.twitch.tv/oauth2/token", headers=headers,
                    data={"client_id": self.client.client_id, "device_code": data["device_code"],
                          "grant_type": "urn:ietf:params:oauth:grant-type:device_code"},
                    ok_statuses=(400,), retries=2)
                if resp.status_code == 200:
                    tok = parse_json(resp)
                    self.access_token = tok["access_token"]
                    self._save()
                    if self.on_login_prompt:
                        self.on_login_prompt(None)
                    log.info("Twitch login successful. The machine has your soul now (and a token).")
                    return
            log.warning("Device code expired. Fetching a fresh one.")

    async def forget(self) -> None:
        token, self.access_token, self.user_id, self.login_name = self.access_token, "", "", ""
        self._campaigns = []
        self.logout()
        try:   # the token is gone from here either way; this makes it useless to anyone else
            await self.http.request("POST", "https://id.twitch.tv/oauth2/revoke", retries=1, ok_statuses=(400, 404),
                                    data={"client_id": self.client.client_id, "token": token})
        except Exception as exc:
            log.warning("Couldn't tell Twitch to cancel the old login (%s). It's deleted here.", exc)

    def logout(self) -> None:
        self.store.delete(self.store_key)

    # ------------------------------------------------------------------ GQL
    def op(self, key: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        name, sha, base_vars = GQL_OPS[key]
        sha = self.hashes.get(key) or self.hashes.get(name) or sha
        return {
            "operationName": name,
            "extensions": {"persistedQuery": {"version": 1, "sha256Hash": sha}},
            "variables": _merge_vars(base_vars, variables or {}),
        }

    async def gql(self, ops: dict | list[dict]) -> Any:
        single = isinstance(ops, dict)
        payload = ops
        for attempt in range(3):
            try:
                data = await self.http.post_json(GQL_URL, json=payload, headers=self._auth_headers())
            except HttpError as exc:
                if exc.status == 401:
                    self.access_token = ""
                    self._save()
                    raise LoginRequired("Twitch logged us out (token expired or revoked).") from exc
                raise
            responses = [data] if single else data
            if not isinstance(responses, list):
                raise GQLError(f"Unexpected GQL response: {str(data)[:200]}")
            retry = False
            for r in responses:
                for err in (r or {}).get("errors") or []:
                    msg = err.get("message", "")
                    opname = dig(r, "extensions", "operationName", default="?")
                    if msg == "PersistedQueryNotFound":
                        raise GQLError(
                            f"Twitch says the GQL hash for '{opname}' is outdated. Grab the new hash "
                            "(e.g. from the TwitchDropsMiner repo's constants.py or your browser's "
                            "devtools) and set it under [twitch.gql_hashes] in config.toml.")
                    if msg in ("service error", "service timeout", "service unavailable", "context deadline exceeded"):
                        retry = True
                    elif msg:
                        raise GQLError(f"GQL error in {opname}: {msg}")
            if not retry:
                return data
            await asyncio.sleep(2 ** attempt)
        raise GQLError("Twitch GQL kept returning service errors.")

    # ------------------------------------------------------------------ campaigns
    async def fetch_campaigns(self) -> list[Campaign]:
        inv = await self.gql(self.op("Inventory"))
        if dig(inv, "data", "currentUser") is None:
            raise GQLError("Twitch answered the inventory query without a user (login half-dead "
                           f"or query changed): {str(inv)[:300]}")
        inventory = dig(inv, "data", "currentUser", "inventory", default={}) or {}
        in_progress = {c["id"]: c for c in inventory.get("dropCampaignsInProgress") or []}
        claimed_benefits = {b["id"]: parse_time(b.get("lastAwardedAt"))
                            for b in inventory.get("gameEventDrops") or [] if b.get("id")}

        dash = await self.gql(self.op("Campaigns"))
        if dig(dash, "data", "currentUser") is None:
            raise GQLError("Twitch answered the campaigns query without a user (login half-dead "
                           f"or query changed): {str(dash)[:300]}")
        listed = dig(dash, "data", "currentUser", "dropCampaigns")
        available = {c["id"]: c for c in listed or [] if c.get("status") in ("ACTIVE", "UPCOMING")}

        details: dict[str, dict] = {}
        self._discovery = listed is None
        if self._discovery:
            # Twitch now answers dropCampaigns: null (no error) to logins it doesn't trust, so
            # the dashboard is blind. Ask the live channels of the games we want instead.
            games = list(dict.fromkeys(list(self.discovery_games) + [
                (c.get("game") or {}).get("displayName") or (c.get("game") or {}).get("name") or ""
                for c in in_progress.values()]))
            available = await self._discover(g for g in games if g)
            if not self._warned_discovery:
                self._warned_discovery = True
                log.warning("Twitch is hiding the drops dashboard from this login, so campaigns are "
                            "found by asking live channels of your picked games (%s). Found %d.",
                            ", ".join(g for g in games if g) or "none picked", len(available))
        for batch in chunked([] if self._discovery else list(available), 20):
            resp = await self.gql([self.op("CampaignDetails", {"channelLogin": str(self.user_id), "dropID": cid})
                                   for cid in batch])
            for r in resp:
                camp = dig(r, "data", "user", "dropCampaign")
                if camp and camp.get("id"):
                    details[camp["id"]] = camp

        campaigns = []
        for cid in set(available) | set(in_progress):
            merged = deep_merge(in_progress.get(cid, {}), deep_merge(details.get(cid, {}), available.get(cid, {})))
            try:
                campaigns.append(parse_campaign(merged, claimed_benefits, self.user_id))
            except (KeyError, TypeError) as exc:
                log.debug("Skipping weird campaign %s: %s", cid, exc)
        if not campaigns and (in_progress or available):
            log.warning("Twitch listed %d campaign(s) but none could be read. The response "
                        "format probably changed.", len(set(available) | set(in_progress)))
        self._campaigns = campaigns
        return campaigns

    async def _discover(self, games: Iterable[str]) -> dict[str, dict]:
        """Campaigns live channels of these games can progress, keyed by id, shaped like the
        dashboard's (allow.channels = the channels they were seen on)."""
        found: dict[str, dict] = {}
        for game in games:
            try:
                resp = await self.gql(self.op("GameDirectory", {"slug": slugify(game), "limit": 30}))
            except GQLError as exc:
                log.debug("Directory lookup for %s failed: %s", game, exc)
                continue
            streams = {}
            for edge in dig(resp, "data", "game", "streams", "edges", default=[]) or []:
                b = (edge.get("node") or {}).get("broadcaster") or {}
                if b.get("id") and b.get("login"):
                    streams[str(b["id"])] = b["login"]
            for batch in chunked(list(streams), 20):
                try:
                    answers = await self.gql([self.op("AvailableDrops", {"channelID": cid}) for cid in batch])
                except GQLError as exc:
                    log.debug("AvailableDrops failed: %s", exc)
                    continue
                for cid, r in zip(batch, answers):
                    for camp in dig(r, "data", "channel", "viewerDropCampaigns", default=[]) or []:
                        if not camp or not camp.get("id"):
                            continue
                        entry = found.setdefault(camp["id"], copy.deepcopy(camp))
                        entry.setdefault("status", "ACTIVE")
                        if not entry.get("startAt"):
                            starts = [d.get("startAt") for d in camp.get("timeBasedDrops") or [] if d.get("startAt")]
                            if starts:
                                entry["startAt"] = min(starts, key=parse_time)
                        allow = entry.setdefault("allow", {})
                        allow["isEnabled"] = True
                        names = allow.setdefault("channels", None) or []
                        if not any(c.get("name") == streams[cid] for c in names):
                            names.append({"id": cid, "name": streams[cid]})
                        allow["channels"] = names
        return found

    async def claim(self, campaign: Campaign, drop: Drop) -> bool:
        if not drop.claim_ref:
            return False
        resp = await self.gql(self.op("ClaimDrop", {"input": {"dropInstanceID": drop.claim_ref}}))
        status = dig(resp, "data", "claimDropRewards", "status")
        if status not in ("ELIGIBLE_FOR_ALL", "DROP_INSTANCE_ALREADY_CLAIMED"):
            log.warning("Twitch refused the claim of '%s' (status %s).", drop.name, status)
            return False
        return True

    # ------------------------------------------------------------------ channels
    async def _stream_info(self, logins: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for batch in chunked(logins, 20):
            resp = await self.gql([self.op("GetStreamInfo", {"channel": login}) for login in batch])
            for login, r in zip(batch, resp):
                user = dig(r, "data", "user")
                if user:
                    out[login.casefold()] = user
        return out

    async def find_channels(self, campaign: Campaign) -> list[Channel]:
        channels: list[Channel] = []
        allow = dig(campaign.raw, "allow", default={}) or {}
        anywhere = "channels" in allow and allow["channels"] is None   # Twitch says: any drops channel
        if self._discovery and not campaign.channels and not anywhere and campaign.id not in self._scouted:
            # we don't know which channels feed it (dashboard hidden, not seen on a live channel):
            # guessing means watching streams that don't count
            return []
        if campaign.channels:
            infos = await self._stream_info(campaign.channels)
            for login, user in infos.items():
                ch = channel_from_user(user)
                if ch and ch.game_id == campaign.game_id:
                    channels.append(ch)
        else:
            channels = await self._directory(campaign.game_slug or slugify(campaign.game_name),
                                             campaign.game_id, campaign.game_name)
        channels.sort(key=lambda c: c.viewers, reverse=True)
        return shuffle_top(channels)

    async def _directory(self, slug: str, game_id: str = "", game_name: str = "") -> list[Channel]:
        """Live channels of a game that have drops switched on."""
        channels = []
        resp = await self.gql(self.op("GameDirectory", {"slug": slug, "limit": 30}))
        for edge in dig(resp, "data", "game", "streams", "edges", default=[]) or []:
            node = edge.get("node") or {}
            b = node.get("broadcaster")
            if not b:
                continue
            channels.append(Channel(
                id=str(b["id"]), login=b["login"], display_name=b.get("displayName", ""),
                game_id=str(dig(node, "game", "id", default=game_id)),
                game_name=dig(node, "game", "name", default=game_name),
                viewers=int(node.get("viewersCount") or 0), stream_id=str(node.get("id", ""))))
        return channels

    # Twitch shows a TV login at most one campaign per channel, so a sub-only one can hide a round
    # you earn by watching. Hidden rounds do turn up in the inventory once a minute has counted.
    async def scout_channels(self, game: str) -> list[Channel]:
        if not self._discovery:
            return []
        channels = await self._directory(slugify(game), game_name=game)
        return sorted(channels, key=lambda c: c.viewers, reverse=True)

    async def scout_minutes(self, game: str) -> dict[str, float]:
        inv = await self.gql(self.op("Inventory"))
        out = {}
        for data in dig(inv, "data", "currentUser", "inventory", "dropCampaignsInProgress", default=[]) or []:
            camp = parse_campaign(data, user_id=self.user_id)
            if camp.game_name.casefold() == game.casefold() and any(not d.claimed for d in camp.drops):
                out[camp.id] = camp.minutes_total
        return out

    def scouted(self, campaign_id: str) -> None:
        self._scouted.add(campaign_id)

    async def check_channel(self, channel: Channel, campaign: Campaign) -> bool:
        infos = await self._stream_info([channel.login])
        user = infos.get(channel.login.casefold())
        ch = channel_from_user(user) if user else None
        return bool(ch and ch.game_id == campaign.game_id)

    # ------------------------------------------------------------------ watching
    async def start_watching(self, channel: Channel) -> None:
        self._watching = channel
        self._stream_url = None

    async def stop_watching(self) -> None:
        self._watching = None
        self._stream_url = None

    async def _get_stream_url(self, channel: Channel) -> str | None:
        if self._stream_url:
            return self._stream_url
        resp = await self.gql(self.op("PlaybackAccessToken", {"login": channel.login}))
        token = dig(resp, "data", "streamPlaybackAccessToken")
        if not token:
            return None
        r = await self.http.request(
            "GET", f"https://usher.ttvnw.net/api/channel/hls/{channel.login}.m3u8",
            params={"sig": token["signature"], "token": token["value"], "allow_source": "true",
                    "player_type": "site"}, ok_statuses=(403, 404), retries=1)
        if r.status_code != 200:
            return None
        lines = [ln.strip() for ln in r.text.splitlines() if ln.strip().startswith("http")]
        if not lines:
            return None
        self._stream_url = lines[-1]  # last variant is usually the potato-quality one
        return self._stream_url

    async def heartbeat(self, channel: Channel) -> bool:
        url = await self._get_stream_url(channel)
        if not url:
            return False
        r = await self.http.request("GET", url, headers={"Connection": "close"},
                                    ok_statuses=(403, 404), retries=1)
        if r.status_code != 200:
            self._stream_url = None  # token probably expired; refetch next time
            return False
        text = re.sub(r'"url": ?".+}",', "", r.text)
        if text.lstrip().startswith(("{", "[")):
            try:
                err = json.loads(text)
                log.debug("Playlist error: %s", err)
            except json.JSONDecodeError:
                pass
            self._stream_url = None
            return False
        chunks = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("http")]
        if not chunks:
            return False
        # HEAD every listed segment (like a player fetching them), zero video downloaded
        for chunk in chunks:
            h = await self.http.request("HEAD", chunk, ok_statuses=(403, 404, 410), retries=1)
            if h.status_code != 200:
                return False
        # and once a minute tell Twitch "minute watched", the event a real player sends
        loop = asyncio.get_running_loop()
        if loop.time() - self._last_spade >= 60:
            self._last_spade = loop.time()
            try:
                await self._send_minute_watched(channel)
            except Exception as exc:   # the HEADs alone still count; never kill the watch
                log.debug("minute-watched event failed: %s", exc)
        return True

    async def _get_spade_url(self, channel: Channel) -> str:
        if self._spade_url:
            return self._spade_url
        url = SPADE_FALLBACK
        try:
            r = await self.http.request("GET", f"https://www.twitch.tv/{channel.login}",
                                        ok_statuses=(403, 404, 555), retries=1)
            m = SPADE_RE.search(r.text)
            if not m:
                js = SETTINGS_RE.search(r.text)
                if js:
                    r2 = await self.http.request("GET", js.group(1), ok_statuses=(403, 404), retries=1)
                    m = SPADE_RE.search(r2.text)
            if m:
                url = m.group(1)
        except Exception as exc:
            log.debug("spade url lookup failed, using the default: %s", exc)
        self._spade_url = url
        return url

    async def _send_minute_watched(self, channel: Channel) -> None:
        payload = minute_watched_payload(channel, self.user_id)
        url = await self._get_spade_url(channel)
        r = await self.http.request("POST", url, data={"data": payload},
                                    ok_statuses=(400, 403, 404), retries=1)
        if r.status_code not in (200, 204):
            log.debug("minute-watched got HTTP %s", r.status_code)
            self._spade_url = None   # look it up again next time

    async def probe_progress(self, channel: Channel, campaign: Campaign) -> float | None:
        resp = await self.gql(self.op("CurrentDrop", {"channelID": channel.id}))
        session = dig(resp, "data", "currentUser", "dropCurrentSession")
        pool = [campaign] + [c for c in self._campaigns if c.id != campaign.id]
        drop_id = str((session or {}).get("dropID"))
        owner = next((c for c in pool if c.drop(drop_id) is not None), None)
        if owner is None:
            # Twitch can name a drop we don't track (a "Just Chatting" one, say) while our drop
            # quietly earns minutes. The inventory has the real numbers.
            await self._minutes_from_inventory(pool)
        else:
            drop = owner.drop(drop_id)
            drop.current_minutes = float(session.get("currentMinutesWatched") or 0)
            if session.get("requiredMinutesWatched"):
                drop.required_minutes = float(session["requiredMinutesWatched"])
            if owner is not campaign:
                log.debug("Twitch is counting %s toward '%s', not '%s'.",
                          channel.login, owner.name, campaign.name)
            if not drop.claimed and not drop.claim_ref and drop.remaining_minutes <= 0 \
                    and self.user_id:
                drop.claim_ref = make_claim_id(self.user_id, owner.id, drop.id)
                drop.claimable = True
        # progress anywhere counts: Twitch picks which eligible campaign a channel feeds
        return sum(c.minutes_total for c in pool)

    async def _minutes_from_inventory(self, pool: list[Campaign]) -> None:
        loop = asyncio.get_running_loop()
        if self._last_inventory and loop.time() - self._last_inventory < INVENTORY_PROBE_SECONDS:
            return
        self._last_inventory = loop.time()
        inv = await self.gql(self.op("Inventory"))
        listed = dig(inv, "data", "currentUser", "inventory", "dropCampaignsInProgress", default=[]) or []
        by_id = {c.id: c for c in pool}
        for data in listed:
            owner = by_id.get(str(data.get("id")))
            for d in (data.get("timeBasedDrops") or []) if owner else []:
                drop, me = owner.drop(str(d.get("id"))), d.get("self") or {}
                if drop is None or drop.claimed:
                    continue
                if me.get("isClaimed"):
                    drop.claimed, drop.claimable = True, False
                    continue
                drop.current_minutes = max(drop.current_minutes, float(me.get("currentMinutesWatched") or 0))
                if not drop.claim_ref and drop.required_minutes > 0 and drop.remaining_minutes <= 0 \
                        and self.user_id:
                    drop.claim_ref = me.get("dropInstanceID") or make_claim_id(self.user_id, owner.id, drop.id)
                    drop.claimable = True

    async def close(self) -> None:
        await self.stop_watching()
        await self.http.close()


# ---------------------------------------------------------------------- parsing (pure, testable)

SPADE_FALLBACK = "https://spade.twitch.tv/track"
SPADE_RE = re.compile(r'"spade_?url": ?"(https://[^"\s]+)"', re.I)
SETTINGS_RE = re.compile(r'src="(https://[\w.]+/config/settings\.[0-9a-f]{32}\.js)"', re.I)


def minute_watched_payload(channel: Channel, user_id: str) -> str:
    """The base64 'minute-watched' event a Twitch player posts to spade every minute."""
    event = [{"event": "minute-watched", "properties": {
        "broadcast_id": str(channel.stream_id), "channel_id": str(channel.id),
        "channel": channel.login, "client_time": now().isoformat(timespec="seconds"),
        "game": channel.game_name, "game_id": str(channel.game_id), "hidden": False,
        "is_live": True, "live": True, "logged_in": True, "minutes_logged": 1, "muted": False,
        "user_id": str(user_id)}}]
    return base64.b64encode(json.dumps(event, separators=(",", ":")).encode()).decode()


def channel_from_user(user: dict) -> Channel | None:
    stream = user.get("stream")
    if not stream:
        return None
    game = dig(user, "broadcastSettings", "game") or {}
    return Channel(id=str(user.get("id", "")), login=user.get("login", ""),
                   display_name=user.get("displayName", ""), game_id=str(game.get("id", "")),
                   game_name=game.get("displayName") or game.get("name", ""),
                   viewers=int(stream.get("viewersCount") or 0), stream_id=str(stream.get("id", "")))


def make_claim_id(user_id: str, campaign_id: str, drop_id: str) -> str:
    """Twitch stopped handing out dropInstanceID in the inventory; the claim id is just
    UserID#CampaignID#DropID (same trick TwitchDropsMiner uses)."""
    return f"{user_id}#{campaign_id}#{drop_id}"


def parse_campaign(data: dict, claimed_benefits: dict | None = None, user_id: str = "") -> Campaign:
    claimed_benefits = claimed_benefits or {}
    game = data.get("game") or {}
    starts = parse_time(data.get("startAt"))
    ends = parse_time(data.get("endAt"))
    allow = data.get("allow") or {}
    channels = []
    if allow.get("channels") and allow.get("isEnabled", True):
        channels = [c.get("name") or c.get("login") for c in allow["channels"] if c.get("name") or c.get("login")]
    drops = []
    for d in data.get("timeBasedDrops") or []:
        me = d.get("self") or {}
        benefits = [e.get("benefit") or {} for e in d.get("benefitEdges") or []]
        name = ", ".join(b.get("name", "?") for b in benefits) or d.get("name", "Mystery box")
        required = float(d.get("requiredMinutesWatched") or 0)
        current = float(me.get("currentMinutesWatched") or 0)
        claim_id = me.get("dropInstanceID")
        is_claimed = bool(me.get("isClaimed"))
        if not me and benefits and all(b.get("id") in claimed_benefits and
                                       claimed_benefits[b["id"]] >= starts for b in benefits):
            # campaign vanished from "in progress" because we already finished it
            is_claimed = True
            current = required
        if not claim_id and not is_claimed and user_id and required > 0 and current >= required:
            # earned, but Twitch didn't give us an instance id: make one, or it rots unclaimed
            claim_id = make_claim_id(user_id, str(data["id"]), str(d["id"]))
        drops.append(Drop(
            id=str(d["id"]), name=name, required_minutes=required, current_minutes=current,
            claimed=is_claimed, claimable=bool(claim_id) and not is_claimed, claim_ref=claim_id,
            starts_at=parse_time(d.get("startAt"), starts), ends_at=parse_time(d.get("endAt"), ends),
            preconditions=[str(p["id"]) for p in d.get("preconditionDrops") or [] if p.get("id")],
            image=next((str(b["imageAssetURL"]) for b in benefits if b.get("imageAssetURL")), ""),
            needs_sub=required <= 0 and int(d.get("requiredSubs") or 0) > 0))
    linked = bool(dig(data, "self", "isAccountConnected", default=True))
    return Campaign(platform="twitch", id=str(data["id"]), name=data.get("name", "?"),
                    game_id=str(game.get("id", "")), game_name=game.get("displayName") or game.get("name", "?"),
                    game_slug=game.get("slug", ""), starts_at=starts, ends_at=ends, linked=linked,
                    link_url=data.get("accountLinkURL", ""), image=str(game.get("boxArtURL") or ""),
                    channels=channels, drops=drops, raw=data)
