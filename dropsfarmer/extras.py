"""Free-to-keep games (Epic + GamerPower) and matching your Steam games with drop games.

Epic's promotions feed, GamerPower's API and Steam's wishlist API are free and need no key.
Only reading a Steam *library* needs one (free, from steamcommunity.com/dev/apikey)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from .alerts import Alert
from .config import Store, _norm
from .http import Http, HttpError
from .util import chunked, dig, now, parse_time, sleep_or_stop

log = logging.getLogger("dropsfarmer.extras")

EPIC_URL = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
GAMERPOWER_URL = "https://www.gamerpower.com/api/giveaways"
STEAM_API = "https://api.steampowered.com"


def _https(url: Any) -> str:
    url = str(url or "")
    return url if url.startswith("https://") else ""


# --------------------------------------------------------------------------- free games

def parse_epic(data: Any) -> list[dict[str, Any]]:
    out = []
    for g in dig(data, "data", "Catalog", "searchStore", "elements", default=[]) or []:
        promos = g.get("promotions") or {}
        for key, upcoming in (("promotionalOffers", False), ("upcomingPromotionalOffers", True)):
            offers = [o for group in promos.get(key) or [] for o in group.get("promotionalOffers") or []
                      if dig(o, "discountSetting", "discountPercentage") == 0]   # 0% of the price = free
            if not offers:
                continue
            slugs = [dig(g, "catalogNs", "mappings", 0, "pageSlug"), dig(g, "offerMappings", 0, "pageSlug"),
                     g.get("productSlug")]
            slug = next((s.removesuffix("/home") for s in slugs
                         if isinstance(s, str) and re.fullmatch(r"[\w\-/]+", s)), "")
            images = {i.get("type"): i.get("url") for i in g.get("keyImages") or []}
            price = str(dig(g, "price", "totalPrice", "fmtPrice", "originalPrice", default="") or "")
            out.append({
                "id": f"epic:{g.get('id')}", "title": str(g.get("title") or "?"), "store": "Epic Games",
                "kind": "game", "worth": "" if price in ("", "0") else price,
                "image": _https(images.get("OfferImageWide") or images.get("DieselStoreFrontWide")
                                or images.get("Thumbnail")),
                "url": f"https://store.epicgames.com/en-US/p/{slug}" if slug
                       else "https://store.epicgames.com/en-US/free-games",
                "starts": str(offers[0].get("startDate") or ""), "ends": str(offers[0].get("endDate") or ""),
                "upcoming": upcoming, "source": "Epic Games Store"})
            break
    return out


def parse_gamerpower(data: Any) -> list[dict[str, Any]]:
    out = []
    for g in data if isinstance(data, list) else []:   # "nothing found" comes back as an object
        title = re.sub(r"\s+Giveaway$", "", str(g.get("title") or "?"), flags=re.I)
        m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*(.*)$", title)
        platforms = str(g.get("platforms") or "")
        store = next((s for s in ("Steam", "Epic Games", "GOG", "Itch.io", "Ubisoft", "Origin")
                      if s.lower() in f"{platforms} {title}".lower()), "PC")
        worth, ends = str(g.get("worth") or ""), str(g.get("end_date") or "")
        out.append({
            "id": f"gp:{g.get('id')}", "title": f"{m[1]} {m[3]}".strip() if m else title, "store": store,
            "kind": "game" if str(g.get("type", "")).lower() == "game" else "loot",
            "worth": "" if worth == "N/A" else worth, "image": _https(g.get("image") or g.get("thumbnail")),
            "url": _https(g.get("open_giveaway_url") or g.get("gamerpower_url")), "starts": "",
            "ends": "" if ends == "N/A" else ends[:10],   # its clock has no time zone, so keep the day only
            "upcoming": False, "source": "GamerPower"})
    return out


class FreeGames:
    SEEN_KEY = "freegames_seen"

    def __init__(self, store: Store, http: Http, alerts: Any = None):
        self.store, self.http, self.alerts = store, http, alerts
        self.items: list[dict[str, Any]] = []
        self.updated = ""
        self.errors: dict[str, str] = {}
        self._sources: dict[str, list[dict[str, Any]]] = {}

    def public(self) -> dict[str, Any]:
        t = now()
        live = [g for g in self.items if len(g["ends"]) <= 10 or parse_time(g["ends"], t) >= t]
        return {"items": live, "updated": self.updated, "errors": list(self.errors.values())}

    async def refresh(self) -> None:
        async def grab(name: str, parse: Any, url: str, params: dict[str, str]) -> None:
            try:
                self._sources[name] = parse(await self.http.get_json(url, params=params, retries=1))
                self.errors.pop(name, None)
            except Exception as exc:   # keep yesterday's list rather than an empty page
                log.debug("%s feed failed: %s", name, exc)
                self.errors[name] = f"{name} didn't answer, so its games may be missing or stale."

        await asyncio.gather(
            grab("Epic", parse_epic, EPIC_URL, {"locale": "en-US", "country": "US", "allowCountries": "US"}),
            grab("GamerPower", parse_gamerpower, GAMERPOWER_URL, {"platform": "pc"}))
        epic = self._sources.get("Epic", [])
        known = {_norm(g["title"]) for g in epic}
        rest = [g for g in self._sources.get("GamerPower", [])
                if not (g["store"] == "Epic Games" and _norm(g["title"]) in known)]
        self.items = epic + rest
        self.updated = now().isoformat(timespec="seconds")
        self._announce()

    def _announce(self) -> None:
        games = [g for g in self.items if g["kind"] == "game" and not g["upcoming"]]
        if not games:
            return
        seen = self.store.load(self.SEEN_KEY).get("ids")
        fresh = [g for g in games if g["id"] not in (seen or [])]
        if seen is not None and fresh and self.alerts:   # first run only takes notes
            lines = [f"• {g['title']} ({g['store']})" + (f", normally {g['worth']}" if g["worth"] else "")
                     for g in fresh[:15]]
            self.alerts.notify(Alert("free_games", f"{len(fresh)} new free game{'s' if len(fresh) > 1 else ''} to keep",
                                     "\n".join(lines), fresh[0]["url"], fresh[0]["image"]))
        if fresh or seen is None:
            self.store.save(self.SEEN_KEY, {"ids": ((seen or []) + [g["id"] for g in fresh])[-1000:]})

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.refresh()
            except Exception as exc:
                log.warning("Free games refresh failed: %s", exc)
            if await sleep_or_stop(3600, stop):
                return


# --------------------------------------------------------------------------- steam

# Steam's name -> what Twitch/Kick call it, where punctuation alone doesn't explain it
_ALIASES = {_norm(a): _norm(b) for a, b in {
    "Counter-Strike 2": "Counter-Strike", "Overwatch": "Overwatch 2",
    "Tom Clancy's Rainbow Six Siege X": "Tom Clancy's Rainbow Six Siege",
    "Rainbow Six Siege": "Tom Clancy's Rainbow Six Siege",
    "Warhammer 40,000: Space Marine II": "Warhammer 40,000: Space Marine 2",
    "Grand Theft Auto V Legacy": "Grand Theft Auto V", "Grand Theft Auto V Enhanced": "Grand Theft Auto V",
    "FINAL FANTASY XIV": "Final Fantasy XIV Online", "The Elder Scrolls Online: Tamriel Unlimited": "The Elder Scrolls Online",
}.items()}


def canon(name: str) -> str:
    n = _norm(name)
    return _ALIASES.get(n, n)


class Steam:
    STORE_KEY = "steam"

    def __init__(self, store: Store, http: Http):
        self.store, self.http = store, http
        self.data: dict[str, Any] = store.load(self.STORE_KEY)

    def public(self, platforms: dict[str, Any]) -> dict[str, Any]:
        """`platforms` is Status.games_payload(): the drop games we can match against."""
        out: dict[str, Any] = {k: self.data.get(k, "") for k in ("steamid", "synced", "note")}
        out["has_key"] = bool(self.data.get("key"))
        known: dict[str, dict[str, Any]] = {}
        for platform, p in platforms.items():
            for g in p["games"]:
                known.setdefault(canon(g["name"]), {})[platform] = {
                    "name": g["name"], "active": g["active"], "upcoming": g["upcoming"]}
        matches: dict[str, dict[str, Any]] = {}
        for where in ("library", "wishlist"):
            games = self.data.get(where) or []
            out[where + "_count"] = len(games)
            for g in games:
                hit = known.get(canon(g["name"]))
                if hit and canon(g["name"]) not in matches:
                    matches[canon(g["name"])] = {"appid": g["appid"], "name": g["name"], "where": where, "platforms": hit}
        out["matches"] = sorted(matches.values(), key=lambda m: (
            -sum(p["active"] for p in m["platforms"].values()), m["name"].casefold()))
        return out

    async def connect(self, profile: str, key: str = "") -> str:
        profile, key = str(profile or "").strip(), str(key or "").strip()
        if key and not re.fullmatch(r"[0-9A-Fa-f]{32}", key):
            raise ValueError("A Steam Web API key is 32 letters and digits (0-9, A-F).")
        key = key or self.data.get("key", "")
        steamid = await self._resolve(profile, key)
        return await self._sync(steamid, key)

    async def sync(self) -> str:
        if not self.data.get("steamid"):
            raise ValueError("Connect a Steam profile first.")
        return await self._sync(self.data["steamid"], self.data.get("key", ""))

    def disconnect(self) -> None:
        self.data = {}
        self.store.delete(self.STORE_KEY)

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        try:
            return await self.http.get_json(f"{STEAM_API}/{path}", params=params, retries=1)
        except HttpError as exc:
            if exc.status in (401, 403):
                raise ValueError("Steam rejected the API key.") from None
            raise ValueError(f"Steam answered {exc.status}. Try again in a minute.") from None
        except Exception as exc:
            raise ValueError(f"Couldn't reach Steam ({type(exc).__name__}).") from None

    async def _resolve(self, profile: str, key: str) -> str:
        m = re.fullmatch(r"(?:https?://)?(?:www\.)?steamcommunity\.com/(profiles|id)/([^/?#]+)/?.*", profile)
        ident = m[2] if m else profile
        if re.fullmatch(r"7656119\d{10}", ident):
            return ident
        if not re.fullmatch(r"[\w-]{2,64}", ident):
            raise ValueError("Paste your Steam profile link, or the 17-digit Steam ID.")
        if key:
            data = await self._get("ISteamUser/ResolveVanityURL/v1/", {"key": key, "vanityurl": ident})
            found = dig(data, "response", "steamid", default="")
        else:
            try:
                resp = await self.http.request("GET", f"https://steamcommunity.com/id/{ident}/", params={"xml": "1"}, retries=1)
            except Exception as exc:
                raise ValueError(f"Couldn't look up that Steam name ({type(exc).__name__}). "
                                 "Use the 17-digit Steam ID instead.") from None
            hit = re.search(r"<steamID64>(\d{17})</steamID64>", resp.text or "")
            found = hit[1] if hit else ""
        if not found:
            raise ValueError(f"Steam doesn't know anyone called {ident!r}.")
        return found

    async def _sync(self, steamid: str, key: str) -> str:
        library: list[dict[str, Any]] = []
        notes = []
        if key:
            data = await self._get("IPlayerService/GetOwnedGames/v1/", {
                "key": key, "steamid": steamid, "include_appinfo": "1", "include_played_free_games": "1"})
            library = [{"appid": g["appid"], "name": g["name"]}
                       for g in dig(data, "response", "games", default=[]) or [] if g.get("name")]
            if not library:
                notes.append("Steam shows no games. Set 'Game details' to Public in your Steam privacy settings, then sync again.")
        else:
            notes.append("Without an API key Steam only shows your wishlist. Add a free key to match your whole library.")
        data = await self._get("IWishlistService/GetWishlist/v1/", {"steamid": steamid})
        ids = [i["appid"] for i in dig(data, "response", "items", default=[]) or [] if i.get("appid")][:1000]
        wishlist = []
        for batch in chunked(ids, 100):
            q = {"ids": [{"appid": i} for i in batch], "context": {"language": "english", "country_code": "US"}}
            data = await self._get("IStoreBrowseService/GetItems/v1/", {"input_json": json.dumps(q)})
            wishlist += [{"appid": g["appid"], "name": g["name"]}
                         for g in dig(data, "response", "store_items", default=[]) or [] if g.get("name") and g.get("appid")]
        self.data = {"steamid": steamid, "key": key, "library": library, "wishlist": wishlist,
                     "note": " ".join(notes), "synced": now().isoformat(timespec="seconds")}
        self.store.save(self.STORE_KEY, self.data)
        return f"Synced {len(library)} library and {len(wishlist)} wishlist games."
