"""The farmer's web server: dashboard, game picks, alerts and logins, without spelunking
through container logs. No framework, no auth, no secrets shown.
Put it behind a reverse proxy with an access list if it's reachable from anywhere scary."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

from . import __version__
from .pages import (ALERTS_BODY, ALERTS_JS, DASHBOARD_JS, FREE_BODY, FREE_JS, GAMES_JS, HISTORY_BODY,
                    HISTORY_JS, INVENTORY_BODY, INVENTORY_JS, LIBRARY_BODY, MYGAMES_BODY, STEAM_BODY,
                    STEAM_JS, VPN_BODY, VPN_JS, icon, render_dashboard, render_page)
from .util import now
from .vpn import COMPOSE
from .webapi import CLIENT_ERRORS

log = logging.getLogger("dropsfarmer.status")


class Status:
    HISTORY = 500

    def __init__(self, store: Any = None) -> None:
        self.started = now()
        self.store = store                          # config.Store; None = claims aren't kept
        self.alerts: Any = None                     # alerts.Alerts
        self.free: Any = None                       # extras.FreeGames
        self.api: dict[tuple[str, str], Any] = {}   # (method, path) -> handler, from webapi.build_api
        self.platforms: dict[str, dict[str, Any]] = {}
        self.claims: list[dict[str, str]] = (store.load("history").get("claims") or []) if store else []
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

    def claimed(self, platform: str, drop: str, campaign: str, game: str, image: str = "") -> None:
        self.claims.insert(0, {"at": now().isoformat(timespec="seconds"), "platform": platform,
                               "drop": drop, "campaign": campaign, "game": game, "image": image})
        del self.claims[self.HISTORY:]
        if self.store:
            try:
                self.store.save("history", {"claims": self.claims})
            except OSError as exc:   # a full disk mustn't look like a failed claim
                log.warning("Couldn't save the claim history: %s", exc)

    def snapshot(self) -> dict[str, Any]:
        return {"version": __version__, "started": self.started.isoformat(timespec="seconds"),
                "platforms": self.platforms, "claims": self.claims[:50], "claim_count": len(self.claims)}

    def tracked(self) -> list[str]:
        """Names of all picked games, across platforms."""
        from .games import norm
        out: dict[str, str] = {}
        for platform in {p.get("platform") for p in self.platforms.values() if p.get("platform")}:
            picks = (self.games.get(platform) if self.games is not None else None) or self.config_games.get(platform) or {}
            for g in picks.get("priority") or []:
                out.setdefault(norm(g), g)
        for p in self.platforms.values():   # accounts with their own game list
            for g in p.get("games") or []:
                out.setdefault(norm(g), g)
        return list(out.values())

    def mark_skipped(self, campaign_id: str, on: bool) -> None:
        """Show a skip right away; the farmer's next refresh fills in the real order."""
        for p in self.platforms.values():
            for c in p.get("inventory") or []:
                if c["id"] == campaign_id:
                    c.update(skipped=on, rank=None, skip_reason="skipped by you" if on else "back in the queue")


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
                             "settings": {"mode": "all", "priority": [], "exclude": [], **self.config_games.get(platform, {}), **(saved or {})}}
        return out


