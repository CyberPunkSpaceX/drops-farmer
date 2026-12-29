"""The farmer's web pages: one dark, purple layout with a sidebar, and a page body per route.
Plain HTML + a sprinkle of JS, no build step and nothing loaded from a CDN except game art.
Names coming from Twitch, Kick, Steam or the free games feeds are inserted with textContent
(or html.escape on the server), never as HTML."""

from __future__ import annotations

import html
from datetime import timedelta
from typing import Any

from .util import parse_time

PAGE_CSS = """
:root{color-scheme:dark;--bg:#0f0f17;--side:#1b1b2f;--main:#1c1c2b;--card:#272736;--head:#322f47;--deep:#1a1a28;--fg:#e8e9ea;--muted:#a3a7bb;
--brand:#6d28d9;--brand2:#7c3aed;--accent:#a78bfa;--ok:#34d399;--okbtn:#198754;--warn:#fbbf24;--err:#f87171;--line:rgba(255,255,255,.1);--kick:#53fc18}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;display:flex;min-height:100vh}
a{color:var(--accent)} svg.i{width:1em;height:1em;vertical-align:-.13em;flex:none}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
aside{width:232px;flex:none;background:var(--side);border-right:1px solid var(--line);padding:20px 16px;position:sticky;top:0;height:100vh;overflow-y:auto}
.logo{display:flex;align-items:center;gap:8px;justify-content:center;text-decoration:none;color:#fff;font:italic 900 21px/.95 "Segoe UI",system-ui,sans-serif;letter-spacing:-.5px;text-transform:uppercase;margin-bottom:20px}
.logo b{display:block;color:#a855f7;font-weight:900} .logo svg{width:36px;height:36px;color:#fff}
.who{display:flex;gap:10px;align-items:center;margin-bottom:14px;font-size:13px} .who>div{min-width:0} .who b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ava{width:40px;height:40px;border-radius:50%;background:linear-gradient(135deg,#667eea,#764ba2);display:grid;place-items:center;font-weight:800;flex:none}
aside nav{display:flex;flex-direction:column;gap:4px} aside nav a{display:flex;align-items:center;gap:10px;padding:9px 14px;border-radius:8px;color:var(--fg);text-decoration:none;border:1px solid transparent}
aside nav a:hover{background:rgba(255,255,255,.05)} aside nav a.on{background:rgba(124,58,237,.2);border-color:rgba(124,58,237,.35);border-left:3px solid var(--brand2)} aside nav a.on svg{color:var(--accent)}
aside nav span{font-size:11px;font-weight:700;letter-spacing:.08em;color:var(--muted);padding:16px 14px 4px}
.shell{flex:1;min-width:0;padding:14px} main{background:var(--main);border:1px solid var(--line);border-radius:18px;padding:24px;min-height:calc(100vh - 28px)}
h1{font-size:25px;margin:0;line-height:1.25} h1 svg{margin-right:6px} .sub{color:var(--muted);margin:4px 0 20px;max-width:80ch}
h2{font-size:18px;margin:28px 0 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap} h2 small{font-size:13px;font-weight:400;color:var(--muted)} h2 .right{margin-left:auto;font-size:13px;font-weight:500}
h3{font-size:15px;margin:14px 0 6px} p{margin:8px 0}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;margin:0 0 18px;overflow:clip} section>h2{background:var(--head);margin:0;padding:12px 18px;font-size:16px;border-bottom:1px solid var(--line)} section>.in{padding:16px 18px}
.muted{color:var(--muted);font-size:13px} .ok{color:var(--ok)} .err{color:var(--err)} .warn{color:var(--warn)}
button,.btn{display:inline-flex;align-items:center;gap:6px;background:var(--brand);color:#fff;border:1px solid transparent;padding:8px 14px;border-radius:7px;font:600 14px/1.3 inherit;font-family:inherit;cursor:pointer;text-decoration:none}
button:hover,.btn:hover{background:var(--brand2)} button:disabled{opacity:.5;cursor:default}
.ghost{background:rgba(255,255,255,.04);color:var(--fg);border-color:rgba(255,255,255,.18)} .ghost:hover{background:rgba(255,255,255,.12)}
.green{background:var(--okbtn)} .green:hover{background:#157347} .sm{padding:4px 10px;font-size:13px}
input[type=search],input[type=text],input[type=password],input[type=number],textarea{width:100%;padding:10px 12px;border:1px solid rgba(255,255,255,.16);border-radius:7px;background:#20202f;color:var(--fg);font:14px/1.4 inherit;font-family:inherit}
select{width:100%;margin-top:5px;padding:10px 12px;border:1px solid rgba(255,255,255,.16);border-radius:7px;background:#20202f;color:var(--fg);font:14px/1.4 inherit;font-family:inherit}
.cmd{position:relative;margin:8px 0} .cmd pre{margin:0;padding:12px 90px 12px 14px;background:var(--deep);border:1px solid var(--line);border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.6 ui-monospace,monospace} .cmd button{position:absolute;right:8px;top:8px;background:var(--card)}
.fresh{border-color:var(--brand2);box-shadow:0 0 0 3px rgba(124,58,237,.3)}
.addacct{display:grid;grid-template-columns:130px 1fr 1fr auto;gap:0 14px;align-items:end} .addacct button{margin-bottom:12px} @media (max-width:860px){.addacct{grid-template-columns:1fr}}
textarea{min-height:70px;font-family:ui-monospace,monospace;font-size:13px} label.f{display:block;font-size:13px;margin:0 0 12px} label.f input{margin-top:5px} .two{display:grid;grid-template-columns:1fr 1fr;gap:0 16px}
.badge{display:inline-flex;align-items:center;gap:4px;font-size:11px;font-weight:700;padding:2px 8px;border-radius:5px;background:rgba(255,255,255,.08);white-space:nowrap}
.badge.live{background:rgba(16,185,129,.2);color:var(--ok)} .badge.warn{background:rgba(251,191,36,.14);color:var(--warn);border:1px solid rgba(251,191,36,.35)}
.badge.twitch{background:rgba(145,70,255,.18);color:#b794ff;border:1px solid rgba(145,70,255,.4)} .badge.kick{background:rgba(83,252,24,.1);color:var(--kick);border:1px solid rgba(83,252,24,.35)}
.pill{border-radius:99px;padding:4px 12px}
.art{width:52px;height:69px;border-radius:7px;object-fit:cover;background:linear-gradient(135deg,#4c3a86,#2b2b45);flex:none;display:grid;place-items:center;font-weight:800;color:#cfc4ff}
.item{display:flex;gap:14px;align-items:center;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:8px;flex-wrap:wrap} .item .mid{flex:1 1 240px;min-width:0;overflow-wrap:anywhere}
.item .name{display:flex;gap:6px;align-items:center;flex-wrap:wrap;font-weight:700} .item .when{text-align:right;font-weight:700;font-size:14px} .item .when .muted{font-weight:400;font-size:12px}
.acts{display:flex;gap:6px;flex-wrap:wrap} .item>details,.item>.wide{flex-basis:100%}
.loot{display:flex;gap:5px;margin-top:6px;flex-wrap:wrap} .loot img,.loot span{width:32px;height:32px;border-radius:5px;background:var(--deep);border:1px solid var(--line);object-fit:contain;display:grid;place-items:center;font-size:11px}
.bar{height:8px;background:rgba(255,255,255,.09);border-radius:99px;overflow:hidden;margin:6px 0 0} .bar i{display:block;height:100%;background:linear-gradient(90deg,var(--brand),#a855f7);border-radius:99px}
.drop{padding:8px 0;border-top:1px dashed var(--line)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(116px,1fr));gap:8px;background:rgba(0,0,0,.18);border:1px solid var(--line);border-radius:9px;padding:10px} .tile{background:var(--deep);border:1px solid var(--line);border-radius:8px;padding:8px;font-size:12px;text-align:center;min-width:0} .tile.got{border-color:rgba(16,185,129,.5)} .tile img,.tile .nopic{width:64px;height:64px;object-fit:contain;display:grid;place-items:center;margin:0 auto 6px;font-size:26px} .tile b{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere;line-height:1.3}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(270px,1fr))} .grid .item{margin:0;align-items:flex-start}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;text-decoration:none;color:inherit} .stat b{display:block;font-size:26px;line-height:1.2} .stats{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
.ico{width:42px;height:42px;border-radius:9px;display:grid;place-items:center;font-size:18px;flex:none;background:rgba(124,58,237,.25);color:var(--accent)} .ico.g{background:rgba(16,185,129,.2);color:var(--ok)} .ico.y{background:rgba(251,191,36,.18);color:var(--warn)} .ico.b{background:rgba(88,101,242,.28);color:#a5b0ff}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column} .card>img{width:100%;aspect-ratio:16/9;object-fit:cover;background:var(--deep)} .card .in{padding:14px;display:flex;flex-direction:column;gap:8px;flex:1} .card .in>:last-child{margin-top:auto;align-self:flex-start}
.tabs{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 16px} .tabs button{border-radius:99px;background:transparent;border-color:rgba(255,255,255,.16);color:var(--fg)} .tabs button:hover{background:rgba(255,255,255,.08)} .tabs button.on{background:rgba(124,58,237,.3);border-color:var(--brand2)}
.note{background:rgba(59,130,246,.12);border:1px solid rgba(59,130,246,.35);border-radius:8px;padding:11px 14px;margin:0 0 16px} .note.bad{background:rgba(248,113,113,.1);border-color:rgba(248,113,113,.4)} .note.todo{background:rgba(251,191,36,.1);border-color:rgba(251,191,36,.4)}
.code{font:700 26px/1.3 ui-monospace,monospace;letter-spacing:4px;margin:6px 0} code{background:var(--deep);padding:1px 6px;border-radius:4px}
.sw{position:relative;width:38px;height:21px;flex:none;appearance:none;background:rgba(255,255,255,.18);border-radius:99px;cursor:pointer;margin:0;transition:background .15s} .sw:before{content:"";position:absolute;left:3px;top:3px;width:15px;height:15px;border-radius:50%;background:#fff;transition:left .15s} .sw:checked{background:var(--brand2)} .sw:checked:before{left:20px}
.line{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line)} .line:first-child{border:0} .line>div:not([class]){flex:1;min-width:0;overflow-wrap:anywhere} .line time{flex:none;max-width:40%;text-align:right} .in>:first-child{margin-top:0} .in>:last-child{margin-bottom:0}
.modes label{display:block;margin:4px 0;cursor:pointer} .empty{text-align:center;color:var(--muted);padding:32px 16px;border:1px dashed var(--line);border-radius:12px}
details summary{cursor:pointer;color:var(--accent);font-size:13px} ol,ul{padding-left:22px} li{margin:5px 0}
#toast{position:fixed;right:22px;bottom:22px;background:var(--head);border:1px solid var(--brand2);border-radius:9px;padding:11px 16px;max-width:360px;box-shadow:0 8px 30px rgba(0,0,0,.5)} #toast.err{border-color:var(--err)}
#menu,.burger{display:none}
@media (max-width:860px){body{display:block} aside{width:auto;height:auto;position:static;padding:12px 16px;border:0} .logo{justify-content:flex-start;margin:0} .burger{display:block;position:absolute;right:16px;top:20px;font-size:24px;cursor:pointer}
#menu{display:block;position:absolute;right:16px;top:20px;width:28px;height:28px;opacity:0;margin:0} #menu:focus-visible+.burger{outline:2px solid var(--accent)} .drawer{display:none;margin-top:16px} #menu:checked~.drawer{display:block} .shell{padding:8px} main{padding:16px;border-radius:14px} .item .when{text-align:left} .two{grid-template-columns:1fr}}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""

# Small stroke icons, drawn on a 24x24 grid.
_ICONS = {
    "home": '<path d="M3 11l9-8 9 8v9a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>',
    "library": '<circle cx="12" cy="12" r="9"/><path d="M15.5 8.5l-2 5-5 2 2-5z"/>',
    "pad": '<rect x="2" y="7" width="20" height="11" rx="5.5"/><path d="M8 10.5v4M6 12.5h4M15 11.5h.01M18 13.5h.01"/>',
    "bag": '<path d="M5 8h14l1 13H4zM9 8V6a3 3 0 0 1 6 0v2"/>',
    "gift": '<path d="M3 8h18v4H3zM5 12v9h14v-9M12 8v13M12 8c-6 0-5-6-2-5 1.5.5 2 3 2 5 0-2 .5-4.5 2-5 3-1 4 5-2 5z"/>',
    "steam": '<circle cx="12" cy="12" r="9.5"/><circle cx="15.5" cy="9.5" r="3"/><circle cx="8.5" cy="15.5" r="2"/><path d="M10.3 14.5l3-2.8M2.8 13l4 1.8"/>',
    "chat": '<path d="M4 4h16v12H9l-5 4zM9 10h.01M15 10h.01"/>',
    "bell": '<path d="M6 17V10a6 6 0 0 1 12 0v7l2 1H4zM10 21h4"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 7 9-7"/>',
    "shield": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-9 16-9 16 0"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "play": '<path d="M7 4l13 8-13 8z" fill="currentColor"/>',
    "skip": '<path d="M4 5l8 7-8 7zM13 5l8 7-8 7z" fill="currentColor"/>',
    "check": '<path d="M4 12.5l5 5L20 6.5"/>',
    "target": '<circle cx="12" cy="12" r="8"/><path d="M12 1v6M12 17v6M1 12h6M17 12h6"/>',
    "sprout": '<path d="M12 21V11M12 13C4 13 3 8 3 5c6 0 9 3 9 8zM12 11c0-5 3-8 9-8 0 5-2 8-9 8zM6 21h12"/>',
    "menu": '<path d="M3 6h18M3 12h18M3 18h18"/>',
}


def icon(name: str) -> str:
    return (f'<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_ICONS[name]}</svg>')


NAV = [("/", "home", "Dashboard"), ("/games", "library", "Game Library"), ("/my-games", "pad", "My Games"),
       ("/inventory", "bag", "Inventory"), ("/history", "clock", "Claim History"),
       ("/free-games", "gift", "Free Games"), ("/steam", "steam", "Steam"),
       ("", "", "NOTIFICATIONS"), ("/alerts", "bell", "Alerts"),
       ("", "", "ACCOUNTS"), ("/login", "user", "Accounts & Login"), ("/vpn", "shield", "VPN")]


def esc(v: Any) -> str:
    return html.escape(str(v if v is not None else ""))


def render_page(path: str, title: str, body: str, js: str = "", who: str = "", sub: str = "") -> str:
    """The whole page. `who`/`sub` are the sidebar's name and its line of small print."""
    links = "".join(
        f'<a href="{href}"{" class=on aria-current=page" if href == path else ""}>{icon(ic)} {label}</a>' if href
        else f"<span>{label}</span>" for href, ic, label in NAV)
    who = who or "Not logged in"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)} - Drops Farmer</title><style>{PAGE_CSS}</style></head><body>'
            f'<aside><a class="logo" href="/">{icon("sprout")}<span><b>Drops</b>Farmer</span></a>'
            f'<input type="checkbox" id="menu" aria-label="Show menu"><span class="burger">{icon("menu")}</span>'
            f'<div class="drawer"><div class="who"><div class="ava">{esc(who[:1].upper())}</div>'
            f'<div><b>{esc(who)}</b><span class="muted">{esc(sub)}</span></div></div><nav>{links}</nav></div></aside>'
            f'<div class="shell"><main>{body}</main></div><div id="toast" role="status" hidden></div>'
            f'<script>{COMMON_JS}{js}</script></body></html>')


