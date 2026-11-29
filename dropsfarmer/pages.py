"""The /games picker and /inventory pages. Plain HTML + a sprinkle of JS, no build step.
All names coming from Twitch/Kick are inserted with textContent, never as HTML."""

from __future__ import annotations

import html

PAGE_CSS = """
:root{--bg:#f6f6f4;--fg:#1d1d1b;--card:#fff;--muted:#6b6b66;--accent:#7c3aed;--ok:#067647;--warn:#b54708;--err:#b42318;--line:#e3e3de;--chip:#efeef9}
@media (prefers-color-scheme:dark){:root{--bg:#151514;--fg:#ececea;--card:#1f1f1d;--muted:#9a9a94;--accent:#a78bfa;--ok:#47cd89;--warn:#fdb022;--err:#f97066;--line:#33332f;--chip:#2a2838}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0 auto;padding:16px;max-width:980px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:14px 0}
h1{font-size:22px;margin:8px 0} h2{font-size:18px;margin:2px 0 8px} h3{font-size:15px;margin:12px 0 6px}
.muted{color:var(--muted);font-size:13px} .ok{color:var(--ok)} .err{color:var(--err)} .warn{color:var(--warn)}
a{color:var(--accent)} nav a{margin-right:12px}
button{background:var(--accent);color:#fff;border:0;padding:7px 13px;border-radius:8px;font-weight:600;cursor:pointer;font-size:14px}
button.ghost{background:transparent;color:var(--accent);border:1px solid var(--line)}
button.sm{padding:3px 9px;font-size:13px}
button.on{background:var(--accent);color:#fff}
input[type=search],input[type=text]{width:100%;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font-size:14px}
.row{display:flex;align-items:center;gap:10px;padding:7px 0;border-top:1px solid var(--line)}
.row .name{flex:1;min-width:0;overflow-wrap:anywhere}
.art{width:36px;height:48px;border-radius:4px;object-fit:cover;background:var(--chip);flex:none}
.badge{display:inline-block;font-size:12px;padding:1px 8px;border-radius:99px;background:var(--chip);margin-left:6px;white-space:nowrap}
.badge.live{background:var(--ok);color:#fff} .badge.warn{background:var(--warn);color:#fff}
.picks li{margin:4px 0} .picks{padding-left:22px}
.chips span{display:inline-flex;align-items:center;gap:4px;background:var(--chip);border-radius:99px;padding:2px 4px 2px 10px;margin:3px}
.modes label{display:block;margin:4px 0;cursor:pointer}
.bar{height:8px;background:var(--chip);border-radius:99px;overflow:hidden;margin:3px 0 0}
.bar i{display:block;height:100%;background:var(--accent)}
.drop{padding:6px 0;border-top:1px dashed var(--line)}
.camp{display:flex;gap:12px} .camp .body{flex:1;min-width:0}
.sticky{position:sticky;bottom:0;background:var(--bg);padding:10px 0;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
@media (max-width:600px){.row{flex-wrap:wrap}.art{display:none}}
"""

NAV = ('<nav class="muted"><a href="/">Status</a><a href="/games">Pick games</a>'
       '<a href="/inventory">Inventory</a><a href="/login">Log in</a></nav>')


def render_page(title: str, body: str, js: str) -> str:
    return (f'<!doctype html><html><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Drops Farmer {html.escape(title)}</title><style>{PAGE_CSS}</style></head><body>'
            f'{NAV}{body}<script>{COMMON_JS}{js}</script></body></html>')


COMMON_JS = r"""
function el(tag, attrs, ...kids){ const e=document.createElement(tag);
  for (const [k,v] of Object.entries(attrs||{})) { if (k==='text') e.textContent=v; else if (k==='onclick') e.onclick=v; else e.setAttribute(k,v); }
  for (const k of kids) if (k!==null && k!==undefined && k!==false) e.append(k); return e; }
function show(e, ok, text){ e.className = ok ? 'ok' : 'err'; e.textContent = text; }
async function post(url, data){
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json','X-Requested-With':'dropsfarmer'},
                              body: JSON.stringify(data||{})});
  return r.json();
}
function art(src){ if (!src) return null;
  const i = el('img', {class:'art', alt:'', loading:'lazy', referrerpolicy:'no-referrer'});
  i.src = src.replace('{width}', '72').replace('{height}', '96'); i.onerror = () => i.remove(); return i; }
const norm = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '');
const TITLES = {twitch:'Twitch', kick:'Kick'};
"""

GAMES_BODY = """
<h1>🎮 Pick games to farm</h1>
<p class="muted">Nothing is farmed until you pick it. Games with drops running right now come first (pulled live
from Twitch and Kick), then games that have run drops before. <b>Pick</b> a game to farm it first; the order of your picks is the priority. <b>Never</b> blocks a game.
Saving here overrides the game lists in config.toml for every account on that platform.</p>
<div id="platforms">Loading...</div>
"""