LOGIN_JS = r"""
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

const split = v => v.split(',').map(s => s.trim()).filter(Boolean);
function manage(platform, name, games){
  const g = el('input', {type:'text', value: games.join(', '), placeholder:'Same as the Game Library'}), rm = el('button', {class:'sm ghost', text:'Remove account'});
  const save = el('button', {class:'sm', text:'Save games', onclick: async () => { const j = await post('/api/accounts/games', {platform, name, games: split(g.value)}); toast(j.ok, j.message); }});
  let armed = false;
  rm.onclick = async () => {
    if (!armed) { armed = true; rm.textContent = 'Really remove it and delete its login?'; setTimeout(() => { armed = false; rm.textContent = 'Remove account'; }, 5000); return; }
    rm.disabled = true; const j = await post('/api/accounts/remove', {platform, name}); toast(j.ok, j.message); rm.disabled = false; refresh(); };
  return el('div', {}, el('h3', {text:'Games for this account'}), el('label', {class:'f'}, 'Game names, separated by commas. Leave empty to use the Game Library.', g), el('div', {class:'acts'}, save, rm));
}
document.getElementById('addform').onsubmit = async ev => { ev.preventDefault(); const f = ev.target;
  const j = await post('/api/accounts/add', {platform: f.platform.value, name: f.nick.value, games: split(f.games.value)});
  show(document.getElementById('add-result'), j.ok, j.message); if (!j.ok) return;
  f.nick.value = ''; await refresh(); const c = cards[f.platform.value + ':' + j.name]; if (!c) return;
  c.classList.add('fresh'); c.scrollIntoView({behavior:'smooth', block:'center'}); toast(true, 'Added ' + j.name + '. Now log it in.'); };

const cards = {}, needed = {};
function card(key, p){
  const acct = p.account_name || 'default', title = p.platform === 'kick' ? 'Kick' : 'Twitch';
  const label = acct === 'default' ? title : title + ' · ' + acct;
  const sec = el('div', {class: 'in'}, el('p', {id: 'state-' + key, class: 'muted', text: 'Checking...'}));
  if (p.proxy) sec.append(el('p', {class:'muted', text: 'Routed through ' + p.proxy}));
  if (p.platform === 'twitch') {
    sec.append(el('details', {id: 'guide-' + key}, el('summary', {text: 'How to log in to Twitch'}),
      el('ol', {}, el('li', {}, 'Open ', el('a', {id: 'link-' + key, target: '_blank', rel: 'noopener', href: 'https://www.twitch.tv/activate', text: 'https://www.twitch.tv/activate'}), ' and log in to Twitch as this account. Any device works, your phone too.'),
        el('li', {}, 'Type this code there:', el('div', {class: 'code', id: 'ucode-' + key, hidden: ''}), el('div', {class: 'muted', id: 'nocode-' + key})),
        el('li', {html: 'Click <b>Activate</b>, and approve the login if Twitch asks.'}),
        el('li', {text: 'Come back here. Within a few seconds this card says "Logged in as ...".'})),
      el('p', {class: 'muted', text: 'A code lasts about 30 minutes. If it runs out, a new one appears here by itself.'})));
  } else {
    const a = el('a', {class: 'btn', style: 'cursor:grab', text: 'Send Kick login' + (acct === 'default' ? '' : ' (' + acct + ')')}); a.href = bookmarklet(acct);
    // Clicking it here does nothing useful: it has to be bookmarked, then clicked while on kick.com
    a.onclick = (ev) => { ev.preventDefault(); show(document.getElementById('kick-result-' + acct), false,
      "Don't click it here. Drag it onto your bookmarks bar (Firefox: Ctrl+Shift+B shows the bar, or right-click the button > Bookmark Link), then click the bookmark while you're on kick.com."); };
    const ta = el('textarea', {id: 'kick-token-' + acct, placeholder: 'Paste the session_token value here', 'aria-label': 'Kick session_token value', autocomplete: 'off', spellcheck: 'false'});
    const btn = el('button', {text: 'Save Kick login'}); btn.onclick = () => { const t = ta.value.trim(); if (t) sendKick(acct, t); };
    sec.append(el('p', {id: 'kick-result-' + acct, class: 'muted', role: 'status'}),
      el('details', {id: 'guide-' + key, 'data-kick': acct}, el('summary', {text: 'How to log in to Kick'}),
        el('p', {class: 'muted', text: 'Kick has no code login, so you copy one cookie from your browser. Do this on a computer.'}),
        el('ol', {}, el('li', {html: 'Open <a href="https://kick.com" target="_blank" rel="noopener">kick.com</a> and log in as this account.'}),
          el('li', {html: 'Stay on that tab and press <b>F12</b> (Mac: Cmd + Option + I). A panel opens.'}),
          el('li', {html: 'Find the cookies:<ul><li><b>Firefox:</b> <b>Storage</b> tab → <b>Cookies</b> → <b>https://kick.com</b></li><li><b>Chrome or Edge:</b> <b>Application</b> tab → <b>Cookies</b> → <b>https://kick.com</b></li></ul>Tab missing? Click the <b>»</b> at the end of the tab row.'}),
          el('li', {html: 'Find the row named <code>session_token</code>, double-click its <b>Value</b> and copy all of it (Ctrl + C).'}),
          el('li', {html: 'Paste it below and click <b>Save Kick login</b>. This card then says &quot;Logged in as ...&quot;.'})),
        ta, el('p', {}, btn),
        el('p', {class: 'muted', text: 'Treat that value like a password: paste it here and nowhere else. Logging out on kick.com can end this login too, so just close the tab when you\'re done.'}),
        el('details', {}, el('summary', {text: 'Shortcut: use a bookmark instead'}),
          el('ol', {}, el('li', {}, 'Drag this button onto your bookmarks bar (one time only): ', a),
            el('li', {text: 'On kick.com, logged in as this account, click the bookmark. A new tab opens here and logs the farmer in.'})),
          el('p', {class: 'muted', text: 'Some browsers hide the cookie from bookmarks. If so, this page tells you and you use the steps above.'}))));
  }
  const off = el('button', {class:'sm ghost', text:'Disconnect'}); let armed;
  off.onclick = async () => {
    if (!armed) { armed = setTimeout(() => { armed = 0; off.textContent = 'Disconnect'; }, 5000); off.textContent = 'Really disconnect it?'; return; }
    clearTimeout(armed); off.disabled = true; off.textContent = 'Disconnecting, up to 30 seconds...';
    const j = await post('/api/accounts/disconnect', {platform: p.platform, name: acct}); toast(j.ok, j.message);
    armed = 0; off.disabled = false; off.textContent = 'Disconnect'; refresh(); };
  sec.children[0].after(el('div', {id: 'off-' + key, hidden: ''}, off, el('span', {class:'muted', text:'  Stops farming and deletes the saved login here. You can then log in as someone else.'})));
  if (p.added) sec.append(manage(p.platform, acct, p.games || []));
  return el('section', {}, el('h2', {}, plat(p.platform), ' ' + label), sec);
}

async function refresh(){
  let s; try { s = await (await fetch('/api/status', {cache:'no-store'})).json(); } catch (e) { return; }
  const root = document.getElementById('accounts'), seen = {};
  for (const key of Object.keys(cards)) if (!s.platforms[key]) { cards[key].remove(); delete cards[key]; delete needed[key]; }
  for (const [key, p] of Object.entries(s.platforms)) {
    if (!p.platform) continue;
    if (!cards[key]) { cards[key] = card(key, p); root.append(cards[key]); }
    const st = document.getElementById('state-' + key);
    const who = p.platform + ':' + (p.account || '').toLowerCase(), twin = p.account && seen[who];
    if (p.account) seen[who] = seen[who] || p.account_name || 'default';
    if (twin) show(st, false, 'Logged in as ' + p.account + ', the same account as "' + twin + '". You were probably still logged in to that one in your browser. Disconnect it, log out of ' + (TITLES[p.platform]) + ' in the browser, and log in here again.');
    else if (p.account) show(st, true, 'Logged in as ' + p.account + ' (' + p.state + ')');
    else show(st, false, p.state + (p.error ? ': ' + p.error : ''));
    // Open the guide when a login is needed and fold it away once logged in, but only when that changes,
    // so it never fights someone who opened or closed it by hand.
    document.getElementById('off-' + key).hidden = !p.account;
    const need = !p.account && (!!p.login || /^needs login/.test(p.state || ''));
    const guide = document.getElementById('guide-' + key);
    if (need && !needed[key]) guide.open = true; else if (p.account && needed[key]) guide.open = false;
    if (need || p.account) needed[key] = need;
    if (p.platform === 'twitch') {
      const code = document.getElementById('ucode-' + key), none = document.getElementById('nocode-' + key);
      code.hidden = !p.login; none.hidden = !!p.login;
      if (p.login) { const l = document.getElementById('link-' + key); l.href = l.textContent = p.login.uri; code.textContent = p.login.code; }
      else none.textContent = p.account ? "No code right now, because you're already logged in. One appears here when Twitch wants a new login."
        : 'Waiting for a code from Twitch. It appears here by itself, and a failed try is repeated after 10 minutes.';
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
    const d = [...document.querySelectorAll('[data-kick]')].find(x => x.dataset.kick === acct); if (d) d.open = true;
    show(document.getElementById('kick-result-' + acct) || document.getElementById('global-result'), false,
      "Kick doesn't let bookmarks read its login cookie in this browser. Follow the steps below instead (takes a minute).");
  });
} else { refresh(); }
setInterval(refresh, 4000);
"""