COMMON_JS = r"""
function el(tag, attrs, ...kids){ const e=document.createElement(tag);
  for (const [k,v] of Object.entries(attrs||{})) { if (k==='text') e.textContent=v; else if (k==='html') e.innerHTML=v; else if (k.startsWith('on')) e[k]=v; else e.setAttribute(k,v); }
  for (const k of kids) if (k!==null && k!==undefined && k!==false) e.append(k); return e; }
function show(e, ok, text){ e.className = ok ? 'ok' : 'err'; e.textContent = text; }
let toastTimer;
function toast(ok, text){ const t = document.getElementById('toast'); t.className = ok ? '' : 'err'; t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, ok ? 3500 : 8000); }
async function post(url, data, keepalive){
  try { const r = await fetch(url, {method:'POST', keepalive: !!keepalive, headers:{'Content-Type':'application/json','X-Requested-With':'dropsfarmer'},
                              body: JSON.stringify(data||{})});
    return await r.json(); } catch (e) { return {ok:false, message:"Couldn't reach the farmer. Is it still alive?"}; }
}
async function get(url){ return (await fetch(url, {cache:'no-store'})).json(); }
const https = u => typeof u === 'string' && u.startsWith('https://') ? u : '';
function ext(cls, url, text){ return https(url) ? el('a', {class: cls, href: url, target:'_blank', rel:'noopener noreferrer', text}) : null; }
function letters(name){ return el('div', {class:'art', text: (name||'?').trim().slice(0,1).toUpperCase()}); }
function art(src, name){ if (!https(src)) return letters(name);
  const i = el('img', {class:'art', alt:'', loading:'lazy', referrerpolicy:'no-referrer'});
  i.src = src.replace('{width}', '144').replace('{height}', '192'); i.onerror = () => i.replaceWith(letters(name)); return i; }
const norm = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '');
const TITLES = {twitch:'Twitch', kick:'Kick'};
const plat = p => el('span', {class:'badge ' + p, text: TITLES[p] || p});
function mins(m){ m = Math.round(m); return m >= 60 ? Math.floor(m/60) + 'h' + (m%60 ? ' ' + (m%60) + 'm' : '') : m + 'm'; }
function span(ms){ const m = Math.max(0, Math.floor(ms/60000)), d = Math.floor(m/1440), h = Math.floor(m%1440/60);
  return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + (m%60) + 'm' : m + 'm'; }
function when(iso){ if (!iso) return ''; const d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString([], {dateStyle:'medium', timeStyle:'short'}); }
// <time data-t="iso"> -> your own time zone; data-left -> "3d 4h"
function times(root){ for (const t of (root||document).querySelectorAll('[data-t]')) { t.title = t.dataset.t; t.textContent = when(t.dataset.t); }
  for (const t of (root||document).querySelectorAll('[data-left]')) { t.title = when(t.dataset.left); t.textContent = span(new Date(t.dataset.left) - Date.now()); } }
document.addEventListener('error', e => { if (e.target.matches && e.target.matches('img[data-letter]')) e.target.replaceWith(letters(e.target.dataset.letter));
  else if (e.target.matches && e.target.matches('.loot img')) e.target.remove(); }, true);
document.addEventListener('click', async e => { const b = e.target.closest && e.target.closest('[data-skip]'); if (!b) return;
  b.disabled = true; const j = await post('/api/skip', {id: b.dataset.skip, name: b.dataset.name, on: b.dataset.on !== '0'});
  toast(j.ok, j.message); b.disabled = false; if (j.ok && window.reload) window.reload(); });
times();
"""


