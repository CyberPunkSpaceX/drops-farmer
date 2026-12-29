# Drops Farmer (Twitch + Kick)

> *Watching streams so you don't have to. Your eyes have suffered enough.*

A small Python CLI that mines **Twitch Drops** and **Kick Drops** on autopilot:

- Finds active drop campaigns for your account on both platforms.
- Picks the best one (your priority list first, then whatever ends soonest).
- "Watches" an eligible live channel **without downloading video**.
- Notices when a streamer goes offline or switches games and hops to another channel.
- Notices when a channel isn't giving progress and ditches it.
- **Auto-claims** every drop the moment it's ready (optionally pinging Discord).

## ⚠️ The fine print, in the big print

Automated watching probably breaks the Twitch and Kick Terms of Service, which
generally say you shouldn't use bots or automation to inflate views or interact with
the service. Accounts can be warned, banned, or lose their drops. You use this at your
own risk, with your own accounts. The software comes with no warranty, no guarantees,
and no sympathy. If your account gets banned, the farmer will be sad for about zero
milliseconds.

Both sites change their private APIs without telling anyone. When that happens, parts
of this tool will break until someone updates them (see *When it breaks* below).

## How it works

| | Twitch | Kick |
|---|---|---|
| Login | Official device-code login (enter a code at twitch.tv/activate) | Your browser's `session_token` cookie |
| Campaigns | Twitch GQL (`Inventory`, `ViewerDropsDashboard`, `DropCampaignDetails`) | `web.kick.com/api/v1/drops/campaigns` + `/drops/progress` |
| Watching | HEAD requests on the lowest quality HLS chunks every ~20 s | Viewer websocket: handshake, ping every ~15 s, a "watch" event every minute |
| Claiming | `DropsPage_ClaimDropRewards` | `POST /drops/claim` |
| Channels | The campaign's allowed channels, or the game directory filtered to "Drops Enabled" | The campaign's channels, or live streams in the category |

