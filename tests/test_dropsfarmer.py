import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from dropsfarmer import kick, twitch
from dropsfarmer.config import Config, PlatformConfig, Store, load_config
from dropsfarmer.engine import Campaign, Channel, Drop, Farmer, Platform, rank_campaigns
from dropsfarmer.util import deep_merge, now, parse_time


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


# ------------------------------------------------------------------ util

def test_parse_time_handles_twitch_nanoseconds():
    dt = parse_time("2026-11-29T15:00:00.123456789Z")
    assert dt.year == 2026 and dt.tzinfo is not None


def test_deep_merge_merges_drops_by_id():
    a = {"timeBasedDrops": [{"id": "1", "self": {"currentMinutesWatched": 30}}]}
    b = {"timeBasedDrops": [{"id": "1", "name": "x", "requiredMinutesWatched": 60}, {"id": "2"}]}
    m = deep_merge(a, b)
    d1 = m["timeBasedDrops"][0]
    assert d1["self"]["currentMinutesWatched"] == 30 and d1["requiredMinutesWatched"] == 60
    assert len(m["timeBasedDrops"]) == 2


# ------------------------------------------------------------------ twitch parsing

def twitch_campaign(minutes=30, claim_id=None, claimed=False, linked=True, channels=None):
    t = now()
    return {
        "id": "camp1", "name": "Winter Loot", "status": "ACTIVE",
        "startAt": iso(t - timedelta(days=1)), "endAt": iso(t + timedelta(days=3)),
        "game": {"id": "263490", "displayName": "Rust", "slug": "rust"},
        "self": {"isAccountConnected": linked}, "accountLinkURL": "https://link",
        "allow": {"channels": [{"id": "1", "name": c} for c in channels] if channels else None, "isEnabled": True},
        "timeBasedDrops": [{
            "id": "d1", "requiredMinutesWatched": 60, "startAt": iso(t - timedelta(days=1)),
            "endAt": iso(t + timedelta(days=3)), "preconditionDrops": None,
            "benefitEdges": [{"benefit": {"id": "b1", "name": "Cool Hat"}}],
            "self": {"currentMinutesWatched": minutes, "dropInstanceID": claim_id, "isClaimed": claimed},
        }, {
            "id": "d2", "requiredMinutesWatched": 120, "preconditionDrops": [{"id": "d1"}],
            "benefitEdges": [{"benefit": {"id": "b2", "name": "Cooler Hat"}}],
        }],
    }


def test_twitch_parse_basic():
    c = twitch.parse_campaign(twitch_campaign())
    assert c.game_name == "Rust" and c.game_slug == "rust" and c.linked
    assert c.drops[0].name == "Cool Hat" and c.drops[0].remaining_minutes == 30
    assert c.next_drop().id == "d1"  # d2 is chained behind d1


def test_twitch_claimable_and_acl():
    c = twitch.parse_campaign(twitch_campaign(minutes=60, claim_id="inst-1", channels=["streamer_a"]))
    assert c.drops[0].claimable and c.drops[0].claim_ref == "inst-1"
    assert c.channels == ["streamer_a"]


def test_twitch_claimed_benefits_mark_finished_campaign():
    data = twitch_campaign()
    data["timeBasedDrops"][0].pop("self")
    c = twitch.parse_campaign(data, {"b1": now()})
    assert c.drops[0].claimed


def test_twitch_op_hash_override():
    cfg = PlatformConfig(extra={"gql_hashes": {"Inventory": "deadbeef"}})
    p = twitch.TwitchPlatform(cfg, Config(data_dir=Path("/nonexistent-dropsfarmer")), Store(Path("/nonexistent-dropsfarmer")))
    op = p.op("Inventory")
    assert op["extensions"]["persistedQuery"]["sha256Hash"] == "deadbeef"
    op2 = p.op("GameDirectory", {"slug": "rust", "options": {"sort": "VIEWER_COUNT"}})
    assert op2["variables"]["slug"] == "rust"
    assert op2["variables"]["options"]["systemFilters"] == ["DROPS_ENABLED"]
    assert op2["variables"]["options"]["sort"] == "VIEWER_COUNT"