# --------------------------------------------------------------------------- dashboard

def _art(src: str, name: str) -> str:
    if not str(src).startswith("https://"):
        return f'<div class="art">{esc(name[:1].upper())}</div>'
    src = src.replace("{width}", "144").replace("{height}", "192")
    return f'<img class="art" alt="" referrerpolicy="no-referrer" data-letter="{esc(name)}" src="{esc(src)}">'


def _link(cls: str, url: str, text: str) -> str:
    """`text` is trusted markup. Only https links from the platforms make it onto the page."""
    if not str(url).startswith("https://"):
        return ""
    return f'<a class="btn sm {cls}" href="{esc(url)}" target="_blank" rel="noopener noreferrer">{text}</a>'


def _badge(p: dict[str, Any], key: str) -> str:
    platform = p.get("platform") or key.split(":")[0]
    acct = p.get("account_name") or "default"
    label = platform.title() + ("" if acct == "default" else f" · {acct}")
    return f'<span class="badge {esc(platform)}">{esc(label)}</span>'


def mins(m: float) -> str:
    h, m = divmod(max(0, round(m)), 60)
    return f"{h}h {m}m" if h and m else f"{h}h" if h else f"{m}m"


def _farming(key: str, p: dict[str, Any]) -> str:
    rows, w, login = [], p.get("watching"), p.get("login")
    if login:
        rows.append(f'<div class="note todo wide">Log in: open <a href="{esc(login["uri"])}" target="_blank" rel="noopener">'
                    f'{esc(login["uri"])}</a> and enter<div class="code">{esc(login["code"])}</div></div>')
    elif p.get("state") == "needs login":
        rows.append('<div class="note todo wide">This account is logged out. <a href="/login">Log in again</a> to keep farming.</div>')
    if p.get("error"):
        rows.append(f'<div class="err muted wide">{esc(p["error"])}</div>')
    if not w:
        return (f'<div class="item"><div class="ico">{icon("clock")}</div><div class="mid"><div class="name">'
                f'{esc(p.get("account") or "No account")} {_badge(p, key)}</div><div class="muted">{esc(p.get("state"))}</div></div>{"".join(rows)}</div>')
    pct = min(100.0, 100 * w.get("minutes", 0) / w["required"]) if w.get("required") else 0
    return (f'<div class="item">{_art(w.get("image", ""), w["game"])}<div class="mid"><div class="name">{esc(w["game"])} {_badge(p, key)}'
            f'<span class="badge live">● Farming</span></div><div class="muted">{esc(w["campaign"])}, as {esc(p.get("account") or "-")}</div>'
            f'<div>{esc(w["drop"])} <span class="muted">{esc(w["progress"])}</span></div>'
            f'<div class="bar" role="progressbar" aria-valuenow="{pct:.0f}" aria-valuemin="0" aria-valuemax="100" aria-label="{esc(w["drop"])}"><i style="width:{pct:.1f}%"></i></div></div>'
            f'<div class="acts">{_link("", w.get("url", ""), icon("play") + " " + esc(w["channel"]))}</div>{"".join(rows)}</div>')


