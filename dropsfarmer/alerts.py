"""Alerts by Discord webhook, phone/browser push (ntfy) and email. All free, all optional.

Set up on the /alerts page and saved in the data volume (alerts.json). Webhooks, tokens and
passwords go in but never come back out: the page only learns whether they're set."""

from __future__ import annotations

import asyncio
import logging
import re
import smtplib
import ssl
import time
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit

from .config import Store
from .http import Http, HttpError

log = logging.getLogger("dropsfarmer.alerts")

CHANNELS = ("discord", "push", "email")
SECRETS = {"discord": ("webhook",), "push": ("token",), "email": ("password",)}
EVENTS = {   # name -> on by default
    "claimed": True,       # a drop landed
    "new_campaign": True,  # a campaign went live for one of your picked games
    "login": True,         # an account needs you to log in again
    "free_games": False,   # a new free-to-keep game showed up
}
DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
TOPIC = re.compile(r"^[-_A-Za-z0-9]{1,64}$")
EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+$")


@dataclass
class Alert:
    event: str
    title: str
    text: str
    url: str = ""
    image: str = ""


class AlertError(Exception):
    """Something a human can act on. Never contains a secret."""


def _text(value: Any, limit: int = 300) -> str:
    return str(value if value is not None else "").strip()[:limit]


def check_channel(channel: str, s: dict[str, Any]) -> None:
    """Raise ValueError if these settings can't work."""
    if channel == "discord":
        u = urlsplit(s.get("webhook", ""))
        if u.scheme != "https" or u.hostname not in DISCORD_HOSTS or not u.path.startswith("/api/webhooks/"):
            raise ValueError("That isn't a Discord webhook URL. It starts with https://discord.com/api/webhooks/")
    elif channel == "push":
        u = urlsplit(s.get("server", ""))
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("The ntfy server must be a web address, like https://ntfy.sh")
        if not TOPIC.match(s.get("topic", "")):
            raise ValueError("The topic needs 1 to 64 letters, digits, '-' or '_', with no spaces.")
    else:
        if not s.get("host") or not 0 < s.get("port", 0) < 65536:
            raise ValueError("Fill in the mail server and port, like smtp.gmail.com and 587.")
        if not EMAIL.match(s.get("to", "")) or not EMAIL.match(s.get("sender", "") or s.get("user", "")):
            raise ValueError("Fill in valid email addresses for both 'send to' and the sender.")