The Twitch approach is modelled on the open-source
[TwitchDropsMiner](https://github.com/DevilXD/TwitchDropsMiner), and the Kick one on
[KickAutoDrops](https://github.com/PBA4EVSKY/kickautodrops). Kick sits behind
Cloudflare, so requests go out through `curl_cffi` dressed up as Chrome.

Both platforms mine in parallel, since they don't share a
watch limit.

## Setup

You need **Python 3.11+**.

```bash
# macOS / Linux
./run.sh login twitch     # first run creates .venv and config.toml
./run.sh login kick
./run.sh                  # start mining
```

```bat
:: Windows
run.bat login twitch
run.bat login kick
run.bat
```

Or by hand:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp config.example.toml config.toml
python -m dropsfarmer login twitch
python -m dropsfarmer login kick
python -m dropsfarmer run
```

### Twitch login
`login twitch` prints a code and opens `https://www.twitch.tv/activate`. Type the code
there and you're done. The token is saved in `data/twitch.json`.

**Link your game accounts** (Steam, Epic, Riot...) on the campaign's page, or Twitch
will happily let you earn drops that go nowhere. The farmer skips unlinked campaigns
by default and logs the link URL.

### Kick login
Kick has no app-style login, so you hand over a browser cookie. (Running in Docker? Use the
status page's `/login` instead; see *Docker / Docker Swarm*.)

1. Log in at https://kick.com.
2. Open DevTools (F12) > **Application** (Chrome) or **Storage** (Firefox) > **Cookies** > `https://kick.com`.
3. Copy the value of **`session_token`**.
4. Run `login kick` and paste it. (Or put it in `config.toml`, or point
   `cookies_file` at a `cookies.txt` export.)

That cookie **is** your Kick account. Don't paste it anywhere else. When Kick logs you
out (it expires after a while), repeat the steps.

## Commands

| Command | What it does |
|---|---|
| `run [twitch\|kick]` | Mine drops (default if you give no command) |
| `login twitch\|kick` | Log in and save the token |
| `logout twitch\|kick` | Forget the saved token |
| `campaigns [twitch\|kick] [--all]` | List campaigns, your progress, and the mining order (`#1`, `#2`...) |
| `claim [twitch\|kick]` | Claim everything that's ready, then exit |

Add `-v` for debug logs and `-c path/to/config.toml` for a different config. Logs are
also written to `data/farmer.log`.

## Config

Everything lives in `config.toml` (copied from `config.example.toml`). The highlights:

```toml
[twitch]
priority = ["Rust", "Marvel Rivals"]   # exact game names, best first
priority_only = false                  # true = ONLY these games
exclude = ["Some Game I Hate"]
channel_blacklist = ["that_one_guy"]

[kick]
priority = ["Rust"]

[general]
discord_webhook = "https://discord.com/api/webhooks/..."   # ping on claim
```

With an empty `priority`, the farmer mines every campaign you're eligible for, ending
soonest first. Drops that can't be finished before their campaign ends are skipped.

## The web pages

When `status_port` is set (it is in Docker), the farmer serves a few pages:

| Page | What it's for |
|---|---|
| `/` | Status: what each account is watching, recent claims |
| `/games` | **Pick games.** Games with live drop campaigns come first, then ~90 games that have run drops before (EVE Online, World of Warships, War Thunder...). ☆ Pick a game to farm it first (use ↑ ↓ to set the order), or block it with **Never**. Choose "Only farm my picks" to ignore everything else. Type a game that isn't listed and press Enter to add it. |
| `/inventory` | Every current and upcoming campaign per account, with each drop's progress, what's claimed, what's #1 in line, why the others are skipped, and a link when a game account isn't linked yet. **Refresh campaigns now** skips the wait. |
| `/login` | Twitch code and Kick login |

In Docker the farmer **farms nothing until you pick games** there (the image's config sets
`priority_only = true` with an empty list). Run from source with the example config, it farms every
game until you pick some.

Picks saved on `/games` are stored in the data volume (`games.json`). They replace `priority`,
`priority_only` and `exclude` from config.toml for every account on that platform, and the farmer
switches right away. **Use config.toml instead** on that page undoes it. Game names match ignoring
case and punctuation, so "THE FINALS" and "The Finals" are the same game.

## Docker / Docker Swarm

Every push to `main` builds `ghcr.io/cyberpunkspacex/drops-farmer:latest` (plus a
`sha-xxxxxxx` tag) through GitHub Actions. The container runs headless and serves a
small **status page on port 8089** inside the container (the swarm stack publishes it on **8092**): what it's watching, campaign progress, recent claims,
and the **Twitch login code** when it needs one. JSON lives at `/api/status`.

Saved logins and logs live in the `/data` volume. That's a local volume (SQLite-style
rule: never Gluster), so the stack pins the service to one node via `DF_NODE`.

First deploy:

```bash
DF_NODE=CP-DOCKER-SWARM-01 docker stack deploy --with-registry-auth \
  -c deploy/drops-farmer-stack.yml drops-farmer
```

Then open **`http://<node>:8092/login`** (or the proxied URL) and log in:

The page has a "How to log in" guide for each account, which opens by itself when a login is needed.

- **Twitch**: the page shows a code. Open twitch.tv/activate, type it, done.
- **Kick**: log in on kick.com, copy the `session_token` cookie (F12 > Storage in Firefox,
  Application in Chrome/Edge) and paste it into the box. There's also a **Send Kick login**
  bookmark that does it in one click, in browsers where Kick lets bookmarks read that cookie.

Logins are saved in the `/data` volume. When one expires, the status page says "needs login";
repeat the step above. The login page accepts new logins from anyone who can reach it, so keep it
behind a LAN/VPN-only access list. (A docker secret mounted at
`/run/secrets/dropsfarmer_kick_session_token` still works as a fallback for Kick.)

To change settings (priority games, Discord webhook...), copy `deploy/config.docker.toml`,
edit it, and mount it over `/app/config.toml` as a docker config.

Nightly backup: `sudo sh deploy/install-backup.sh` installs a systemd timer (04:45 UTC) that runs
`deploy/backup.sh`, which tars the data volume to `/mnt/gluster/backups/drops-farmer` and keeps 30 days.

## Farming order

Two settings per platform on **My Games** (or `order` / `take_turns` under `[twitch]` and `[kick]`):

- **What comes first**: `order = "priority"` works down your list. `order = "soonest"` goes by end date
  instead. Campaigns that can still be finished completely come first. Ones with only some rewards
  still in reach come last, and rewards that can't be finished in time are skipped.
- **Take turns**: `take_turns = true` lets one account at a time farm a game. The next account starts
  when it's finished, or when that account can't farm it (logged out, or no streamer live). Meanwhile
  the others work on their other games. Off by default, because farming on all accounts at once is faster.

## The web pages

The status port serves a small dashboard. There's no login on it, so keep it on your LAN or VPN.

| Page | What it does |
|---|---|
| Dashboard | What's being farmed, live drops for your games (with "start within" deadlines), recent loot |
| Game Library, My Games | Pick, order and block games. Changes save by themselves |
| Inventory | Every campaign and reward with progress. **Skip** makes the farmer leave a campaign alone |
| Claim History | The last 500 claims, kept across restarts |
| Free Games | Free-to-keep games and loot from Epic's feed and [GamerPower](https://www.gamerpower.com), checked hourly |
| Steam | Matches your wishlist, or your whole library with a free Steam Web API key, against drop games |
| Alerts | Discord webhook, phone/browser push through [ntfy](https://ntfy.sh), or email over SMTP |
| Accounts & Login | Add or remove accounts, Twitch code and Kick token logins |
| VPN | Setup guide per VPN provider, and a connection check |

Alert settings, the Steam key, skips and history live in `data/` as JSON files next to the logins.
Secrets are write-only: the pages can replace or forget them, never read them back. A
`discord_webhook` in `config.toml` is used until you save or forget Discord on the Alerts page.

## Several accounts

Add them on the **Accounts & Login** page: pick Twitch or Kick, give it a nickname, and optionally
list the only games it should farm (empty = the Game Library picks). It starts right away, no restart,
and logs in on its own card. **Remove account** stops it and deletes its saved login.
**Disconnect**, on any connected account, deletes the login but keeps the account, so you can log in as someone else.

One Twitch or Kick login delivers to one game account per game. So one login can cover one EVE
account and one Rust account, and five EVE accounts need five logins. Link each game account
while logged in as the matching Twitch or Kick login.

Accounts added on the page live in `data/accounts.json`. They can also be listed in config.toml,
where each inherits the platform's settings and can override them:

```toml
[twitch]
priority = ["Rust"]

[[twitch.accounts]]
name = "main"

[[twitch.accounts]]
name = "alt"
priority = ["Marvel Rivals"]
```

No `accounts` list means one account called `default`, which keeps its existing login.
Only farm accounts that are yours. More accounts means more automated watching, so the
ToS warning above applies to each of them.

## VPN

The **VPN** page (`/vpn`) has a step-by-step guide with copy buttons for NordVPN, Proton VPN,
Surfshark, Mullvad, ExpressVPN, Private Internet Access, CyberGhost, Windscribe, IVPN, AirVPN,
PureVPN, IPVanish, TorGuard and any WireGuard server of your own, plus a button that checks which
address the farmer goes out through. Paid plans only: free tiers tend to log, sell or throttle.

One [gluetun](https://github.com/qdm12/gluetun) container holds the connection and the whole farmer
goes through it. It runs as a plain compose container next to the swarm, because it needs the
`/dev/net/tun` device, and shares an attachable overlay network with the farmer. If it drops, the
farmer waits instead of falling back to your normal connection.

`DROPSFARMER_PROXY` (or `proxy` under `[general]`) is the setting that points the farmer at it. When you
redeploy the stack, add `-c drops-farmer-vpn.yml` or the farmer goes back to the direct connection.
Discord and ntfy alerts use the tunnel too, so an ntfy server on your own LAN needs
`FIREWALL_OUTBOUND_SUBNETS` in `vpn.env`.

A VPN is for privacy. It doesn't protect accounts from bans, since the sites see the login itself.

## When it breaks

- **Twitch: "GQL hash ... is outdated".** Twitch rotated a persisted query. Find the
  new hash (TwitchDropsMiner's `constants.py` usually has it within days, or copy it from
  your browser's devtools Network tab on twitch.tv/drops) and put it in `config.toml`:
  ```toml
  [twitch.gql_hashes]
  Inventory = "new-hash-here"
  ```
  Keys: `Inventory`, `Campaigns`, `CampaignDetails`, `CurrentDrop`, `ClaimDrop`,
  `GetStreamInfo`, `PlaybackAccessToken`, `GameDirectory`.
- **Kick: 401/419 or "session expired".** Grab a fresh `session_token` and run `login kick`.
- **Kick: "HTML page instead of JSON (Cloudflare challenge?)".** Cloudflare's having a
  day. Update curl_cffi (`pip install -U curl_cffi`), wait it out, or use a different network.
- **No progress on a channel.** The farmer gives up on a channel after `stall_minutes` with
  no progress and blacklists it for an hour. If *every* channel stalls, check that the
  campaign's game account is linked.

## Tests

```bash
pip install pytest
python -m pytest
```

The tests cover parsing, campaign ranking, and the watch/switch/claim loop against a
fake platform. They don't touch the real sites, which is wise, since the real sites
bite.