def _drop_row(key: str, p: dict[str, Any], c: dict[str, Any]) -> str:
    left = [d["required"] - d["minutes"] for d in c["drops"] if not d["claimed"]]
    needs = f"needs {mins(max(left))}" if left and max(left) > 0 else "ready to claim" if left else "all claimed"
    thumbs = [d for d in c["drops"] if str(d.get("image", "")).startswith("https://")]
    loot = "".join(f'<img src="{esc(d["image"])}" alt="{esc(d["name"])}" title="{esc(d["name"])}" referrerpolicy="no-referrer">' for d in thumbs[:5])
    more = f"<span>+{len(thumbs) - 5}</span>" if len(thumbs) > 5 else ""
    status = (f'<span class="badge live">#{c["rank"] + 1} in line</span>' if c["rank"] is not None
              else f'<span class="badge warn">{esc(c["skip_reason"])}</span>')
    ends = (f'Ends in <span data-left="{esc(c["ends"])}">{esc(c["ends"])}</span>' if c["ends"] else "No end date")
    if left and max(left) > 0 and c["ends"]:   # the latest moment watching can begin and still finish
        start = (parse_time(c["ends"]) - timedelta(minutes=max(left))).isoformat(timespec="minutes")
        headline = f'Start within <span data-left="{esc(start)}">{esc(start)}</span>'
        needs = f"{ends} · {needs}"
    else:
        headline = ends
    details = "".join(f'<div class="drop">{esc(d["name"])} <span class="{"ok" if d["claimed"] else "muted"}">'
                      f'{"claimed" if d["claimed"] else mins(d["minutes"]) + " / " + mins(d["required"])}</span></div>' for d in c["drops"])
    return (f'<div class="item">{_art(c["image"], c["game"])}<div class="mid"><div class="name">{esc(c["game"])} {_badge(p, key)} {status}</div>'
            f'<div class="muted">{esc(c["name"])}</div><div class="loot">{loot}{more}</div></div>'
            f'<div class="when">{headline}<div class="muted">{needs}</div></div><div class="acts">'
            f'{_link("", c.get("watch_url", ""), icon("play") + " Watch")}{"" if c["linked"] else _link("ghost", c["link_url"], "Link account")}'
            f'{_link("ghost", c.get("claim_url", ""), "Claims")}'
            f'<button class="sm ghost" data-skip="{esc(c["id"])}" data-name="{esc(c["name"])}">{icon("skip")} Skip</button></div>'
            f'<details id="d-{esc(key)}-{esc(c["id"])}"><summary>{len(c["drops"])} reward{"" if len(c["drops"]) == 1 else "s"}</summary>{details}</details></div>')


def render_dashboard(s: dict[str, Any], tracked: list[str], alerts: dict[str, Any] | None,
                     free: dict[str, Any] | None) -> str:
    platforms = s["platforms"]
    name = next((p["account"] for p in platforms.values() if p.get("account")), "")
    drops = [(k, p, c) for k, p in platforms.items() for c in p.get("inventory") or []
             if c["state"] == "active" and c.get("picked") and not c.get("skipped") and not all(d["claimed"] for d in c["drops"])]
    drops.sort(key=lambda t: t[2]["ends"] or "~")
    rows = [_drop_row(*d) for d in drops]
    more = (f'<details id="more-drops"><summary>Show {len(rows) - 6} more</summary><p></p>{"".join(rows[6:])}</details>' if len(rows) > 6 else "")
    nothing = ("Pick some games and their drops show up here. <a href='/games'>Open the Game Library</a>" if not tracked
               else "No live drops for your games right now. The farmer is staring at the wall, waiting.")
    now_games = [g for g in (free or {}).get("items", []) if g["kind"] == "game" and not g["upcoming"]]
    cards = ""
    if alerts is not None:
        for ch, ic, tint, label in (("discord", "chat", "b", "Discord Alerts"), ("push", "bell", "y", "Push Notifications"), ("email", "mail", "g", "Email Alerts")):
            a = alerts[ch]
            state = ('<span class="err">Last one failed</span>' if a["enabled"] and a["error"] else '<span class="ok">Enabled</span>' if a["enabled"] and a["ready"]
                     else '<span class="muted">Off</span>' if a["ready"] else '<span class="warn">Not set up</span>')
            cards += (f'<div class="item"><div class="ico {tint}">{icon(ic)}</div><div class="mid" style="flex-basis:100px"><b>{label}</b><div>{state}</div></div>'
                      f'<a class="btn sm ghost" href="/alerts#{ch}">{"Manage" if a["ready"] else "Setup"}</a></div>')
    claims = "".join(
        f'<div class="line"><div class="ico g">{icon("check")}</div><div><b>{esc(c["drop"])}</b><br><span class="muted">{esc(c["game"])} · {esc(c["platform"])}</span></div>'
        f'<time class="muted" data-t="{esc(c["at"])}">{esc(c["at"])}</time></div>' for c in s["claims"][:8]) or '<p class="muted">None yet. Patience, grasshopper.</p>'
    farming = "".join(_farming(k, p) for k, p in platforms.items()) or '<div class="empty">Warming up...</div>'
    return f"""<div id="dash"><h1>{icon("home")} Welcome{", " + esc(name) if name else ""}!</h1>
<p class="sub">v{esc(s["version"])}, watching streams since <time data-t="{esc(s["started"])}">{esc(s["started"])}</time> so you don't have to.</p>
<div class="grid stats"><a class="stat" href="/my-games"><b>{len(tracked)}</b><span class="muted">games picked</span></a>
<a class="stat" href="/inventory"><b>{len(drops)}</b><span class="muted">live campaigns for them</span></a>
<a class="stat" href="/history"><b>{s.get("claim_count", len(s["claims"]))}</b><span class="muted">drops claimed</span></a>
<a class="stat" href="/free-games"><b>{len(now_games) if free is not None else "-"}</b><span class="muted">free games to grab</span></a></div>
<h2>{icon("sprout")} Farming now</h2>{farming}
<h2>{icon("target")} Your drops <small>{len(drops)} live for your games</small><a class="right" href="/inventory">See everything</a></h2>
{"".join(rows[:6]) or f'<div class="empty">{nothing}</div>'}{more}
{f'<h2>{icon("bell")} Alerts</h2><div class="grid">{cards}</div>' if cards else ""}
<h2>{icon("gift")} Recent loot<a class="right" href="/history">All claims</a></h2><section><div class="in">{claims}</div></section></div>"""


DASHBOARD_JS = r"""
window.reload = async () => { let t; try { t = await (await fetch('/', {cache:'no-store'})).text(); } catch (e) { return; }
  const fresh = new DOMParser().parseFromString(t, 'text/html').getElementById('dash'), old = document.getElementById('dash');
  if (!fresh) return;
  for (const d of old.querySelectorAll('details[open][id]')) { const n = [...fresh.querySelectorAll('details')].find(x => x.id === d.id); if (n) n.open = true; }
  old.replaceWith(document.adoptNode(fresh)); times(); };
// Don't yank the page out from under someone tabbing through it
setInterval(() => { if (!document.hidden && !document.querySelector('#dash :focus-visible')) window.reload(); }, 15000);
"""


# --------------------------------------------------------------------------- games

LIBRARY_BODY = f"""
<h1>{icon("library")} Game Library</h1>
<p class="sub">Games with drops running right now come first, then games that have run drops before. <b>Farm it</b> adds a game to
<a href="/my-games">My Games</a>, <b>Never</b> blocks it. Changes save by themselves.</p>
<div class="tabs" id="tabs"></div><div class="tabs" id="show"></div><input type="search" id="q" aria-label="Search games" placeholder="Search games, or type one that isn't listed and press Enter">
<p class="muted" id="msg" role="status"></p><div class="grid" id="list">Loading...</div>
"""

MYGAMES_BODY = f"""
<h1>{icon("pad")} My Games</h1>
<p class="sub">What the farmer works on, top to bottom. Add more in the <a href="/games">Game Library</a> or match them from <a href="/steam">Steam</a>. Changes save by themselves.</p>
<p class="muted" id="msg" role="status"></p><div id="list">Loading...</div>
"""