def test_twitch_fetch_campaigns_merges_everything():
    cfg = PlatformConfig()
    p = twitch.TwitchPlatform(cfg, Config(data_dir=Path("/nonexistent-dropsfarmer")), Store(Path("/nonexistent-dropsfarmer")))
    p.user_id = "42"
    full = twitch_campaign(minutes=45)
    inv_entry = {"id": "camp1", "timeBasedDrops": [{"id": "d1", "self": full["timeBasedDrops"][0]["self"]}]}
    details = {k: v for k, v in full.items() if k != "self"}
    for d in details["timeBasedDrops"]:
        d.pop("self", None)
    dash = {"id": "camp1", "status": "ACTIVE", "self": {"isAccountConnected": True},
            "game": full["game"], "name": full["name"], "startAt": full["startAt"], "endAt": full["endAt"]}

    async def fake_gql(ops):
        if isinstance(ops, list):
            return [{"data": {"user": {"dropCampaign": details}}} for _ in ops]
        name = ops["operationName"]
        if name == "Inventory":
            return {"data": {"currentUser": {"inventory": {"dropCampaignsInProgress": [inv_entry], "gameEventDrops": []}}}}
        if name == "ViewerDropsDashboard":
            return {"data": {"currentUser": {"dropCampaigns": [dash]}}}
        raise AssertionError(name)

    p.gql = fake_gql
    camps = asyncio.run(p.fetch_campaigns())
    assert len(camps) == 1
    d1 = camps[0].drop("d1")
    assert d1.current_minutes == 45 and d1.required_minutes == 60 and d1.name == "Cool Hat"


def test_twitch_channel_from_user():
    user = {"id": "9", "login": "bob", "displayName": "Bob", "stream": {"id": "s", "viewersCount": 5},
            "broadcastSettings": {"game": {"id": "263490", "name": "Rust"}}}
    ch = twitch.channel_from_user(user)
    assert ch.game_id == "263490" and ch.viewers == 5
    assert twitch.channel_from_user({**user, "stream": None}) is None


# ------------------------------------------------------------------ kick parsing

def kick_payloads(progress=0.5, claimed=False):
    t = now()
    public = {"data": [{
        "id": "kc1", "name": "Rust Kick Drops", "status": "active",
        "starts_at": iso(t - timedelta(days=1)), "ends_at": iso(t + timedelta(days=2)),
        "category": {"id": 13, "name": "Rust", "slug": "rust"},
        "channels": [{"slug": "SomeStreamer"}],
        "rewards": [{"id": "r1", "name": "Kick Hoodie", "required_units": 120}],
    }, {"id": "old", "status": "expired", "category": {"id": 1}, "rewards": []}]}
    prog = {"data": [{"id": "kc1", "rewards": [{"id": "r1", "progress": progress, "claimed": claimed}]}]}
    return public, prog


def test_kick_parse_and_progress():
    public, prog = kick_payloads(0.5)
    camps = kick.parse_campaigns(public, prog)
    assert len(camps) == 1
    c = camps[0]
    assert c.channels == ["somestreamer"] and c.game_id == "13"
    assert c.drops[0].current_minutes == 60 and not c.drops[0].claimable


def test_kick_claimable_when_complete():
    public, prog = kick_payloads(1)
    c = kick.parse_campaigns(public, prog)[0]
    assert c.drops[0].claimable
    public, prog = kick_payloads(1, claimed=True)
    c = kick.parse_campaigns(public, prog)[0]
    assert c.drops[0].claimed and not c.drops[0].claimable


def test_kick_channel_from_info():
    info = {"id": 77, "slug": "bob", "user": {"username": "Bob"},
            "livestream": {"id": 555, "is_live": True, "viewer_count": 10, "categories": [{"id": 13, "name": "Rust"}]}}
    ch = kick.channel_from_info(info)
    assert ch.id == "77" and ch.stream_id == "555" and ch.game_id == "13" and ch.live
    off = kick.channel_from_info({"id": 77, "slug": "bob", "livestream": None})
    assert not off.live


def test_kick_clean_token():
    assert kick.clean_token(' "Bearer 123%7Cabc" ') == "123|abc"


# ------------------------------------------------------------------ ranking

def mk_campaign(cid, game, ends_in_h, remaining=30, linked=True, required=60):
    t = now()
    return Campaign(platform="x", id=cid, name=cid, game_id=game, game_name=game,
                    starts_at=t - timedelta(hours=1), ends_at=t + timedelta(hours=ends_in_h), linked=linked,
                    drops=[Drop(id=cid + "d", name="loot", required_minutes=required,
                                current_minutes=required - remaining)])