class Alerts:
    STORE_KEY = "alerts"

    def __init__(self, store: Store, http: Http, config_webhook: str = ""):
        self.store = store
        self.http = http
        self.data: dict[str, Any] = store.load(self.STORE_KEY)
        if config_webhook and "discord" not in self.data:
            # config.toml's webhook keeps working until something is saved on the page
            self.data["discord"] = {"enabled": True, "webhook": config_webhook}
        self.last_error: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()

    # ----- settings
    def event_on(self, event: str) -> bool:
        return bool(self.data.get("events", {}).get(event, EVENTS.get(event, False)))

    def ready(self, channel: str) -> bool:
        try:
            check_channel(channel, self.data.get(channel) or {})
        except ValueError:
            return False
        return True

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {"events": {e: self.event_on(e) for e in EVENTS}}
        for ch in CHANNELS:
            s = self.data.get(ch) or {}
            shown = {k: v for k, v in s.items() if k not in SECRETS[ch]}
            shown["enabled"] = bool(s.get("enabled"))
            shown["ready"] = self.ready(ch)
            shown["has_secret"] = any(s.get(k) for k in SECRETS[ch])
            shown["error"] = self.last_error.get(ch, "")
            out[ch] = shown
        return out

    def update_events(self, raw: dict[str, Any]) -> None:
        self.data["events"] = {e: bool(raw.get(e, self.event_on(e))) for e in EVENTS}
        self._save()

    def update(self, channel: str, raw: dict[str, Any]) -> None:
        if channel not in CHANNELS:
            raise ValueError("unknown alert channel")
        if raw.get("forget"):
            self.data[channel] = {"enabled": False}   # kept, so a config.toml webhook stays forgotten
            self.last_error.pop(channel, None)
            self._save()
            return
        old = self.data.get(channel) or {}
        if set(raw) == {"enabled"}:   # the on/off switch
            new = {**old, "enabled": bool(raw["enabled"])}
        elif channel == "discord":
            new = {"webhook": _text(raw.get("webhook"), 500)}
        elif channel == "push":
            new = {"server": (_text(raw.get("server")) or "https://ntfy.sh").rstrip("/"),
                   "topic": _text(raw.get("topic"), 100), "token": _text(raw.get("token"))}
        else:
            try:
                port = int(raw.get("port") or 587)
            except (TypeError, ValueError):
                raise ValueError("The port must be a number, usually 587 or 465.") from None
            new = {"host": _text(raw.get("host")), "port": port, "user": _text(raw.get("user")),
                   "password": _text(raw.get("password")), "sender": _text(raw.get("sender")),
                   "to": _text(raw.get("to"))}
        # Blank secret = keep the saved one, but only for the same server, so nobody can
        # point a saved password at a machine of their own.
        same_place = all(new.get(k) == old.get(k) for k in ("server", "host"))
        for k in SECRETS[channel]:
            if not new.get(k) and old.get(k) and same_place:
                new[k] = old[k]
        new["enabled"] = bool(raw.get("enabled", True))
        if new["enabled"]:
            check_channel(channel, new)
        self.data[channel] = new
        self.last_error.pop(channel, None)
        self._save()

    def _save(self) -> None:
        self.store.save(self.STORE_KEY, self.data)

    # ----- sending
    def notify(self, alert: Alert) -> None:
        """Fire and forget: a slow mail server must never hold up the farming."""
        if not self.event_on(alert.event):
            return
        for ch in CHANNELS:
            if (self.data.get(ch) or {}).get("enabled") and self.ready(ch):
                task = asyncio.ensure_future(self._send_quietly(ch, alert))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    async def _send_quietly(self, channel: str, alert: Alert) -> None:
        try:
            await self.send(channel, alert)
        except AlertError as exc:
            log.warning("%s alert failed: %s", channel, exc)

    async def flush(self, timeout: float = 10) -> None:
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=timeout)

    async def test(self, channel: str) -> None:
        if channel not in CHANNELS or not self.ready(channel):
            raise ValueError("Save this alert's settings first.")
        await self.send(channel, Alert("test", "Drops Farmer says hi",
                                       "Alerts work. Your loot will be reported promptly, like a very smug butler."))

    async def send(self, channel: str, alert: Alert) -> None:
        s = dict(self.data.get(channel) or {})
        try:
            if channel == "discord":
                await self._discord(s, alert)
            elif channel == "push":
                await self._push(s, alert)
            else:
                await asyncio.wait_for(asyncio.to_thread(send_email, s, alert), 60)
        except HttpError as exc:   # str(exc) holds the URL, and a webhook URL is a secret
            hint = {401: " (wrong token?)", 403: " (not allowed)", 404: " (deleted or mistyped?)"}.get(exc.status, "")
            err = f"the server answered {exc.status}{hint}"
        except smtplib.SMTPAuthenticationError:
            err = "the mail server rejected the username or password (Gmail needs an app password)"
        except (smtplib.SMTPException, OSError, asyncio.TimeoutError, ValueError) as exc:
            err = f"couldn't reach or use the server ({type(exc).__name__})"
        except Exception as exc:
            err = f"unexpected {type(exc).__name__}"
        else:
            self.last_error.pop(channel, None)
            return
        self.last_error[channel] = f"{time.strftime('%Y-%m-%d %H:%M')} UTC: {err}"
        raise AlertError(err)

    async def _discord(self, s: dict[str, Any], a: Alert) -> None:
        embed: dict[str, Any] = {"title": a.title[:250], "description": a.text[:4000], "color": 0x6D28D9}
        if a.url.startswith("https://"):
            embed["url"] = a.url
        if a.image.startswith("https://"):
            embed["thumbnail"] = {"url": a.image}
        await self.http.request("POST", s["webhook"], retries=1, json={
            "username": "Drops Farmer", "embeds": [embed], "allowed_mentions": {"parse": []}})

    async def _push(self, s: dict[str, Any], a: Alert) -> None:
        body: dict[str, Any] = {"topic": s["topic"], "title": a.title[:200], "message": a.text[:3000]}
        if a.url.startswith("https://"):
            body["click"] = a.url
        headers = {"Authorization": f"Bearer {s['token']}"} if s.get("token") else {}
        await self.http.request("POST", s["server"] + "/", retries=1, json=body, headers=headers)


def send_email(s: dict[str, Any], a: Alert) -> None:
    msg = EmailMessage()
    msg["Subject"] = " ".join(a.title.split())[:200]
    msg["From"] = s.get("sender") or s["user"]
    msg["To"] = s["to"]
    msg.set_content(a.text + (f"\n\n{a.url}" if a.url else "") + "\n\n-- \nDrops Farmer\n")
    ctx = ssl.create_default_context()
    if s["port"] == 465:
        client: smtplib.SMTP = smtplib.SMTP_SSL(s["host"], s["port"], timeout=20, context=ctx)
    else:
        client = smtplib.SMTP(s["host"], s["port"], timeout=20)
    with client:
        if s["port"] != 465:
            if s.get("password"):
                client.starttls(context=ctx)   # a password never travels in the clear
            else:                              # plain LAN relays are fine without one
                client.ehlo()
                if client.has_extn("starttls"):
                    client.starttls(context=ctx)
        if s.get("user") and s.get("password"):
            client.login(s["user"], s["password"])
        client.send_message(msg)