GAMES_JS = r"""
const state = {}, LIB = location.pathname === '/games', timers = {}; let data = {}, tab = null, only = 'all';
const SHOW = {all:['All games', () => true], mine:['My games', (g, s) => has(s.priority, g.name)], live:['Live now', g => g.active > 0], blocked:['Blocked', (g, s) => has(s.exclude, g.name)]};
const root = document.getElementById('list'), msg = document.getElementById('msg');
const has = (arr, name) => arr.some(g => norm(g) === norm(name));
function drop(arr, name){ const i = arr.findIndex(g => norm(g) === norm(name)); if (i >= 0) arr.splice(i, 1); }
async function save(p, leaving){ clearTimeout(timers[p]); delete timers[p]; const s = state[p];
  const j = await post('/api/games/' + p, {mode: s.mode, priority: s.priority, exclude: s.exclude, order: s.order, take_turns: s.take_turns}, leaving); show(msg, j.ok, j.message); }
// Wait for the clicking to stop: every save makes the farmer re-choose its campaign
function dirty(p){ msg.className = 'warn'; msg.textContent = 'Saving...'; clearTimeout(timers[p]); timers[p] = setTimeout(() => save(p), 1200); draw(); }
window.addEventListener('pagehide', () => { for (const p of Object.keys(timers)) save(p, true); });
function pick(p, name){ const s = state[p]; if (has(s.priority, name)) drop(s.priority, name); else { drop(s.exclude, name); s.priority.push(name); } dirty(p); }
function never(p, name){ const s = state[p]; if (has(s.exclude, name)) drop(s.exclude, name); else { drop(s.priority, name); s.exclude.push(name); } dirty(p); }
function badges(g){ return el('div', {class:'acts', style:'margin:4px 0 8px'},
  g.active ? el('span', {class:'badge live', text: '● ' + g.active + ' live'}) : null, g.upcoming ? el('span', {class:'badge', text: g.upcoming + ' upcoming'}) : null,
  !g.live ? el('span', {class:'badge', text:'no drops right now'}) : null,
  g.unlinked ? ext('badge warn', g.link_url, 'link your account') || el('span', {class:'badge warn', text:'account not linked'}) : null); }
function library(){
  const tabs = document.getElementById('tabs'), q = document.getElementById('q'), s = state[tab], find = norm(q.value), cards = [];
  tabs.replaceChildren(...Object.keys(data).map(p => el('button', {class: p === tab ? 'on' : '', 'aria-pressed': String(p === tab), onclick: () => { tab = p; draw(); }}, (TITLES[p]||p) + ' ', el('span', {class:'muted', text: data[p].games.filter(g => g.active).length + ' live'}))));
  document.getElementById('show').replaceChildren(...Object.entries(SHOW).map(([k, [label]]) => el('button', {class:'sm ' + (k === only ? 'on' : ''), 'aria-pressed': String(k === only), onclick: () => { only = k; draw(); }}, label)));
  // picks that aren't in the catalogue (typed by hand) still deserve a card
  const all = [...data[tab].games, ...[...s.priority, ...s.exclude].filter(n => !data[tab].games.some(g => norm(g.name) === norm(n))).map(name => ({name, live:false, active:0}))];
  for (const g of all) { if (!SHOW[only][1](g, s) || find && !norm(g.name).includes(find)) continue;
    const on = has(s.priority, g.name), no = has(s.exclude, g.name);
    cards.push(el('div', {class:'item'}, art(g.image, g.name), el('div', {class:'mid', style:'flex-basis:150px'}, el('b', {text: g.name}), badges(g), el('div', {class:'acts'},
      el('button', {class:'sm ' + (on ? 'green' : ''), 'aria-pressed': String(on), 'aria-label': 'Farm ' + g.name, onclick: () => pick(tab, g.name)}, on ? '✓ Picked' : '+ Farm it'),
      el('button', {class:'sm ghost', 'aria-pressed': String(no), 'aria-label': 'Never farm ' + g.name, onclick: () => never(tab, g.name)}, no ? '🚫 Blocked' : 'Never')))));
  }
  const typed = q.value.trim();
  if (typed && !all.some(g => norm(g.name) === norm(typed))) cards.push(el('div', {class:'item muted', text: 'Not listed. Press Enter to farm "' + typed + '" anyway (spell it like the platform does).'}));
  if (!cards.length) cards.push(el('div', {class:'empty', text:'No games here.'}));
  root.replaceChildren(...cards);
}
function mine(){
  root.replaceChildren(...Object.keys(data).map(p => { const s = state[p], body = el('div', {class:'in'}), modes = el('div', {class:'modes'});
    for (const [val, text] of [['only', 'Only farm my games'], ['all', 'Farm every game with drops, mine first']]) {
      const r = el('input', {type:'radio', name:'mode-' + p}); r.checked = s.mode === val; r.onchange = () => { s.mode = val; dirty(p); }; modes.append(el('label', {}, r, ' ' + text)); }
    body.append(modes);
    const order = el('div', {class:'modes'});
    for (const [val, text] of [['priority', 'Work down my list, top to bottom'], ['soonest', 'Expiring soonest first, if there is enough time left to finish it']]) {
      const r = el('input', {type:'radio', name:'order-' + p}); r.checked = s.order === val; r.onchange = () => { s.order = val; dirty(p); }; order.append(el('label', {}, r, ' ' + text)); }
    const t = el('input', {type:'checkbox'}); t.checked = s.take_turns; t.onchange = () => { s.take_turns = t.checked; dirty(p); };
    body.append(el('h3', {text:'What comes first'}), order, el('h3', {text:'Several accounts'}), el('div', {class:'modes'}, el('label', {}, t, ' Take turns: one account finishes a game before the next one starts it')),
      el('p', {class:'muted', text:'Taking turns is slower. Leave it off to farm on every account at once, so a later account does not run out of time.'}), el('h3', {text:'My games'}));
    const swap = (i, j) => { [s.priority[i], s.priority[j]] = [s.priority[j], s.priority[i]]; dirty(p); };
    s.priority.forEach((name, i) => { const g = data[p].games.find(x => norm(x.name) === norm(name)) || {name, live:false};
      const up = el('button', {class:'sm ghost', 'aria-label':'Move ' + name + ' up', onclick: () => swap(i, i-1)}, '↑'), down = el('button', {class:'sm ghost', 'aria-label':'Move ' + name + ' down', onclick: () => swap(i, i+1)}, '↓');
      up.disabled = !i; down.disabled = i === s.priority.length - 1;
      body.append(el('div', {class:'line'}, el('b', {class:'muted', text:'#' + (i+1)}), art(g.image, name), el('div', {}, el('b', {text: name}), badges(g)), el('span', {class:'acts'}, up, down, el('button', {class:'sm ghost', 'aria-label':'Remove ' + name, onclick: () => pick(p, name)}, '✕')))); });
    if (!s.priority.length) body.append(el('div', {class:'empty', text: s.mode === 'only' ? 'No games picked, so the farmer is resting. In peace, for now.' : 'No favourites: every game with drops is fair game, soonest-ending first.'}));
    if (s.exclude.length) { body.append(el('h3', {text:'Never farm'}));
      body.append(el('div', {class:'acts'}, ...s.exclude.map(name => el('button', {class:'sm ghost', title:'Allow again', onclick: () => never(p, name)}, name + ' ✕')))); }
    if (data[p].saved) body.append(el('p', {}, el('button', {class:'sm ghost', onclick: async () => { if (timers[p]) { clearTimeout(timers[p]); delete timers[p]; } const j = await post('/api/games/' + p, {reset:true}); await load(); show(msg, j.ok, j.message); }}, 'Forget these and use config.toml instead')));
    return el('section', {}, el('h2', {}, plat(p), ' ' + s.priority.length + ' game' + (s.priority.length === 1 ? '' : 's')), body); }));
}
function draw(){ if (!tab) { root.textContent = 'No platforms are running yet. Give it a few seconds, then reload.'; return; } LIB ? library() : mine(); }
async function load(){
  data = await get('/api/games');
  for (const [p, d] of Object.entries(data)) state[p] = {mode: d.settings.mode || 'all', priority: [...(d.settings.priority||[])], exclude: [...(d.settings.exclude||[])], order: d.settings.order || 'priority', take_turns: !!d.settings.take_turns};
  tab = tab || Object.keys(data)[0]; draw();
}
if (LIB) { const q = document.getElementById('q'); q.oninput = () => { if (tab) draw(); };
  q.onkeydown = e => { const t = q.value.trim(); if (e.key !== 'Enter' || !t || !tab) return; const s = state[tab]; q.value = ''; if (!has(s.priority, t)) pick(tab, t); else draw(); }; }
load();
"""