LOGIN_BODY = f"""
<h1>{icon("user")} Accounts &amp; Login</h1>
<p class="sub">Which Twitch and Kick accounts the farmer uses. Logins are saved in the farmer's data volume and never leave this server. When one needs a new login, its steps open below by themselves. <a href="#add">Add another account</a></p>
<p id="global-result" class="muted" role="status"></p>
<div id="accounts"></div>
<section id="add"><h2>Add another account</h2><div class="in">
<p>Start here. Logging in on Twitch or linking your game account doesn't add anything to the farmer until you've done step 1.</p>
<h3>1. Add it to the farmer</h3>
<form id="addform" class="addacct"><label class="f">Site<select name="platform"><option value="twitch">Twitch</option><option value="kick">Kick</option></select></label>
<label class="f">Nickname (optional)<input type="text" name="nick" maxlength="32" placeholder="eve-2" autocomplete="off"></label>
<label class="f">Only farm these games (optional)<input type="text" name="games" placeholder="EVE Online, Rust" autocomplete="off"></label>
<button>Add account</button></form>
<p id="add-result" class="muted" role="status"></p>
<h3>2. Log it in</h3>
<p>A new card for this account opens on this page. Follow its steps in a <b>private browser window</b>, so you don't log in your first account again.</p>
<h3>3. Link the game account</h3>
<p>In that same private window, link <a href="https://twitch.facepunch.com/connect" target="_blank" rel="noopener">Rust on Twitch</a>, <a href="https://kick.facepunch.com/connect" target="_blank" rel="noopener">Rust on Kick</a>, or EVE with the Connect link on its campaign at <a href="https://www.twitch.tv/drops/campaigns" target="_blank" rel="noopener">twitch.tv/drops</a>. Check that the right Steam or EVE account is logged in before you confirm. EVE items arrive in that account's Redeeming section, Rust skins in that Steam inventory.</p>
<p class="muted">One Twitch or Kick login delivers to one game account per game. So one login can cover one EVE account <b>and</b> one Rust account, and each extra EVE or Rust account needs a login of its own.</p>
<p class="muted">Only add accounts that are yours. Automated watching probably breaks the Twitch and Kick rules, and every account you add can be banned for it.</p>
</div></section>
<p class="muted">Anyone who can open this page can log the farmer into a different account, so keep it LAN/VPN-only.</p>
"""

