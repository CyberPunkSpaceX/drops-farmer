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
from .pages import GAMES_BODY, GAMES_JS, INVENTORY_BODY, INVENTORY_JS, render_page
from .util import now

log = logging.getLogger("dropsfarmer.status")


class Status:
    def __init__(self) -> None:
        self.started = now()
        self.platforms: dict[str, dict[str, Any]] = {}
        self.claims: list[dict[str, str]] = []
        # name -> async callable(dict) -> str, used by the login page (e.g. "kick_token")
        self.actions: dict[str, Any] = {}
        self.games: Any = None                      # GameSettings, when the farmer runs
        self.config_games: dict[str, dict[str, Any]] = {}   # config.toml picks, per platform
        self.on_reselect: list[Any] = []            # callables: re-pick campaigns now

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


    def reselect(self) -> None:
        for cb in self.on_reselect:
            cb()

    def games_payload(self) -> dict[str, Any]:
        """Everything the /games page needs: live drop games, popular ones, and current picks."""
        from .games import POPULAR, norm
        out: dict[str, Any] = {}
        for platform, popular in POPULAR.items():
            accounts = [p for p in self.platforms.values() if p.get("platform") == platform]
            if not accounts:
                continue
            live: dict[str, dict[str, Any]] = {}
            for acct in accounts:
                for c in acct.get("inventory") or []:
                    g = live.setdefault(norm(c["game"]), {"name": c["game"], "image": c.get("image", ""),
                                                          "active": 0, "upcoming": 0, "unlinked": False,
                                                          "link_url": "", "ids": set()})
                    if c["id"] in g["ids"]:
                        continue
                    g["ids"].add(c["id"])
                    g["active" if c["state"] == "active" else "upcoming"] += 1
                    g["image"] = g["image"] or c.get("image", "")
                    if not c.get("linked", True):
                        g["unlinked"], g["link_url"] = True, c.get("link_url", "")
            games = [{k: v for k, v in g.items() if k != "ids"} | {"live": True} for g in live.values()]
            games.sort(key=lambda g: (-g["active"], -g["upcoming"], g["name"].casefold()))
            for name in sorted(popular, key=str.casefold):
                if norm(name) not in live:
                    games.append({"name": name, "image": "", "active": 0, "upcoming": 0,
                                  "unlinked": False, "link_url": "", "live": False})
            saved = self.games.get(platform) if self.games is not None else None
            out[platform] = {"games": games, "saved": bool(saved),
                             "settings": saved or self.config_games.get(platform, {"mode": "all", "priority": [], "exclude": []})}
        return out


def _esc(v: Any) -> str:
    return html.escape(str(v if v is not None else ""))