# --------------------------------------------------------------------------- inventory + history

INVENTORY_BODY = f"""
<h1>{icon("bag")} Inventory</h1>
<p class="sub">Every current and upcoming campaign per account. <b>#1</b> is what the farmer works on first. Finished drops are claimed for you;
<b>Skip</b> makes the farmer leave a campaign alone.</p>
<div class="tabs" id="tabs"></div><p><button class="sm ghost" id="refresh">Refresh campaigns now</button></p>
<div id="accounts">Loading...</div>
"""

INVENTORY_JS = r"""
const F = {mine:['My games', c => c.picked && !c.skipped], all:['Everything', () => true], upcoming:['Upcoming', c => c.state === 'upcoming'], skipped:['Skipped', c => c.skipped]};
let filter = 'mine', last = null;
function campaign(key, p, c){
  const tiles = el('div', {class:'tiles wide'});
  for (const d of c.drops) { const pct = d.claimed ? 100 : d.required ? Math.min(100, 100 * d.minutes / d.required) : 0;
    const pic = https(d.image) ? el('img', {src: d.image, alt:'', referrerpolicy:'no-referrer', loading:'lazy'}) : el('div', {class:'nopic', text:'🎁'}); pic.onerror = () => pic.replaceWith(el('div', {class:'nopic', text:'🎁'}));
    tiles.append(el('div', {class:'tile' + (d.claimed ? ' got' : '')}, pic, el('b', {text: d.name, title: d.name}), el('span', {class: d.claimed ? 'ok' : 'muted', text: d.claimed ? '✓ claimed' : d.claimable ? 'claiming...' : d.minutes ? mins(d.minutes) + ' / ' + mins(d.required) : mins(d.required)}),
      el('div', {class:'bar'}, el('i', {style:'width:' + pct.toFixed(1) + '%'})))); }
  const soon = c.state === 'upcoming', skip = el('button', {class:'sm ghost', 'data-skip': c.id, 'data-name': c.name, 'data-on': c.skipped ? '0' : '1'}, c.skipped ? 'Un-skip' : 'Skip');
  return el('div', {class:'item'}, art(c.image, c.game), el('div', {class:'mid'}, el('div', {class:'name'}, c.game, plat(p.platform || key),
      c.rank !== null ? el('span', {class:'badge live', text:'#' + (c.rank + 1)}) : el('span', {class:'badge' + (c.linked ? '' : ' warn'), text: c.skip_reason || c.state})), el('div', {class:'muted', text: c.name})),
    el('div', {class:'when'}, soon ? 'Starts ' + when(c.starts) : c.ends ? 'Ends in ' + span(new Date(c.ends) - Date.now()) : 'No end date', el('div', {class:'muted', text: c.ends ? 'Ends ' + when(c.ends) : ''})),
    el('div', {class:'acts'}, soon ? null : ext('btn sm', c.watch_url, 'Watch'), c.linked ? null : ext('btn sm ghost', c.link_url, 'Link account'), skip), c.drops.length ? tiles : null);
}
function draw(){
  document.getElementById('tabs').replaceChildren(...Object.entries(F).map(([k, [label, f]]) => { const n = Object.values(last.platforms).reduce((a, p) => a + (p.inventory||[]).filter(f).length, 0);
    return el('button', {class: k === filter ? 'on' : '', 'aria-pressed': String(k === filter), onclick: () => { filter = k; draw(); }}, label + ' ', el('span', {class:'muted', text: n})); }));
  const root = document.getElementById('accounts'); root.replaceChildren();
  for (const [key, p] of Object.entries(last.platforms)) {
    root.append(el('h2', {}, (TITLES[p.platform] || key) + (p.account_name && p.account_name !== 'default' ? ' · ' + p.account_name : ''), el('small', {text: (p.account ? p.account + ' · ' : '') + (p.state || '')})));
    const rows = (p.inventory || []).filter(F[filter][1]);
    if (rows.length) root.append(...rows.map(c => campaign(key, p, c)));
    else root.append(el('div', {class:'empty', text: p.account ? 'Nothing here. Tumbleweeds, but fewer.' : 'Log in first to see campaigns.'}));
  }
  if (!root.children.length) root.textContent = 'Warming up...';
}
async function load(){ try { last = await get('/api/status'); } catch (e) { return; } draw(); }
window.reload = load;
document.getElementById('refresh').onclick = async () => { const j = await post('/api/refresh'); toast(j.ok, j.message); setTimeout(load, 5000); };
load(); setInterval(() => { if (!document.hidden && !document.querySelector('#accounts :focus-visible')) load(); }, 30000);
"""

HISTORY_BODY = f"""
<h1>{icon("clock")} Claim History</h1><p class="sub">Every drop the farmer has claimed for you, newest first. It keeps the last 500.</p>
<section><div class="in" id="list">Loading...</div></section>
"""

HISTORY_JS = r"""
get('/api/history').then(({claims}) => { const root = document.getElementById('list'); root.replaceChildren();
  for (const c of claims) root.append(el('div', {class:'line'}, el('div', {class:'loot', style:'flex:none;margin:0'}, https(c.image) ? el('img', {src: c.image, alt:'', referrerpolicy:'no-referrer', loading:'lazy'}) : el('span', {text:'🎁'})),
    el('div', {}, el('b', {text: c.drop}), el('br'), el('span', {class:'muted', text: c.game + ' · ' + c.campaign})), plat(c.platform.split(':')[0]), el('time', {class:'muted', text: when(c.at)})));
  if (!claims.length) root.append(el('div', {class:'empty', text:'Nothing claimed yet. History has to start somewhere.'})); });
"""


# --------------------------------------------------------------------------- free games

FREE_BODY = f"""
<h1>{icon("gift")} Free Games to Keep</h1>
<p class="sub">Free right now on Epic, Steam, GOG, itch.io and friends. Claim before the date shown and they're yours for good. Checked every hour.
Want a ping for new ones? Turn it on in <a href="/alerts">Alerts</a>.</p>
<div class="tabs" id="tabs"></div><div id="notes"></div><div class="grid" id="list">Loading...</div>
<p class="muted">Data from the Epic Games Store and <a href="https://www.gamerpower.com" target="_blank" rel="noopener">GamerPower.com</a>.</p>
"""