GAMES_JS = r"""
const state = {};
function render(platform, data){
  const st = state[platform];
  const sec = el('section', {id: 'sec-' + platform});
  const picks = el('ol', {class: 'picks'}), never = el('div', {class: 'chips'});
  const list = el('div'), msg = el('p', {class: 'muted'});
  const search = el('input', {type: 'search', placeholder: 'Search games, or type one that isn\'t listed and press Enter'});

  function drawPicks(){
    picks.replaceChildren();
    st.priority.forEach((g, i) => picks.append(el('li', {},
      el('b', {text: g}), ' ',
      el('button', {class:'ghost sm', title:'Move up', onclick: () => { if (i) { st.priority.splice(i-1, 0, st.priority.splice(i, 1)[0]); dirty(); } }}, '↑'), ' ',
      el('button', {class:'ghost sm', title:'Move down', onclick: () => { if (i < st.priority.length-1) { st.priority.splice(i+1, 0, st.priority.splice(i, 1)[0]); dirty(); } }}, '↓'), ' ',
      el('button', {class:'ghost sm', title:'Remove', onclick: () => { st.priority.splice(i, 1); dirty(); }}, '✕'))));
    if (!st.priority.length) picks.append(el('li', {class:'muted', text: st.mode === 'only' ? 'No games picked, so the farmer is resting. Pick some below.' : 'No picks: every game with drops is fair game, soonest-ending first.'}));
    never.replaceChildren();
    st.exclude.forEach((g, i) => never.append(el('span', {}, g,
      el('button', {class:'ghost sm', title:'Allow again', onclick: () => { st.exclude.splice(i, 1); dirty(); }}, '✕'))));
    if (!st.exclude.length) never.append(el('span', {class:'muted', text:'nothing blocked'}));
  }
  function has(arr, name){ return arr.some(g => norm(g) === norm(name)); }
  function drop(arr, name){ const i = arr.findIndex(g => norm(g) === norm(name)); if (i >= 0) arr.splice(i, 1); }
  function drawList(){
    const q = norm(search.value);
    list.replaceChildren();
    for (const g of data.games) {
      if (q && !norm(g.name).includes(q)) continue;
      const picked = has(st.priority, g.name), blocked = has(st.exclude, g.name);
      const info = el('div', {class:'name'}, el('b', {text: g.name}),
        g.active ? el('span', {class:'badge live', text: g.active + ' live campaign' + (g.active > 1 ? 's' : '')}) : null,
        g.upcoming ? el('span', {class:'badge', text: g.upcoming + ' upcoming'}) : null,
        !g.live ? el('span', {class:'badge', text: 'no drops live right now'}) : null,
        g.unlinked ? el('span', {class:'badge warn', text: 'account not linked'}) : null);
      if (g.unlinked && g.link_url) info.append(' ', el('a', {href: g.link_url, target:'_blank', rel:'noopener noreferrer', text:'link it'}));
      list.append(el('div', {class:'row'}, art(g.image), info,
        el('button', {class: picked ? 'sm on' : 'ghost sm', onclick: () => { if (picked) drop(st.priority, g.name); else { drop(st.exclude, g.name); st.priority.push(g.name); } dirty(); }}, picked ? '★ Picked' : '☆ Pick'),
        el('button', {class: blocked ? 'sm on' : 'ghost sm', onclick: () => { if (blocked) drop(st.exclude, g.name); else { drop(st.priority, g.name); st.exclude.push(g.name); } dirty(); }}, blocked ? '🚫 Never' : 'Never')));
    }
    const typed = search.value.trim();
    if (typed && !data.games.some(g => norm(g.name) === norm(typed)))
      list.append(el('div', {class:'row'}, el('div', {class:'name muted', text: 'Not listed. Press Enter to pick "' + typed + '" anyway (spell it like the platform does).'})));
    if (!list.children.length) list.append(el('p', {class:'muted', text:'No games match.'}));
  }
  function dirty(){ st.dirty = true; msg.className = 'warn'; msg.textContent = 'Unsaved changes.'; drawPicks(); drawList(); }
  search.oninput = drawList;
  search.onkeydown = (e) => { if (e.key === 'Enter' && search.value.trim()) { const t = search.value.trim();
    if (!has(st.priority, t)) { drop(st.exclude, t); st.priority.push(t); } search.value = ''; dirty(); } };

  const modes = el('div', {class:'modes'});
  for (const [val, text] of [['all', 'Farm every game with drops, my picks first'], ['only', 'Only farm my picks']]) {
    const r = el('input', {type:'radio', name:'mode-' + platform, value: val}); r.checked = st.mode === val;
    r.onchange = () => { st.mode = val; dirty(); };
    modes.append(el('label', {}, r, ' ' + text));
  }
  const save = el('button', {onclick: async () => {
    const j = await post('/api/games/' + platform, {mode: st.mode, priority: st.priority, exclude: st.exclude});
    show(msg, j.ok, j.message); if (j.ok) st.dirty = false; }}, 'Save ' + TITLES[platform] + ' picks');
  const reset = el('button', {class:'ghost', onclick: async () => {
    const j = await post('/api/games/' + platform, {reset: true}); show(msg, j.ok, j.message); if (j.ok) load(); }}, 'Use config.toml instead');

  sec.append(el('h2', {text: TITLES[platform] || platform}),
    el('p', {class:'muted', text: data.saved ? 'Using the picks saved on this page.' : 'Using the game lists from config.toml (nothing saved here yet).'}),
    modes, el('h3', {text: 'Your picks, in priority order'}), picks,
    el('h3', {text: 'Never farm'}), never,
    el('h3', {text: 'All games'}), search, list,
    el('div', {class:'sticky'}, save, data.saved ? reset : null, msg));
  drawPicks(); drawList();
  return sec;
}
async function load(){
  const data = await (await fetch('/api/games', {cache:'no-store'})).json();
  const root = document.getElementById('platforms'); root.replaceChildren();
  for (const [platform, d] of Object.entries(data)) {
    state[platform] = {mode: d.settings.mode || 'all', priority: [...(d.settings.priority||[])], exclude: [...(d.settings.exclude||[])], dirty: false};
    root.append(render(platform, d));
  }
  if (!root.children.length) root.textContent = 'No platforms are enabled.';
}
window.onbeforeunload = () => Object.values(state).some(s => s.dirty) ? true : undefined;
load();
"""