def test_rank_priority_then_ending_soonest():
    cs = [mk_campaign("a", "Rust", 50), mk_campaign("b", "Apex", 5), mk_campaign("c", "Rust", 10),
          mk_campaign("u", "Rust", 1, linked=False), mk_campaign("done", "Rust", 3, remaining=0)]
    cfg = PlatformConfig(priority=["rust"])
    assert [c.id for c in rank_campaigns(cs, cfg)] == ["c", "a", "b"]
    cfg = PlatformConfig(priority=["Rust"], priority_only=True)
    assert [c.id for c in rank_campaigns(cs, cfg)] == ["c", "a"]
    cfg = PlatformConfig(exclude=["Rust"])
    assert [c.id for c in rank_campaigns(cs, cfg)] == ["b"]


def test_rank_skips_impossible():
    cs = [mk_campaign("tight", "Rust", 0.5, remaining=120, required=120)]
    assert rank_campaigns(cs, PlatformConfig()) == []
    assert len(rank_campaigns(cs, PlatformConfig(skip_impossible=False))) == 1


# ------------------------------------------------------------------ engine with a fake platform

class FakePlatform(Platform):
    name = "fake"
    heartbeat_seconds = 0.01
    probe_minutes = 0.0

    def __init__(self):
        self.camp = mk_campaign("camp", "Rust", 24, remaining=2)
        self.channels = [Channel(id="1", login="alpha", viewers=10), Channel(id="2", login="beta", viewers=5)]
        self.watching = None
        self.watched_log = []
        self.claims = []
        self.offline = set()
        self.beats = 0

    async def login(self, interactive=True):
        return "tester"

    async def fetch_campaigns(self):
        return [self.camp]

    async def claim(self, campaign, drop):
        self.claims.append(drop.id)
        return True

    async def find_channels(self, campaign):
        return [c for c in self.channels if c.login not in self.offline]

    async def check_channel(self, channel, campaign):
        return channel.login not in self.offline

    async def start_watching(self, channel):
        self.watching = channel
        self.watched_log.append(channel.login)

    async def heartbeat(self, channel):
        self.beats += 1
        if self.beats == 5:
            self.offline.add("alpha")  # alpha's stream dies mid-watch
        d = self.camp.drops[0]
        if channel.login not in self.offline:
            d.current_minutes = min(d.required_minutes, d.current_minutes + 0.25)
            if d.current_minutes >= d.required_minutes:
                d.claimable = True
        return channel.login not in self.offline

    async def stop_watching(self):
        self.watching = None


def test_farmer_switches_channel_and_claims(monkeypatch):
    import dropsfarmer.engine as engine
    monkeypatch.setattr(engine, "jitter", lambda s, spread=0.15: s)
    fp = FakePlatform()
    cfg = Config(data_dir=Path("/nonexistent-dropsfarmer"), refresh_minutes=0.001, idle_minutes=0.001)
    m = Farmer(fp, PlatformConfig(), cfg)
    # make the 60s channel check fire instantly
    real_monotonic = engine.time.monotonic
    offset = {"v": 0.0}

    def fast_monotonic():
        offset["v"] += 30
        return real_monotonic() + offset["v"]

    import types
    monkeypatch.setattr(engine, "time", types.SimpleNamespace(monotonic=fast_monotonic))

    async def go():
        task = asyncio.create_task(m.run())
        for _ in range(400):
            await asyncio.sleep(0.01)
            if fp.claims:
                break
        m.stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(go())
    assert fp.watched_log[0] == "alpha"
    assert "beta" in fp.watched_log, fp.watched_log
    assert fp.claims == ["campd"]


def test_load_example_config():
    cfg = load_config(Path(__file__).parent.parent / "config.example.toml")
    assert cfg.twitch.enabled and isinstance(cfg.kick.priority, list)


def test_status_page_serves_html_and_json():
    from dropsfarmer.status import Status, serve

    async def go():
        st = Status()
        st.set("twitch", state="logging in", login={"uri": "https://www.twitch.tv/activate", "code": "ABCD1234"})
        st.claimed("kick", "Hoodie <b>", "Camp", "Rust")
        server = await serve(st, 0, "127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        out = {}
        for path in ("/", "/api/status", "/healthz"):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            await w.drain()
            out[path] = (await r.read()).decode()
            w.close()
        server.close()
        return out

    out = asyncio.run(go())
    assert "ABCD1234" in out["/"] and "Hoodie &lt;b&gt;" in out["/"]
    assert '"code": "ABCD1234"' in out["/api/status"]
    assert out["/healthz"].endswith("ok")