FREE_JS = r"""
const F = {game:['Games', g => g.kind === 'game' && !g.upcoming], epic:['Epic', g => g.store === 'Epic Games' && g.kind === 'game'], steam:['Steam', g => g.store === 'Steam' && g.kind === 'game'], soon:['Coming up', g => g.upcoming], loot:['In-game loot', g => g.kind === 'loot']};
let filter = 'game', d = null;
const day = iso => { const t = iso.length <= 10 ? new Date(iso + 'T12:00') : new Date(iso); return isNaN(t) ? iso : t.toLocaleDateString([], {dateStyle:'medium'}); };
function draw(){
  document.getElementById('tabs').replaceChildren(...Object.entries(F).map(([k, [label, f]]) => el('button', {class: k === filter ? 'on' : '', 'aria-pressed': String(k === filter), onclick: () => { filter = k; draw(); }}, label + ' ', el('span', {class:'muted', text: d.items.filter(f).length}))));
  document.getElementById('notes').replaceChildren(...d.errors.map(e => el('div', {class:'note bad', text: e})));
  const rows = d.items.filter(F[filter][1]).map(g => { const img = https(g.image) ? el('img', {src: g.image, alt:'', loading:'lazy', referrerpolicy:'no-referrer'}) : null; if (img) img.onerror = () => img.remove();
    return el('div', {class:'card'}, img, el('div', {class:'in'}, el('div', {class:'acts'}, el('span', {class:'badge', text: g.store}), g.worth ? el('span', {class:'badge'}, el('s', {text: g.worth})) : null, g.upcoming ? null : el('span', {class:'badge live', text:'Free'})),
      el('b', {text: g.title}), el('span', {class:'muted', text: g.upcoming ? 'Free from ' + day(g.starts) : g.ends ? 'Ends ' + day(g.ends) : 'No end date given'}), ext('btn sm', g.url, g.upcoming ? 'See it' : 'Get it') || el('span'))); });
  document.getElementById('list').replaceChildren(...(rows.length ? rows : [el('div', {class:'empty', text: d.updated ? 'Nothing free here. Capitalism wins this round.' : 'Still fetching the list. Try again in a few seconds.'})]));
}
async function load(){ d = await get('/api/freegames'); draw(); if (!d.updated) setTimeout(load, 4000); }
load();
"""


# --------------------------------------------------------------------------- steam

STEAM_BODY = f"""
<h1>{icon("steam")} Steam</h1>
<p class="sub">See which of your Steam games run Twitch or Kick drops, then farm them in one click.</p>
<section><h2>Your Steam profile</h2><div class="in"><p id="state" class="muted">Loading...</p>
<form id="f"><label class="f">Profile link or 17-digit Steam ID<input type="text" id="profile" autocomplete="off" placeholder="https://steamcommunity.com/id/yourname"></label>
<label class="f">Steam Web API key (optional, free)<input type="password" id="key" autocomplete="off" placeholder="Leave empty to use your wishlist only"></label>
<p class="muted">Steam only shows your whole library to a key. Get one at <a href="https://steamcommunity.com/dev/apikey" target="_blank" rel="noopener">steamcommunity.com/dev/apikey</a>
(any domain name works, like <code>localhost</code>). It's saved in the farmer's data volume and never shown again. Your profile's game details must be public.</p>
<div class="acts"><button id="go">Connect</button><button type="button" class="ghost" id="sync" hidden>Sync again</button><button type="button" class="ghost" id="bye" hidden>Disconnect</button></div></form></div></section>
<h2>{icon("target")} Your games that run drops <small id="count"></small><span class="right"><button class="sm" id="all" hidden></button></span></h2>
<div id="list"></div>
"""

STEAM_JS = r"""
let d, games; const $ = id => document.getElementById(id);
async function add(names){ // names: {platform: [game, ...]}
  for (const [p, list] of Object.entries(names)) { const s = games[p].settings, pr = [...(s.priority||[])], fresh = list.filter(n => !pr.some(x => norm(x) === norm(n))); if (!fresh.length) continue;
    const j = await post('/api/games/' + p, {mode: s.mode || 'all', priority: [...pr, ...fresh], exclude: (s.exclude||[]).filter(x => !fresh.some(n => norm(n) === norm(x)))}); toast(j.ok, j.message); if (!j.ok) return; }
  load(); }
function draw(){
  $('state').textContent = d.steamid ? 'Connected as ' + d.steamid + ': ' + d.library_count + ' library and ' + d.wishlist_count + ' wishlist games, synced ' + when(d.synced) + '. ' + d.note : 'Not connected.';
  $('sync').hidden = $('bye').hidden = !d.steamid; $('go').textContent = d.steamid ? 'Update' : 'Connect'; if (d.has_key) $('key').placeholder = 'A key is saved. Leave empty to keep it.';
  const picked = (p, n) => (games[p].settings.priority||[]).some(x => norm(x) === norm(n)), todo = {}; let n = 0;
  for (const m of d.matches) for (const [p, g] of Object.entries(m.platforms)) if (g.active && m.where === 'library' && !picked(p, g.name)) { (todo[p] = todo[p] || []).push(g.name); n++; }
  $('all').hidden = !n; $('all').textContent = 'Farm all ' + n + ' library games with live drops'; $('all').onclick = () => add(todo);
  $('count').textContent = d.steamid ? d.matches.length + ' matched' : '';
  $('list').replaceChildren(...d.matches.map(m => el('div', {class:'item'}, art('https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/' + m.appid + '/library_600x900.jpg', m.name),
    el('div', {class:'mid'}, el('div', {class:'name'}, m.name, el('span', {class:'badge', text: m.where === 'library' ? 'In library' : 'On wishlist'})),
      el('div', {class:'acts', style:'margin-top:8px'}, ...Object.entries(m.platforms).map(([p, g]) => el('span', {class:'acts'}, plat(p), g.active ? el('span', {class:'badge live', text:'● ' + g.active + ' live'}) : null,
        picked(p, g.name) ? el('span', {class:'badge live', text:'✓ Picked'}) : el('button', {class:'sm', 'aria-label':'Farm ' + g.name + ' on ' + TITLES[p], onclick: () => add({[p]: [g.name]})}, '+ Farm it'))))))));
  if (!d.matches.length) $('list').append(el('div', {class:'empty', text: d.steamid ? 'None of your Steam games are known to run drops. Impressive taste.' : 'Connect a profile to see matches.'}));
}
async function load(){ [d, games] = await Promise.all([get('/api/steam'), get('/api/games')]); draw(); }
async function act(btn, url, body){ btn.disabled = true; const j = await post(url, body); btn.disabled = false; toast(j.ok, j.message); if (j.ok) { $('key').value = ''; await load(); } }
$('f').onsubmit = e => { e.preventDefault(); act($('go'), '/api/steam', {profile: $('profile').value.trim() || d.steamid, key: $('key').value}); };
$('sync').onclick = () => act($('sync'), '/api/steam/sync'); $('bye').onclick = () => act($('bye'), '/api/steam/disconnect');
load();
"""


# --------------------------------------------------------------------------- alerts

ALERTS_BODY = f"""
<h1>{icon("bell")} Alerts</h1><p class="sub">Get told when loot lands, so you never have to look at this page again. All three are free.</p>
<section><h2>What to tell you about</h2><div class="in" id="events">Loading...</div></section>
<div id="channels"></div>
<p class="muted">Webhooks, tokens and passwords are saved in the farmer's data volume and never shown again. Keep this page on your LAN or VPN.</p>
"""