# path -> (title, body, script)
PAGES = {
    "/games": ("Game Library", LIBRARY_BODY, GAMES_JS),
    "/my-games": ("My Games", MYGAMES_BODY, GAMES_JS),
    "/inventory": ("Inventory", INVENTORY_BODY, INVENTORY_JS),
    "/history": ("Claim History", HISTORY_BODY, HISTORY_JS),
    "/free-games": ("Free Games", FREE_BODY, FREE_JS),
    "/steam": ("Steam", STEAM_BODY, STEAM_JS),
    "/alerts": ("Alerts", ALERTS_BODY, ALERTS_JS),
    "/login": ("Accounts & Login", LOGIN_BODY, LOGIN_JS),
    "/vpn": ("VPN", VPN_BODY, VPN_JS),
}


def render(status: Status, path: str) -> str:
    tracked = status.tracked()
    who = next((p["account"] for p in status.platforms.values() if p.get("account")), "")
    sub = f"{len(tracked)} game{'' if len(tracked) == 1 else 's'} picked"
    if path == "/":
        body = render_dashboard(status.snapshot(), tracked, status.alerts.public() if status.alerts else None,
                                status.free.public() if status.free else None)
        return render_page(path, "Dashboard", body, DASHBOARD_JS, who, sub)
    return render_page(path, *PAGES[path], who, sub)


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


REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
           500: "Internal Server Error"}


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


async def handle_api(status: Status, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict]:
    data: Any = {}
    if method == "POST":
        if headers.get("x-requested-with") != "dropsfarmer":
            return 403, {"ok": False, "message": "missing X-Requested-With header"}
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return 400, {"ok": False, "message": "expected a JSON object"}
    try:
        return 200, await status.api[method, path](data)
    except CLIENT_ERRORS as exc:
        return 400, {"ok": False, "message": str(exc)}
    except Exception:
        log.exception("%s %s failed", method, path)
        return 500, {"ok": False, "message": "That broke something. The farmer's log has the gory details."}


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
            elif ("GET" if method == "HEAD" else method, path) in status.api:
                code, payload = await handle_api(status, "GET" if method == "HEAD" else method, path, headers, body)
                ctype, out = "application/json", json.dumps(payload).encode()
            elif method not in ("GET", "HEAD"):
                code, ctype, out = 405, "text/plain", b"nothing to post here"
            elif path == "/healthz":
                code, ctype, out = 200, "text/plain", b"ok"
            elif path == "/vpn/compose.yml":
                code, ctype, out = 200, "text/plain; charset=utf-8", COMPOSE.encode()
            elif path == "/api/status":
                code, ctype, out = 200, "application/json", json.dumps(status.snapshot()).encode()
            elif path == "/" or path in PAGES:
                code, ctype, out = 200, "text/html; charset=utf-8", render(status, path).encode()
            elif path == "/api/games":
                code, ctype, out = 200, "application/json", json.dumps(status.games_payload()).encode()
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
