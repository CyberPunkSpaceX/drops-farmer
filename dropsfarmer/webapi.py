"""JSON endpoints behind the web pages: alerts, free games, Steam, skipped campaigns, history.

Each handler takes the posted JSON and returns a dict. ValueError/AlertError = a 400 with a
message for the human. Status.serve() checks the X-Requested-With header on every POST."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from .alerts import CHANNELS, AlertError, Alerts
from .extras import FreeGames, Steam
from .games import Skips
from .vpn import Vpn

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
CLIENT_ERRORS = (ValueError, AlertError)


def _ok(message: str) -> dict[str, Any]:
    return {"ok": True, "message": message}


def build_api(status: Any, alerts: Alerts, free: FreeGames, steam: Steam,
              skips: Skips, crew: Any = None, vpn: Vpn | None = None) -> dict[tuple[str, str], Handler]:
    async def get_alerts(_: dict) -> dict:
        return alerts.public()

    async def set_events(data: dict) -> dict:
        alerts.update_events(data)
        return _ok("Saved.")

    def set_channel(ch: str) -> Handler:
        async def handler(data: dict) -> dict:
            alerts.update(ch, data)
            return _ok("Forgotten." if data.get("forget") else "Saved.")
        return handler

    def test_channel(ch: str) -> Handler:
        async def handler(_: dict) -> dict:
            try:
                await alerts.test(ch)
            except AlertError as exc:
                raise AlertError(f"That didn't work: {exc}") from None
            return _ok("Sent. Go check it arrived.")
        return handler

    async def get_free(_: dict) -> dict:
        return free.public()

    async def get_steam(_: dict) -> dict:
        return steam.public(status.games_payload())

    async def connect(data: dict) -> dict:
        return _ok(await steam.connect(data.get("profile", ""), data.get("key", "")))

    async def sync(_: dict) -> dict:
        return _ok(await steam.sync())

    async def disconnect(_: dict) -> dict:
        steam.disconnect()
        return _ok("Steam disconnected and its saved key deleted.")

    async def skip(data: dict) -> dict:
        on = bool(data.get("on", True))
        skips.set(data.get("id", ""), data.get("name", ""), on)
        status.mark_skipped(str(data.get("id", "")), on)
        status.reselect()
        return _ok("Skipped. The farmer moves on." if on else "Back in the queue.")

    async def history(_: dict) -> dict:
        return {"claims": status.claims}

    api: dict[tuple[str, str], Handler] = {
        ("GET", "/api/alerts"): get_alerts, ("POST", "/api/alerts/events"): set_events,
        ("GET", "/api/freegames"): get_free, ("GET", "/api/history"): history,
        ("GET", "/api/steam"): get_steam, ("POST", "/api/steam"): connect,
        ("POST", "/api/steam/sync"): sync, ("POST", "/api/steam/disconnect"): disconnect,
        ("POST", "/api/skip"): skip,
    }

    vpn = vpn or Vpn()

    async def get_vpn(_: dict) -> dict:
        return vpn.public()

    async def check_vpn(_: dict) -> dict:
        return _ok(await vpn.check())

    api["GET", "/api/vpn"], api["POST", "/api/vpn/check"] = get_vpn, check_vpn

    if crew is not None:
        async def add_account(data: dict) -> dict:
            name = await crew.add(str(data.get("platform", "")), data.get("name", ""), data.get("games") or [])
            return _ok(f"Added {name}. Now log it in on its new card above.") | {"name": name}

        async def remove_account(data: dict) -> dict:
            await crew.remove(str(data.get("platform", "")), str(data.get("name", "")))
            return _ok("Removed, and its saved login deleted.")

        async def disconnect(data: dict) -> dict:
            done = await crew.disconnect(str(data.get("platform", "")), str(data.get("name", "")))
            return _ok("Disconnected, and its saved login deleted." if done
                       else "Disconnecting. The farmer is finishing something first, give it a minute.")

        async def account_games(data: dict) -> dict:
            await crew.set_games(str(data.get("platform", "")), str(data.get("name", "")), data.get("games") or [])
            return _ok("Saved. The farmer is re-choosing what to watch.")

        api.update({("POST", "/api/accounts/add"): add_account, ("POST", "/api/accounts/remove"): remove_account,
                    ("POST", "/api/accounts/games"): account_games,
                    ("POST", "/api/accounts/disconnect"): disconnect})
    for ch in CHANNELS:
        api["POST", f"/api/alerts/{ch}"] = set_channel(ch)
        api["POST", f"/api/alerts/{ch}/test"] = test_channel(ch)
    return api