INVENTORY_BODY = """
<h1>🎒 Inventory</h1>
<p class="muted">Every current and upcoming campaign per account, with each drop's progress.
<b>#1</b> is what the farmer works on first. Auto-claim grabs anything ready.</p>
<p><button id="refresh">Refresh campaigns now</button> <span id="refresh-msg" class="muted"></span></p>
<div id="accounts">Loading...</div>
"""

INVENTORY_JS = r"""
function when(iso){ if (!iso) return ''; const d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString([], {dateStyle:'medium', timeStyle:'short'}); }
function mins(m){ m = Math.round(m); return m >= 60 ? Math.floor(m/60) + 'h ' + (m%60) + 'm' : m + 'm'; }
function campaign(c){
  const head = el('div', {}, el('b', {text: c.game}), ' · ', document.createTextNode(c.name),
    c.rank !== null ? el('span', {class:'badge live', text: '#' + (c.rank + 1)})
      : c.skip_reason !== 'account not linked' ? el('span', {class:'badge', text: c.skip_reason || c.state}) : null,
    !c.linked ? el('span', {class:'badge warn', text:'account not linked'}) : null);
  if (!c.linked && c.link_url) head.append(' ', el('a', {href: c.link_url, target:'_blank', rel:'noopener noreferrer', text:'link your game account'}));
  const times = el('div', {class:'muted', text: (c.state === 'upcoming' ? 'Starts ' + when(c.starts) + ' · ' : '') + (c.ends ? 'Ends ' + when(c.ends) : 'No end date')});
  const drops = el('div');
  for (const d of c.drops) {
    const pct = d.required ? Math.min(100, 100 * d.minutes / d.required) : (d.claimed ? 100 : 0);
    const label = d.claimed ? '✓ claimed' : d.claimable ? '🎁 ready, claiming' : mins(d.minutes) + ' / ' + mins(d.required);
    const bar = el('div', {class:'bar'}, el('i', {style: 'width:' + pct.toFixed(1) + '%'}));
    drops.append(el('div', {class:'drop'}, el('div', {}, document.createTextNode(d.name + ' '), el('span', {class: d.claimed ? 'ok' : 'muted', text: label})), bar));
  }
  return el('div', {class:'camp row'}, art(c.image), el('div', {class:'body'}, head, times, drops));
}
async function load(){
  let s; try { s = await (await fetch('/api/status', {cache:'no-store'})).json(); } catch (e) { return; }
  const root = document.getElementById('accounts'); root.replaceChildren();
  for (const [key, p] of Object.entries(s.platforms)) {
    const title = (TITLES[p.platform] || key) + (p.account_name && p.account_name !== 'default' ? ' · ' + p.account_name : '');
    const sec = el('section', {}, el('h2', {text: title}),
      el('p', {class:'muted', text: (p.account ? 'Logged in as ' + p.account + ' · ' : '') + (p.state || '')}));
    const inv = p.inventory || [];
    if (!inv.length) sec.append(el('p', {class:'muted', text: p.account ? 'No current or upcoming campaigns.' : 'Log in first to see campaigns.'}));
    for (const c of inv) sec.append(campaign(c));
    root.append(sec);
  }
  if (!root.children.length) root.textContent = 'Warming up...';
}
document.getElementById('refresh').onclick = async () => {
  const j = await post('/api/refresh'); show(document.getElementById('refresh-msg'), j.ok, j.message);
  setTimeout(load, 5000);
};
load(); setInterval(load, 30000);
"""
