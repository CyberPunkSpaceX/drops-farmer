"""A tiny read-only status page, so you can check on the farmer (and see the Twitch login
code) without spelunking through container logs. No framework, no auth, no secrets shown.
Put it behind a reverse proxy with an access list if it's reachable from anywhere scary."""

from __future__ import annotations

import asyncio
import html
import json
import logging
from datetime import datetime
from typing import Any

from . import __version__
from .util import now

log = logging.getLogger("dropsfarmer.status")


class Status:
    def __init__(self) -> None:
        self.started = now()
        self.platforms: dict[str, dict[str, Any]] = {}
        self.claims: list[dict[str, str]] = []

    def p(self, name: str) -> dict[str, Any]:
        return self.platforms.setdefault(name, {"state": "starting", "account": "", "login": None,
                                                "error": "", "watching": None, "campaigns": []})

    def set(self, name: str, **fields: Any) -> None:
        self.p(name).update(fields)
        self.p(name)["updated"] = now().isoformat(timespec="seconds")

    def claimed(self, platform: str, drop: str, campaign: str, game: str) -> None:
        self.claims.insert(0, {"at": now().isoformat(timespec="seconds"), "platform": platform,
                               "drop": drop, "campaign": campaign, "game": game})
        del self.claims[50:]

    def snapshot(self) -> dict[str, Any]:
        return {"version": __version__, "started": self.started.isoformat(timespec="seconds"),
                "platforms": self.platforms, "claims": self.claims}


def _esc(v: Any) -> str:
    return html.escape(str(v if v is not None else ""))


def render_html(s: dict[str, Any]) -> str:
    cards = []
    for name, p in s["platforms"].items():
        rows = []
        login = p.get("login")
        if login:
            rows.append(f'<div class="login">Log in: open <a href="{_esc(login["uri"])}" target="_blank">'
                        f'{_esc(login["uri"])}</a> and enter <code>{_esc(login["code"])}</code></div>')
        if p.get("error"):
            rows.append(f'<div class="err">{_esc(p["error"])}</div>')
        w = p.get("watching")
        if w:
            rows.append(f'<p>Watching <b>{_esc(w["channel"])}</b> for <b>{_esc(w["campaign"])}</b> '
                        f'({_esc(w["game"])}): {_esc(w["drop"])} at {_esc(w["progress"])}</p>')
        camps = "".join(
            f"<tr><td>{_esc(c['game'])}</td><td>{_esc(c['name'])}</td><td>{_esc(c['progress'])}</td>"
            f"<td>{_esc(c['ends'])}</td></tr>" for c in p.get("campaigns", []))
        if camps:
            rows.append("<table><tr><th>Game</th><th>Campaign</th><th>Progress</th><th>Ends</th></tr>"
                        f"{camps}</table>")
        cards.append(f'<section><h2>{_esc(name)} <span class="st">{_esc(p.get("state"))}</span></h2>'
                     f'<p class="muted">Account: {_esc(p.get("account") or "-")} · updated {_esc(p.get("updated", "-"))}</p>'
                     f'{"".join(rows)}</section>')
    claims = "".join(f"<li>{_esc(c['at'])} [{_esc(c['platform'])}] {_esc(c['drop'])} "
                     f"<span class='muted'>({_esc(c['game'])})</span></li>" for c in s["claims"]) or "<li>None yet. Patience, grasshopper.</li>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="15"><title>Drops Farmer</title><style>
:root{{--bg:#f6f6f4;--fg:#1d1d1b;--card:#fff;--muted:#6b6b66;--accent:#7c3aed;--err:#b42318;--line:#e3e3de}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--fg:#ececea;--card:#1f1f1d;--muted:#9a9a94;--accent:#a78bfa;--err:#f97066;--line:#33332f}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0;padding:16px;max-width:900px;margin:auto}}
section{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:12px 0}}
h1{{font-size:22px}} h2{{font-size:18px;margin:4px 0}} .st{{font-size:13px;color:var(--accent);font-weight:500}}
.muted{{color:var(--muted);font-size:13px}} .err{{color:var(--err)}} code{{font-size:20px;font-weight:700;letter-spacing:2px}}
.login{{border:2px dashed var(--accent);border-radius:8px;padding:10px;margin:8px 0}}
table{{width:100%;border-collapse:collapse;font-size:14px}} td,th{{text-align:left;padding:4px 6px;border-top:1px solid var(--line)}}
a{{color:var(--accent)}}</style></head><body>
<h1>⛏ Drops Farmer <span class="muted">v{_esc(s['version'])} · up since {_esc(s['started'])}</span></h1>
{''.join(cards) or '<p>Warming up...</p>'}
<section><h2>Recent claims</h2><ul>{claims}</ul></section>
<p class="muted">JSON at <a href="/api/status">/api/status</a>. Refreshes every 15 s.</p></body></html>"""


async def serve(status: Status, port: int, host: str = "0.0.0.0") -> asyncio.base_events.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            while (await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b"\n", b""):
                pass
            parts = line.decode("latin-1").split()
            path = parts[1].split("?")[0] if len(parts) > 1 else "/"
            if path == "/healthz":
                code, ctype, body = 200, "text/plain", b"ok"
            elif path == "/api/status":
                code, ctype, body = 200, "application/json", json.dumps(status.snapshot()).encode()
            elif path == "/":
                code, ctype, body = 200, "text/html; charset=utf-8", render_html(status.snapshot()).encode()
            else:
                code, ctype, body = 404, "text/plain", b"nothing here but tumbleweeds"
            writer.write(f"HTTP/1.1 {code} {'OK' if code == 200 else 'Not Found'}\r\nContent-Type: {ctype}\r\n"
                         f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except Exception as exc:  # pragma: no cover - broken clients
            log.debug("status request failed: %s", exc)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, host, port)
    log.info("Status page on http://%s:%d/", host, port)
    return server


def fmt_ends(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC")
