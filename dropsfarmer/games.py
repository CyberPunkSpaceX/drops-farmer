"""Which games to farm, picked on the /games page and saved in the data volume.

Once you save a platform's picks on the page, they replace that platform's `priority`,
`priority_only` and `exclude` from config.toml (for every account on that platform).
Until then, config.toml rules alone."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

from .config import ORDERS, PlatformConfig, Store, _norm

MODES = ("all", "only")   # all = every game, picks first; only = nothing but the picks
MAX_GAMES = 200
MAX_NAME = 100

# Games that have run drop campaigns before. A starting point for the picker, not a promise:
# whatever is live right now is pulled from the platforms themselves and shown on top. Names
# must match how the platform spells the game (case and punctuation don't matter).
_COMMON = [
        "Albion Online", "AION 2", "Apex Legends", "ARC Raiders", "Arena Breakout: Infinite",
        "ARK: Survival Ascended", "Battlefield 6", "Black Desert", "Brawlhalla",
        "Call of Duty: Black Ops 6", "Call of Duty: Black Ops 7", "Call of Duty: Warzone",
        "Conan Exiles", "Counter-Strike", "Crossout", "DayZ", "Dead by Daylight", "Delta Force",
        "Destiny 2", "Diablo IV", "Diablo Immortal", "Dota 2", "Dune: Awakening",
        "Elden Ring Nightreign", "Enlisted", "Escape from Tarkov", "Escape from Tarkov: Arena",
        "EVE Online", "Final Fantasy XIV Online", "Fortnite", "Genshin Impact", "Guild Wars 2",
        "Hearthstone", "Helldivers 2", "Heroes of the Storm", "Honkai: Star Rail",
        "Hunt: Showdown 1896", "League of Legends", "Last Epoch", "Lost Ark",
        "Magic: The Gathering Arena", "MapleStory", "Marvel Rivals", "Marvel Snap", "Mechabellum",
        "Minecraft", "Monster Hunter Wilds", "NARAKA: BLADEPOINT", "Neverwinter",
        "New World: Aeternum", "Old School RuneScape", "Once Human", "Overwatch 2", "Paladins",
        "Path of Exile", "Path of Exile 2", "Phantasy Star Online 2: New Genesis",
        "PUBG: BATTLEGROUNDS", "Rocket League", "RuneScape", "Rust", "SCUM", "Sea of Thieves",
        "SMITE 2", "Splitgate 2", "Star Citizen", "Star Trek Online", "StarCraft II",
        "Street Fighter 6", "Tekken 8", "The Elder Scrolls Online", "The First Descendant",
        "THE FINALS", "Throne and Liberty", "Tom Clancy's Rainbow Six Siege",
        "Torchlight: Infinite", "Tower of Fantasy", "VALORANT", "War Thunder", "Warframe",
        "Warhammer 40,000: Darktide", "Warhammer 40,000: Space Marine 2", "World of Tanks",
        "World of Tanks Blitz", "World of Warcraft", "World of Warships",
        "World of Warships: Legends", "Wuthering Waves", "Zenless Zone Zero",
]
POPULAR: dict[str, list[str]] = {
    "twitch": _COMMON,
    # Kick runs fewer campaigns; its own regulars plus the usual suspects
    "kick": sorted(set(_COMMON) | {
        "Arkheron", "Counter-Strike 2", "Grand Theft Auto V", "Grand Theft Auto VI (GTA)",
        "Return Of The King", "Special Events",
    }, key=str.casefold),
}


norm = _norm   # 'THE FINALS' == 'The Finals' == 'the-finals'


def _clean_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("expected a list of game names")
    out: list[str] = []
    seen: set[str] = set()
    for item in value[:MAX_GAMES]:
        name = str(item).strip()[:MAX_NAME]
        if name and norm(name) and norm(name) not in seen:
            seen.add(norm(name))
            out.append(name)
    return out


class GameSettings:
    """Per-platform picks from the web page, stored as games.json."""

    STORE_KEY = "games"

    def __init__(self, store: Store):
        self.store = store
        self._lock = threading.Lock()
        self.data: dict[str, dict[str, Any]] = store.load(self.STORE_KEY)

    def get(self, platform: str) -> dict[str, Any] | None:
        return self.data.get(platform)

    def update(self, platform: str, raw: dict[str, Any]) -> dict[str, Any]:
        if platform not in POPULAR:
            raise ValueError(f"unknown platform {platform!r}")
        if raw.get("reset"):
            with self._lock:
                self.data.pop(platform, None)
                self.store.save(self.STORE_KEY, self.data)
            return {}
        mode = str(raw.get("mode", "all"))
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        priority = _clean_list(raw.get("priority", []))
        exclude = [g for g in _clean_list(raw.get("exclude", []))
                   if norm(g) not in {norm(p) for p in priority}]
        entry = {"mode": mode, "priority": priority, "exclude": exclude}
        old = self.data.get(platform) or {}
        for key in ("order", "take_turns"):   # callers that don't know these settings mustn't undo them
            if key in raw or key in old:
                entry[key] = raw.get(key, old.get(key))
        if entry.get("order", "priority") not in ORDERS:
            raise ValueError(f"order must be one of {ORDERS}")
        if not isinstance(entry.get("take_turns", False), bool):
            raise ValueError("take_turns must be true or false")
        with self._lock:
            self.data[platform] = entry
            self.store.save(self.STORE_KEY, self.data)
        return entry

    def apply(self, platform: str, cfg: PlatformConfig) -> PlatformConfig:
        """config.toml settings, with the page's picks on top when there are any."""
        entry = self.data.get(platform)
        if entry:
            cfg = replace(cfg, order=entry.get("order", cfg.order), take_turns=entry.get("take_turns", cfg.take_turns))
        if cfg.own_games:   # this account has its own list
            return replace(cfg, priority=list(cfg.own_games), priority_only=True, exclude=[])
        if not entry:
            return cfg
        return replace(cfg, priority=list(entry.get("priority", [])),
                       priority_only=entry.get("mode") == "only",
                       exclude=list(entry.get("exclude", [])))


class Skips:
    """Campaigns you told the farmer to leave alone, stored as skips.json."""

    STORE_KEY = "skips"
    KEEP = 500

    def __init__(self, store: Store):
        self.store = store
        self.data: dict[str, dict[str, Any]] = store.load(self.STORE_KEY)

    def ids(self) -> set[str]:
        return set(self.data)

    def set(self, campaign_id: str, name: str = "", on: bool = True) -> None:
        campaign_id = str(campaign_id or "").strip()[:200]
        if not campaign_id:
            raise ValueError("which campaign?")
        self.data.pop(campaign_id, None)
        if on:
            self.data[campaign_id] = {"name": str(name)[:MAX_NAME]}
            self.data = dict(list(self.data.items())[-self.KEEP:])   # oldest first out
        self.store.save(self.STORE_KEY, self.data)


class Turns:
    """Who is farming which game, for accounts that take turns. One account per game and platform."""

    def __init__(self) -> None:
        self.holders: dict[tuple[str, str], Any] = {}

    def take(self, who: Any, platform: str, game: str) -> bool:
        return self.holders.setdefault((platform, norm(game)), who) is who

    def holder(self, platform: str, game: str) -> Any:
        return self.holders.get((platform, norm(game)))

    def release(self, who: Any, keep: str | None = None) -> None:
        """Give up this account's games, except `keep`."""
        for key in [k for k, h in self.holders.items() if h is who and (keep is None or k[1] != norm(keep))]:
            del self.holders[key]