def render_html(s: dict[str, Any]) -> str:
    cards = []
    for name, p in s["platforms"].items():
        rows = []
        login = p.get("login")
        if p.get("state") == "needs login" and not login:
            rows.append('<div class="login">Not logged in. <a href="/login">Log in here</a>.</div>')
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
<p class="muted"><a href="/games">Pick games</a> · <a href="/inventory">Inventory</a> · <a href="/login">Log in / change accounts</a> · JSON at <a href="/api/status">/api/status</a> · refreshes every 15 s.</p></body></html>"""


LOGIN_CSS = """
:root{--bg:#f6f6f4;--fg:#1d1d1b;--card:#fff;--muted:#6b6b66;--accent:#7c3aed;--ok:#067647;--err:#b42318;--line:#e3e3de}
@media (prefers-color-scheme:dark){:root{--bg:#151514;--fg:#ececea;--card:#1f1f1d;--muted:#9a9a94;--accent:#a78bfa;--ok:#47cd89;--err:#f97066;--line:#33332f}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,sans-serif;margin:0 auto;padding:16px;max-width:760px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:14px 0}
h1{font-size:22px;margin:8px 0} h2{font-size:18px;margin:2px 0 8px} ol{padding-left:20px} li{margin:6px 0}
.muted{color:var(--muted);font-size:13px} .ok{color:var(--ok)} .err{color:var(--err)}
.code{font:700 28px/1.2 ui-monospace,monospace;letter-spacing:4px;margin:6px 0}
.bm{display:inline-block;background:var(--accent);color:#fff;padding:8px 14px;border-radius:8px;text-decoration:none;font-weight:600;cursor:grab}
textarea{width:100%;min-height:70px;font:13px ui-monospace,monospace;padding:8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg)}
button{background:var(--accent);color:#fff;border:0;padding:8px 14px;border-radius:8px;font-weight:600;cursor:pointer}
a{color:var(--accent)} details{margin-top:10px}
"""

LOGIN_JS = r"""
function el(tag, attrs, ...kids){ const e=document.createElement(tag);
  for (const [k,v] of Object.entries(attrs||{})) { if (k==='text') e.textContent=v; else if (k==='html') e.innerHTML=v; else e.setAttribute(k,v); }
  for (const k of kids) if (k) e.append(k); return e; }
function show(e, ok, text){ e.className = ok ? 'ok' : 'err'; e.textContent = text; }

function bookmarklet(acct){
  return "javascript:(()=>{if(location.hostname.indexOf('kick.com')<0){alert('Open kick.com and log in first, then click this bookmark.');return}"
    + "var m=document.cookie.match(/(?:^|;\\s*)session_token=([^;]+)/);"
    + "if(!m){window.open('" + location.origin + "/login#acct=" + encodeURIComponent(acct) + "&nocookie=1','_blank');return}"
    + "window.open('" + location.origin + "/login#acct=" + encodeURIComponent(acct) + "&kick='+encodeURIComponent(decodeURIComponent(m[1])),'_blank')})()";
}

async function sendKick(acct, token){
  const out = document.getElementById('kick-result-' + acct) || document.getElementById('global-result');
  show(out, true, 'Checking the token with Kick...');
  try {
    const r = await fetch('/api/login/kick/' + encodeURIComponent(acct), {method:'POST',
      headers:{'Content-Type':'application/json','X-Requested-With':'dropsfarmer'},
      body: JSON.stringify({token})});
    const j = await r.json();
    show(out, j.ok, j.message);
    const box = document.getElementById('kick-token-' + acct); if (j.ok && box) box.value = '';
  } catch (e) { show(out, false, 'Could not reach the farmer: ' + e); }
  refresh();
}

const cards = {};
function card(key, p){
  const acct = p.account_name || 'default', title = p.platform === 'kick' ? 'Kick' : 'Twitch';
  const label = acct === 'default' ? title : title + ' · ' + acct;
  const sec = el('section', {}, el('h2', {text: label}), el('p', {id: 'state-' + key, class: 'muted', text: 'Checking...'}));
  if (p.proxy) sec.append(el('p', {class:'muted', text: 'Routed through ' + p.proxy}));
  if (p.platform === 'twitch') {
    const box = el('div', {id: 'code-' + key, hidden: ''},
      el('ol', {}, el('li', {}, 'Open ', el('a', {id: 'link-' + key, target: '_blank', rel: 'noopener'}), ' (log in to Twitch as this account there).'),
        el('li', {}, 'Type this code:', el('div', {class: 'code', id: 'ucode-' + key})),
        el('li', {html: 'Click <b>Activate</b>. This page notices by itself within a few seconds.'})));
    sec.append(box, el('p', {class: 'muted', text: 'The farmer asks Twitch for a code whenever this account has no valid login.'}));
  } else {
    const a = el('a', {class: 'bm', text: 'Send Kick login' + (acct === 'default' ? '' : ' (' + acct + ')')}); a.href = bookmarklet(acct);
    // Clicking it here does nothing useful: it has to be bookmarked, then clicked while on kick.com
    a.onclick = (ev) => { ev.preventDefault(); show(document.getElementById('kick-result-' + acct), false,
      "Don't click it here. Drag it onto your bookmarks bar (Firefox: Ctrl+Shift+B shows the bar, or right-click the button > Bookmark Link), then click the bookmark while you're on kick.com."); };
    const ta = el('textarea', {id: 'kick-token-' + acct, placeholder: 'session_token value', autocomplete: 'off', spellcheck: 'false'});
    const btn = el('button', {text: 'Save Kick login'}); btn.onclick = () => { const t = ta.value.trim(); if (t) sendKick(acct, t); };
    sec.append(
      el('ol', {}, el('li', {}, 'Drag this button onto your bookmarks bar (one time only): ', a),
        el('li', {html: 'Go to <a href="https://kick.com" target="_blank" rel="noopener">kick.com</a> and log in as this account.'}),
        el('li', {html: 'While on kick.com, click the bookmark. A new tab opens here and says &quot;Logged in as ...&quot;.'})),
      el('p', {id: 'kick-result-' + acct, class: 'muted'}),
      el('details', {id: 'kick-paste-' + acct}, el('summary', {text: "Bookmark didn't work? Paste the token instead"}),
        el('p', {class: 'muted', html: 'On kick.com press F12, then open <b>Storage</b> (Firefox) or <b>Application</b> (Chrome/Edge) → Cookies → https://kick.com. Copy the value of <code>session_token</code> and paste it here.'}),
        ta, el('p', {}, btn)));
  }
  return sec;
}

async function refresh(){
  let s; try { s = await (await fetch('/api/status', {cache:'no-store'})).json(); } catch (e) { return; }
  const root = document.getElementById('accounts');
  for (const [key, p] of Object.entries(s.platforms)) {
    if (!p.platform) continue;
    if (!cards[key]) { cards[key] = card(key, p); root.append(cards[key]); }
    const st = document.getElementById('state-' + key);
    if (p.account) show(st, true, 'Logged in as ' + p.account + ' (' + p.state + ')');
    else show(st, false, p.state + (p.error ? ': ' + p.error : ''));
    if (p.platform === 'twitch') {
      const box = document.getElementById('code-' + key);
      if (p.login) { box.hidden = false; const l = document.getElementById('link-' + key);
        l.href = p.login.uri; l.textContent = p.login.uri; document.getElementById('ucode-' + key).textContent = p.login.code; }
      else box.hidden = true;
    }
  }
  if (!Object.keys(cards).length) root.textContent = 'No accounts are enabled in this farmer.';
}

if (location.hash.includes('kick=')) {
  const q = new URLSearchParams(location.hash.slice(1));
  history.replaceState(null, '', location.pathname);   // don't leave the token in the address bar
  refresh().then(() => sendKick(q.get('acct') || 'default', q.get('kick') || ''));
} else if (location.hash.includes('nocookie=')) {
  const acct = new URLSearchParams(location.hash.slice(1)).get('acct') || 'default';
  history.replaceState(null, '', location.pathname);
  refresh().then(() => {
    const d = document.getElementById('kick-paste-' + acct); if (d) d.open = true;
    show(document.getElementById('kick-result-' + acct) || document.getElementById('global-result'), false,
      "Kick doesn't let bookmarks read its login cookie in this browser. Use the paste box below instead (takes 30 seconds).");
  });
} else { refresh(); }
setInterval(refresh, 4000);
"""


def render_login(s: dict[str, Any]) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drops Farmer Login</title><style>{LOGIN_CSS}</style></head><body>
<h1>🔑 Log in to Drops Farmer</h1>
<p class="muted"><a href="/">← back to the status page</a>. Logins are saved in the farmer's data volume and never leave this server.</p>
<p id="global-result" class="muted"></p>
<div id="accounts"></div>
<p class="muted">Anyone who can open this page can log the farmer into a different account, so keep it LAN/VPN-only.</p>
<script>{LOGIN_JS}</script></body></html>"""


MAX_BODY = 16_384


async def _read_request(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str], bytes]:
    line = await asyncio.wait_for(reader.readline(), 10)
    headers: dict[str, str] = {}
    while True:
        h = await asyncio.wait_for(reader.readline(), 10)
        if h in (b"\r\n", b"\n", b""):
            break
        k, _, v = h.decode("latin-1").partition(":")
        headers[k.strip().lower()] = v.strip()
    parts = line.decode("latin-1").split()
    method = parts[0].upper() if parts else "GET"
    path = parts[1].split("?")[0] if len(parts) > 1 else "/"
    body = b""
    length = int(headers.get("content-length") or 0)
    if 0 < length <= MAX_BODY:
        body = await asyncio.wait_for(reader.readexactly(length), 10)
    return method, path, headers, body


REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}


async def handle_games(status: Status, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict]:
    if headers.get("x-requested-with") != "dropsfarmer":
        return 403, {"ok": False, "message": "missing X-Requested-With header"}
    if path == "/api/refresh":
        status.reselect()
        return 200, {"ok": True, "message": "Refreshing campaigns now."}
    if status.games is None:
        return 404, {"ok": False, "message": "Game picks aren't available in this mode."}
    platform = path.strip("/").split("/")[-1]
    try:
        data = json.loads(body or b"{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        status.games.update(platform, data)
    except (ValueError, json.JSONDecodeError) as exc:
        return 400, {"ok": False, "message": str(exc)}
    status.reselect()
    msg = ("Back to the config.toml game list." if data.get("reset")
           else "Saved. The farmer is re-choosing what to watch.")
    return 200, {"ok": True, "message": msg}


async def handle_action(status: Status, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict]:
    # A custom header can't be sent cross-site without a CORS preflight, which we never
    # answer, so random web pages can't post logins into your farmer.
    if headers.get("x-requested-with") != "dropsfarmer":
        return 403, {"ok": False, "message": "missing X-Requested-With header"}
    parts = path.strip("/").split("/")   # api / login / kick [/ account]
    platform = parts[2] if len(parts) > 2 else ""
    account = parts[3] if len(parts) > 3 and parts[3] else "default"
    action = status.actions.get(f"{platform}_token:{account}") if platform == "kick" else None
    if action is None:
        return 404, {"ok": False, "message": "That platform isn't enabled in this farmer."}
    try:
        data = json.loads(body or b"{}")
    except json.JSONDecodeError:
        return 400, {"ok": False, "message": "bad JSON"}
    try:
        account = await action(data)
    except Exception as exc:
        return 400, {"ok": False, "message": str(exc)}
    return 200, {"ok": True, "message": f"Logged in as {account}. Back to the fields!"}


async def serve(status: Status, port: int, host: str = "0.0.0.0") -> asyncio.base_events.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            method, path, headers, body = await _read_request(reader)
            if method == "POST" and path.startswith("/api/login/"):
                code, payload = await handle_action(status, path, headers, body)
                ctype, out = "application/json", json.dumps(payload).encode()
            elif method == "POST" and (path.startswith("/api/games/") or path == "/api/refresh"):
                code, payload = await handle_games(status, path, headers, body)
                ctype, out = "application/json", json.dumps(payload).encode()
            elif method not in ("GET", "HEAD"):
                code, ctype, out = 405, "text/plain", b"read-only, except for logins and game picks"
            elif path == "/healthz":
                code, ctype, out = 200, "text/plain", b"ok"
            elif path == "/api/status":
                code, ctype, out = 200, "application/json", json.dumps(status.snapshot()).encode()
            elif path == "/":
                code, ctype, out = 200, "text/html; charset=utf-8", render_html(status.snapshot()).encode()
            elif path == "/api/games":
                code, ctype, out = 200, "application/json", json.dumps(status.games_payload()).encode()
            elif path == "/games":
                code, ctype, out = 200, "text/html; charset=utf-8", render_page("Pick games", GAMES_BODY, GAMES_JS).encode()
            elif path == "/inventory":
                code, ctype, out = 200, "text/html; charset=utf-8", render_page("Inventory", INVENTORY_BODY, INVENTORY_JS).encode()
            elif path == "/login":
                code, ctype, out = 200, "text/html; charset=utf-8", render_login(status.snapshot()).encode()
            else:
                code, ctype, out = 404, "text/plain", b"nothing here but tumbleweeds"
            writer.write(f"HTTP/1.1 {code} {REASONS.get(code, 'OK')}\r\nContent-Type: {ctype}\r\n"
                         f"Content-Length: {len(out)}\r\nCache-Control: no-store\r\n"
                         "Referrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\n"
                         "Connection: close\r\n\r\n".encode() + (b"" if method == "HEAD" else out))
            await writer.drain()
        except Exception as exc:  # pragma: no cover - broken clients
            log.debug("status request failed: %s", exc)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, host, port)
    log.info("Status page on http://%s:%d/ (log in at /login)", host, port)
    return server


def fmt_ends(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC")
