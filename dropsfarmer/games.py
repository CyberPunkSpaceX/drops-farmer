"""Which games to farm, picked on the /games page and saved in the data volume.

Once you save a platform's picks on the page, they replace that platform's `priority`,
`priority_only` and `exclude` from config.toml (for every account on that platform).
Until then, config.toml rules alone."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

from .config import PlatformConfig, Store, _norm

MODES = ("all", "only")   # all = every game, picks first; only = nothing but the picks
MAX_GAMES = 200
MAX_NAME = 100

# Games that regularly run drop campaigns. A starting point for the picker, not a promise:
# whatever is live right now is pulled from the platforms themselves and shown on top.
POPULAR: dict[str, list[str]] = {
    "twitch": [
        "Rust", "Escape from Tarkov", "Apex Legends", "Overwatch 2", "VALORANT",
        "Call of Duty: Warzone", "Call of Duty: Black Ops 6", "World of Warcraft", "Hearthstone",
        "Diablo IV", "Destiny 2", "Marvel Rivals", "Dead by Daylight", "THE FINALS",
        "Tom Clancy's Rainbow Six Siege", "PUBG: BATTLEGROUNDS", "Counter-Strike", "Lost Ark",
        "Genshin Impact", "Honkai: Star Rail", "Zenless Zone Zero", "Path of Exile 2", "Warframe",
        "World of Tanks", "War Thunder", "Sea of Thieves", "NARAKA: BLADEPOINT", "Delta Force",
        "ARC Raiders", "Black Desert", "Arena Breakout: Infinite", "Throne and Liberty",
        "SMITE 2", "Albion Online", "Rocket League", "Fortnite", "Black Ops 7",
    ],
    "kick": [
        "Rust", "Escape from Tarkov", "Arena Breakout: Infinite", "Marvel Rivals", "Delta Force",
        "Dead by Daylight", "Counter-Strike 2", "PUBG: BATTLEGROUNDS",
    ],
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
        if mode == "only" and not priority:
            raise ValueError("Pick at least one game, or switch to farming every game.")
        entry = {"mode": mode, "priority": priority, "exclude": exclude}
        with self._lock:
            self.data[platform] = entry
            self.store.save(self.STORE_KEY, self.data)
        return entry

    def apply(self, platform: str, cfg: PlatformConfig) -> PlatformConfig:
        """config.toml settings, with the page's picks on top when there are any."""
        entry = self.data.get(platform)
        if not entry:
            return cfg
        return replace(cfg, priority=list(entry.get("priority", [])),
                       priority_only=entry.get("mode") == "only",
                       exclude=list(entry.get("exclude", [])))