ALERTS_JS = r"""
const EV = {claimed:['Drop claimed', 'Loot landed in your inventory'], new_campaign:['New drops for my games', 'A campaign went live for a game in My Games'],
  login:['Login needed', 'An account was logged out and farming stopped'], free_games:['New free games', 'A new free-to-keep game showed up on Epic, Steam, itch.io...']};
const CH = {
  discord: ['Discord', ['In your Discord server: Server Settings > Integrations > Webhooks > New Webhook.', 'Pick a channel, click Copy Webhook URL, paste it here.'],
    [['webhook', 'Webhook URL', 'password', 'https://discord.com/api/webhooks/...']]],
  push: ['Push notifications', ['Install the free ntfy app on your phone (Android or iPhone), or open ntfy.sh in a browser.', 'Tap +, and subscribe to the topic below. Anyone who knows the topic can read it, so keep it unguessable.'],
    [['topic', 'Topic', 'text', ''], ['server', 'Server (yours, or the free public one)', 'text', 'https://ntfy.sh'], ['token', 'Access token (only for locked topics)', 'password', 'optional']]],
  email: ['Email', ['Gmail: turn on 2-step verification, create an app password at myaccount.google.com/apppasswords, and use that as the password.', 'Server smtp.gmail.com, port 587. Your normal Gmail password will not work.'],
    [['to', 'Send alerts to', 'text', 'you@example.com'], ['host', 'Mail server', 'text', 'smtp.gmail.com'], ['port', 'Port', 'number', '587'], ['user', 'Username', 'text', 'you@gmail.com'], ['password', 'Password (app password)', 'password', ''], ['sender', 'Sender address (if different from username)', 'text', 'optional']]]};
const say = async (p, after) => { const j = await p; toast(j.ok, j.message); if (j.ok && after) after(); return j; };
function channel(ch, d){
  const [title, steps, fields] = CH[ch], inputs = {}, body = el('div', {class:'in'}), sw = el('input', {type:'checkbox', class:'sw', 'aria-label': title + ' on or off'});
  sw.checked = d.enabled; sw.disabled = !d.ready; sw.onchange = () => say(post('/api/alerts/' + ch, {enabled: sw.checked}), load);
  const box = el('form', {onsubmit: async e => { e.preventDefault(); const v = {}; for (const [k, i] of Object.entries(inputs)) v[k] = i.value.trim(); say(post('/api/alerts/' + ch, v), load); }});
  box.append(el('ol', {class:'muted'}, ...steps.map(t => el('li', {text: t}))));
  const grid = el('div', {class: fields.length > 1 ? 'two' : ''});
  for (const [k, label, type, hint] of fields) { const secret = type === 'password', i = el('input', {type, autocomplete:'off', placeholder: secret && d.has_secret ? 'Saved. Leave empty to keep it.' : hint});
    if (!secret) i.value = d[k] ?? ''; if (k === 'topic' && !i.value) i.value = 'drops-' + [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(36).padStart(2, '0')).join('');
    inputs[k] = i; grid.append(el('label', {class:'f'}, label, i)); }
  box.append(grid, el('div', {class:'acts'}, el('button', {}, 'Save'), d.ready ? el('button', {type:'button', class:'ghost', onclick: e => { const b = e.currentTarget; b.disabled = true; say(post('/api/alerts/' + ch + '/test')).then(load); }}, 'Send a test') : null,
    d.ready ? el('button', {type:'button', class:'ghost', onclick: () => say(post('/api/alerts/' + ch, {forget: true}), load)}, 'Forget') : null));
  if (d.error) body.append(el('div', {class:'note bad', text: 'Last alert failed, ' + d.error}));
  body.append(box);
  return el('section', {id: ch}, el('h2', {}, title, el('small', {class: d.enabled && d.ready ? 'ok' : '', text: d.enabled && d.ready ? 'Enabled' : d.ready ? 'Off' : 'Not set up'}), el('span', {class:'right'}, sw)), body);
}
let first = true;
async function load(){ const d = await get('/api/alerts');
  document.getElementById('events').replaceChildren(...Object.entries(EV).map(([k, [t, s]]) => { const i = el('input', {type:'checkbox', class:'sw', 'aria-label': t}); i.checked = d.events[k];
    i.onchange = () => say(post('/api/alerts/events', {[k]: i.checked})); return el('div', {class:'line'}, el('div', {}, el('b', {text: t}), el('br'), el('span', {class:'muted', text: s})), i); }));
  document.getElementById('channels').replaceChildren(...Object.keys(CH).map(ch => channel(ch, d[ch])));
  if (first && location.hash) { const t = document.getElementById(location.hash.slice(1)); if (t) t.scrollIntoView(); } first = false; }
load();
"""


# --------------------------------------------------------------------------- VPN guide

VPN_BODY = f"""
<h1>{icon("shield")} VPN</h1>
<p class="sub">Send all of the farmer's traffic through one paid VPN connection. If the VPN drops, farming pauses until it's back, so nothing leaks out around it.</p>
<div class="note">A VPN hides your home address from the sites. It doesn't make farming safer for your accounts: Twitch and Kick see the login, whichever address it comes from. You don't need one to farm several accounts.</div>
<section><h2>Is it on?</h2><div class="in"><p id="vpn-state">Checking...</p>
<p><button id="vpn-check">Check the connection</button></p><p id="vpn-result" class="muted" role="status"></p></div></section>
<section><h2>Set it up</h2><div class="in"><label class="f">Your VPN<select id="provider"></select></label><div id="steps"></div></div></section>
<section><h2>Turn it off</h2><div class="in"><p>Run these on the server. The farmer restarts and goes back to your normal connection.</p><div id="off"></div></div></section>
"""

VPN_JS = r"""
const $ = id => document.getElementById(id);
function cmd(text){ const pre = el('pre', {text}), b = el('button', {class:'sm ghost', text:'Copy'});
  b.onclick = async () => { try { await navigator.clipboard.writeText(text); b.textContent = 'Copied'; }
    catch (e) { const r = document.createRange(); r.selectNodeContents(pre); const s = getSelection(); s.removeAllRanges(); s.addRange(r); b.textContent = 'Selected, press Ctrl+C'; }
    setTimeout(() => { b.textContent = 'Copy'; }, 3000); };
  return el('div', {class:'cmd'}, pre, b); }
let V;
function draw(){
  const p = V.providers.find(x => x.id === $('provider').value);
  $('steps').replaceChildren(
    el('h3', {text:'1. Get your ' + p.name + ' details'}),
    el('ol', {}, ...p.steps.map(text => el('li', {text}))), ext('btn sm ghost', p.url, 'Open ' + p.name) || '',
    el('h3', {text:'2. Save them on the server'}),
    el('p', {text:'Open a terminal on the server the farmer runs on (SWARM-01), then run:'}),
    cmd('mkdir -p ~/drops-vpn && cd ~/drops-vpn\ncurl -fsSo compose.yml ' + location.origin + '/vpn/compose.yml\ninstall -m 600 /dev/null vpn.env\nnano vpn.env'),
    el('p', {text:"Paste this into the editor and replace the PUT-...-HERE parts, keeping the quotes. Change the country if you like. Then press Ctrl+O, Enter, Ctrl+X to save and close."}),
    cmd(p.env),
    el('p', {class:'muted', text:"Type your details only into that file. Don't paste them into a chat."}),
    el('h3', {text:'3. Start the VPN'}),
    cmd('docker network create --driver overlay --attachable dropsfarmer_vpn\ndocker compose up -d\ndocker logs -f drops-vpn'),
    el('p', {text:'Wait for a line that says "Public IP address is ...", then press Ctrl+C. AUTH_FAILED means the username or password in vpn.env is wrong.'}),
    el('h3', {text:'4. Point the farmer at it'}),
    cmd('docker service update --network-add dropsfarmer_vpn --env-add DROPSFARMER_PROXY=' + V.target + ' drops-farmer_farmer'),
    el('p', {text:'The farmer restarts once. Your logins, games and claim history are kept.'}),
    el('h3', {text:'5. Check it'}),
    el('p', {text:'Reload this page and press "Check the connection" at the top.'}));
}
(async () => {
  V = await get('/api/vpn');
  show($('vpn-state'), !!V.proxy, V.proxy ? 'On. Traffic goes through ' + V.proxy + '.' : 'Off. The farmer uses your normal internet connection.');
  if (!V.proxy) $('vpn-state').className = '';
  $('vpn-check').hidden = !V.proxy;
  $('provider').append(...V.providers.map(p => el('option', {value: p.id, text: p.name})));
  $('provider').onchange = draw; draw();
  $('off').append(cmd('docker service update --env-rm DROPSFARMER_PROXY --network-rm dropsfarmer_vpn drops-farmer_farmer\ndocker rm -f drops-vpn'));
  $('vpn-check').onclick = async () => { const b = $('vpn-check'), r = $('vpn-result'); b.disabled = true; r.className = 'muted'; r.textContent = 'Checking...';
    const j = await post('/api/vpn/check'); show(r, j.ok, j.message); b.disabled = false; };
})();
"""
