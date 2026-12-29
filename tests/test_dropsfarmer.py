import re
import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from dropsfarmer import kick, twitch
from dropsfarmer.config import Config, PlatformConfig, Store, load_config
from dropsfarmer.engine import Campaign, Channel, Drop, Farmer, Platform, inventory_rows, rank_campaigns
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


def test_twitch_earned_drop_without_instance_id_gets_claim_id():
    # Twitch stopped sending dropInstanceID: an earned drop must still become claimable
    c = twitch.parse_campaign(twitch_campaign(minutes=60), user_id="42")
    d = c.drops[0]
    assert d.claimable and d.claim_ref == "42#camp1#d1"
    # not earned yet -> nothing to claim
    c = twitch.parse_campaign(twitch_campaign(minutes=59), user_id="42")
    assert not c.drops[0].claimable and c.drops[0].claim_ref is None
    # already claimed -> leave it alone
    c = twitch.parse_campaign(twitch_campaign(minutes=60, claimed=True), user_id="42")
    assert not c.drops[0].claimable


def test_twitch_probe_credits_the_campaign_twitch_is_counting(tmp_path):
    p = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=tmp_path), Store(tmp_path))
    p.user_id = "42"
    chosen = twitch.parse_campaign(twitch_campaign(minutes=10), user_id="42")
    other_data = twitch_campaign(minutes=0)
    other_data["id"] = "camp2"
    for d in other_data["timeBasedDrops"]:
        d["id"] = "x" + d["id"]
    other = twitch.parse_campaign(other_data, user_id="42")
    p._campaigns = [chosen, other]

    async def fake_gql(op):
        return {"data": {"currentUser": {"dropCurrentSession": {
            "dropID": "xd1", "currentMinutesWatched": 60, "requiredMinutesWatched": 60}}}}
    p.gql = fake_gql
    ch = Channel(id="9", login="junin")
    total = asyncio.run(p.probe_progress(ch, chosen))
    assert total == 70          # progress anywhere counts, so no false "stall"
    od = other.drop("xd1")
    assert od.current_minutes == 60 and od.claimable and od.claim_ref == "42#camp2#xd1"
    asyncio.run(p.http.close())


def test_twitch_probe_reads_the_inventory_when_twitch_names_an_unknown_drop(tmp_path):
    p = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=tmp_path), Store(tmp_path))
    p.user_id = "42"
    chosen = twitch.parse_campaign(twitch_campaign(minutes=0), user_id="42")
    p._campaigns = [chosen]
    minutes, asked = [15], []

    async def fake_gql(op):
        asked.append(op["operationName"])
        if op["operationName"] == "Inventory":
            return {"data": {"currentUser": {"inventory": {
                "dropCampaignsInProgress": [twitch_campaign(minutes=minutes[0])]}}}}
        return {"data": {"currentUser": {"dropCurrentSession": {
            "dropID": "just-chatting", "currentMinutesWatched": 1030, "requiredMinutesWatched": 20}}}}
    p.gql = fake_gql

    async def go():
        ch, drop = Channel(id="9", login="junin"), chosen.drops[0]
        await p.probe_progress(ch, chosen)
        assert drop.current_minutes == 15 and not drop.claimable
        await p.probe_progress(ch, chosen)
        assert asked.count("Inventory") == 1          # not every minute
        minutes[0], p._last_inventory = 9999, 0.0
        await p.probe_progress(ch, chosen)
        assert drop.claimable and drop.claim_ref       # finished: claimed now, not at the next refresh
        await p.http.close()
    asyncio.run(go())


def test_sub_only_drops_say_so(tmp_path):
    data = twitch_campaign(minutes=0)
    data["timeBasedDrops"] = data["timeBasedDrops"][:1]
    data["timeBasedDrops"][0].update(requiredMinutesWatched=0, requiredSubs=1)
    camp = twitch.parse_campaign(data, user_id="42")
    cfg = PlatformConfig()
    assert rank_campaigns([camp], cfg) == []
    assert "sub" in inventory_rows([camp], [], cfg)[0]["skip_reason"]


def test_twitch_discovers_campaigns_when_dashboard_is_hidden(tmp_path):
    p = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=tmp_path), Store(tmp_path))
    p.user_id = "42"
    p.discovery_games = ["Rust"]
    camp = twitch_campaign(minutes=0)
    camp.pop("self"); camp.pop("allow")
    for d in camp["timeBasedDrops"]:
        d.pop("self", None)
    seen = []

    async def fake_gql(ops):
        if isinstance(ops, list):
            seen.extend(o["operationName"] for o in ops)
            return [{"data": {"channel": {"id": o["variables"]["channelID"],
                                          "viewerDropCampaigns": [camp] if o["variables"]["channelID"] == "7" else []}}}
                    for o in ops]
        name = ops["operationName"]
        seen.append(name)
        if name == "Inventory":
            return {"data": {"currentUser": {"inventory": {"dropCampaignsInProgress": [], "gameEventDrops": []}}}}
        if name == "ViewerDropsDashboard":
            return {"data": {"currentUser": {"id": "42", "dropCampaigns": None}}}
        if name == "DirectoryPage_Game":
            assert ops["variables"]["slug"] == "rust"
            return {"data": {"game": {"streams": {"edges": [
                {"node": {"broadcaster": {"id": "7", "login": "junin"}}},
                {"node": {"broadcaster": {"id": "8", "login": "nodrops"}}}]}}}}
        raise AssertionError(name)
    p.gql = fake_gql
    campaigns = asyncio.run(p.fetch_campaigns())
    assert [c.name for c in campaigns] == ["Winter Loot"]
    assert campaigns[0].channels == ["junin"] and campaigns[0].active()
    assert "DropCampaignDetails" not in seen   # gated too; don't waste calls
    asyncio.run(p.http.close())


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


class HidingPlatform(FakePlatform):
    """Has a Rust round it only admits to once a minute of it was watched."""
    def __init__(self, hidden=True):
        super().__init__()
        self.hidden, self.found = hidden, set()

    async def fetch_campaigns(self):
        return [self.camp] if self.found else []

    async def scout_channels(self, game):
        return self.channels if game == "Rust" else []

    async def scout_minutes(self, game):
        return {"camp": self.beats * 1.0} if self.hidden and self.beats else {}

    def scouted(self, campaign_id):
        self.found.add(campaign_id)

    async def heartbeat(self, channel):
        self.beats += 1
        if self.found:
            d = self.camp.drops[0]
            d.current_minutes = min(d.required_minutes, d.current_minutes + 0.25)
            d.claimable = d.current_minutes >= d.required_minutes
        return True


@pytest.mark.parametrize("hidden", [True, False])
def test_idle_farmer_scouts_for_hidden_campaigns(monkeypatch, hidden):
    import types
    import dropsfarmer.engine as engine
    monkeypatch.setattr(engine, "jitter", lambda s, spread=0.15: s)
    clock = {"v": 0.0}

    def monotonic():
        clock["v"] += 30
        return clock["v"]
    monkeypatch.setattr(engine, "time", types.SimpleNamespace(monotonic=monotonic))
    monkeypatch.setattr(engine, "SCOUT_AGAIN_HOURS", 1e6)
    fp = HidingPlatform(hidden)
    m = Farmer(fp, PlatformConfig(priority=["Apex", "Rust"], priority_only=True),
               Config(data_dir=Path("/nonexistent-dropsfarmer"), refresh_minutes=0.001, idle_minutes=0.001))

    async def go():
        task = asyncio.create_task(m.run())
        for _ in range(100):
            await asyncio.sleep(0.01)
            if fp.claims:
                break
        m.stop.set()
        await asyncio.wait_for(task, 5)
    asyncio.run(go())
    assert fp.watched_log == ["alpha"]                 # one trial, and no hopping once it's found
    assert fp.claims == (["campd"] if hidden else [])


def test_twitch_scouting_reads_the_inventory_and_opens_the_directory(tmp_path):
    p = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=tmp_path), Store(tmp_path))
    p.user_id = "42"
    camp = twitch_campaign(minutes=3)

    async def fake_gql(op):
        if op["operationName"] == "Inventory":
            return {"data": {"currentUser": {"inventory": {"dropCampaignsInProgress": [camp]}}}}
        return {"data": {"game": {"streams": {"edges": [{"node": {
            "id": "s", "viewersCount": 5, "game": {"id": "263490", "name": "Rust"},
            "broadcaster": {"id": "7", "login": "bob"}}}]}}}}
    p.gql = fake_gql

    async def go():
        assert await p.scout_channels("Rust") == []            # dashboard works: nothing is hidden
        p._discovery = True
        assert [c.login for c in await p.scout_channels("Rust")] == ["bob"]
        found = await p.scout_minutes(camp["game"].get("displayName") or camp["game"]["name"])
        assert found and all(v > 0 for v in found.values())
        c = twitch.parse_campaign(camp, user_id="42")
        c.channels, c.raw = [], {"allow": {"channels": None}}
        assert [x.login for x in await p.find_channels(c)] == ["bob"]   # open to any drops channel
        c.raw = {}
        assert await p.find_channels(c) == []
        p.scouted(c.id)
        assert [x.login for x in await p.find_channels(c)] == ["bob"]
        await p.http.close()
    asyncio.run(go())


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


async def _http(port, method, path, body=b"", headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    hdrs = {"Host": "x", "Content-Length": str(len(body)), **(headers or {})}
    head = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
    w.write(f"{method} {path} HTTP/1.1\r\n{head}\r\n".encode() + body)
    await w.drain()
    raw = (await r.read()).decode()
    w.close()
    status_line, _, rest = raw.partition("\r\n")
    return int(status_line.split()[1]), rest.split("\r\n\r\n", 1)[1]


def test_login_page_kick_token_post():
    import json as _json
    from dropsfarmer.status import Status, serve

    got = {}

    async def action(data):
        if data["token"] == "bad":
            raise ValueError("Kick rejected that token")
        got["token"] = data["token"]
        return "farmer_bob"

    async def go():
        st = Status()
        st.actions["kick_token:default"] = action
        server = await serve(st, 0, "127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        good = _json.dumps({"token": "123|abc"}).encode()
        res = {
            "page": await _http(port, "GET", "/login"),
            "nocsrf": await _http(port, "POST", "/api/login/kick", good),
            "ok": await _http(port, "POST", "/api/login/kick", good, {"X-Requested-With": "dropsfarmer"}),
            "bad": await _http(port, "POST", "/api/login/kick", b'{"token":"bad"}', {"X-Requested-With": "dropsfarmer"}),
            "twitch": await _http(port, "POST", "/api/login/twitch", good, {"X-Requested-With": "dropsfarmer"}),
        }
        server.close()
        return res

    res = asyncio.run(go())
    assert res["page"][0] == 200 and "Send Kick login" in res["page"][1]
    assert "How to log in to Twitch" in res["page"][1] and "How to log in to Kick" in res["page"][1]
    assert res["nocsrf"][0] == 403
    assert res["ok"][0] == 200 and "farmer_bob" in res["ok"][1] and got["token"] == "123|abc"
    assert res["bad"][0] == 400 and "rejected" in res["bad"][1]
    assert res["twitch"][0] == 404


def test_kick_set_token_validates(monkeypatch, tmp_path):
    from dropsfarmer.engine import LoginRequired
    cfg = Config(data_dir=tmp_path)
    p = kick.KickPlatform(PlatformConfig(), cfg, Store(tmp_path))

    async def fake_validate():
        p.username = "bob"
        return p.token.startswith("good")

    monkeypatch.setattr(p, "_validate", fake_validate)
    assert asyncio.run(p.set_token("good" + "x" * 30)) == "bob"
    assert Store(tmp_path).load("kick")["session_token"].startswith("good")
    with pytest.raises(LoginRequired):
        asyncio.run(p.set_token("nope" + "x" * 30))
    assert p.token.startswith("good")  # bad token doesn't clobber the good one
    with pytest.raises(LoginRequired):
        asyncio.run(p.set_token("short"))


def test_farmer_waits_for_login_then_relogs_after_expiry(monkeypatch):
    import dropsfarmer.engine as engine
    from dropsfarmer.engine import LoginRequired
    monkeypatch.setattr(engine, "jitter", lambda s, spread=0.15: s)

    class Flaky(FakePlatform):
        def __init__(self):
            super().__init__()
            self.has_token = False
            self.logins = 0
            self.fetches = 0

        async def login(self, interactive=True):
            if not self.has_token:
                raise LoginRequired("no token")
            self.logins += 1
            return "tester"

        async def fetch_campaigns(self):
            self.fetches += 1
            if self.fetches == 1:
                self.has_token = False
                raise LoginRequired("token expired")
            return []

    fp = Flaky()
    cfg = Config(data_dir=Path("/nonexistent-dropsfarmer"), idle_minutes=0.001)
    f = engine.Farmer(fp, PlatformConfig(), cfg)

    async def go():
        task = asyncio.create_task(f.run())
        await asyncio.sleep(0.05)
        assert fp.logins == 0          # stuck waiting for a login, not spinning
        fp.has_token = True
        f.wake.set()                   # the login page hands over a token
        await asyncio.sleep(0.05)
        assert fp.fetches >= 1         # logged in and fetched; that fetch said "expired"
        fp.has_token = True
        f.wake.set()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if fp.logins >= 2 and fp.fetches >= 2:
                break
        f.stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(go())
    assert fp.logins >= 2 and fp.fetches >= 2


def test_twitch_uses_a_device_code_capable_client():
    p = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=Path("/nonexistent-dropsfarmer")),
                              Store(Path("/nonexistent-dropsfarmer")))
    h = p._auth_headers()
    # The Android app id answers "invalid client" to the device-code login, so it must not be used
    assert h["Client-Id"] == "ue6666qo983tsx6so1t0vnawi233wa"
    assert h["Origin"] == "https://android.tv.twitch.tv"
    with pytest.raises(ValueError):
        twitch.TwitchPlatform(PlatformConfig(extra={"client": "android"}),
                              Config(data_dir=Path("/nonexistent-dropsfarmer")), Store(Path("/nonexistent-dropsfarmer")))


def test_twitch_drops_token_from_other_client(monkeypatch):
    p = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=Path("/nonexistent-dropsfarmer")),
                              Store(Path("/nonexistent-dropsfarmer")))
    p.access_token = "tok"

    class R:
        status_code = 200
        text = '{"client_id": "kd1unb4b3q4t58fwlpcbzcbnm76a8fp", "user_id": "1", "login": "x"}'
        url = "u"

    async def fake_request(*a, **k):
        return R()

    monkeypatch.setattr(p.http, "request", fake_request)
    assert asyncio.run(p._validate()) is False and p.access_token == ""


def test_accounts_config_inherit_and_override(tmp_path):
    from dropsfarmer.cli import make_platforms
    from dropsfarmer.config import mask_proxy
    cfgfile = tmp_path / "c.toml"
    cfgfile.write_text('''
[general]
data_dir = "d"
proxy = "http://office:3128"
[twitch]
priority = ["Rust"]
[[twitch.accounts]]
name = "main"
[[twitch.accounts]]
name = "alt"
priority = ["Apex"]
proxy = "http://user:secret@vpn-main:8888"
[[twitch.accounts]]
name = "off"
enabled = false
[kick]
enabled = true
''')
    cfg = load_config(cfgfile)
    tw = cfg.accounts_for("twitch")
    assert [a.account for a in tw] == ["main", "alt"]
    assert tw[0].priority == ["Rust"] and tw[1].priority == ["Apex"]
    assert [a.account for a in cfg.accounts_for("kick")] == ["default"]
    ps = make_platforms(cfg, None)
    assert [p.key for p in ps] == ["twitch:main", "twitch:alt", "kick"]
    assert [p.store_key for p in ps] == ["twitch-main", "twitch-alt", "kick"]
    assert ps[0].proxy == "http://office:3128" and ps[1].proxy.endswith("@vpn-main:8888")
    assert mask_proxy(ps[1].proxy) == "http://***@vpn-main:8888"
    only_alt = make_platforms(cfg, "twitch", "alt")
    assert [p.key for p in only_alt] == ["twitch:alt"]


def test_accounts_config_rejects_bad_names(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[[kick.accounts]]\nname = "Bad Name!"\n')
    with pytest.raises(ValueError):
        load_config(f)
    f.write_text('[[kick.accounts]]\nname = "a"\n[[kick.accounts]]\nname = "a"\n')
    with pytest.raises(ValueError):
        load_config(f)


def test_login_post_routes_to_the_right_account():
    from dropsfarmer.status import Status, serve
    seen = []

    def mk(name):
        async def action(data):
            seen.append((name, data["token"]))
            return name
        return action

    async def go():
        st = Status()
        st.actions["kick_token:default"] = mk("default")
        st.actions["kick_token:alt"] = mk("alt")
        server = await serve(st, 0, "127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        h = {"X-Requested-With": "dropsfarmer"}
        a = await _http(port, "POST", "/api/login/kick/alt", b'{"token":"t1"}', h)
        b = await _http(port, "POST", "/api/login/kick", b'{"token":"t2"}', h)
        c = await _http(port, "POST", "/api/login/kick/nobody", b'{"token":"t3"}', h)
        server.close()
        return a, b, c

    a, b, c = asyncio.run(go())
    assert a[0] == 200 and b[0] == 200 and c[0] == 404
    assert seen == [("alt", "t1"), ("default", "t2")]


# ------------------------------------------------------------------ games page + inventory

def test_game_names_match_ignoring_case_and_punctuation():
    cfg = PlatformConfig(priority=["The Finals"], exclude=["call of duty warzone"])
    assert cfg.game_rank("THE FINALS") == 0
    assert not cfg.wants_game("Call of Duty: Warzone")


def test_game_settings_override_config_and_reset(tmp_path):
    from dropsfarmer.games import GameSettings
    gs = GameSettings(Store(tmp_path))
    base = PlatformConfig(priority=["Rust"], exclude=["Apex Legends"])
    assert gs.apply("twitch", base) is base   # nothing saved: config.toml rules
    gs.update("twitch", {"mode": "only", "priority": ["Marvel Rivals", "marvel rivals", " Rust "],
                         "exclude": ["Rust", "Fortnite"]})
    cfg = GameSettings(Store(tmp_path)).apply("twitch", base)   # survives a restart
    assert cfg.priority == ["Marvel Rivals", "Rust"] and cfg.priority_only
    assert cfg.exclude == ["Fortnite"]          # a game can't be both picked and blocked
    assert gs.apply("kick", base) is base       # per platform
    assert gs.update("twitch", {"mode": "only", "priority": []})["priority"] == []   # = farm nothing
    with pytest.raises(ValueError):
        gs.update("youtube", {"mode": "all"})
    gs.update("twitch", {"reset": True})
    assert gs.apply("twitch", base) is base


def test_inventory_rows_explain_why_campaigns_are_skipped():
    from dropsfarmer.engine import inventory_rows
    cs = [mk_campaign("a", "Rust", 5), mk_campaign("b", "Apex", 5), mk_campaign("u", "Rust", 9, linked=False),
          mk_campaign("done", "Rust", 3, remaining=0)]
    cfg = PlatformConfig(priority=["Rust"], priority_only=True)
    rows = inventory_rows(cs, rank_campaigns(cs, cfg), cfg)
    by = {r["id"]: r for r in rows}
    assert rows[0]["id"] == "a" and by["a"]["rank"] == 0
    assert by["b"]["skip_reason"] == "game not picked"
    assert by["u"]["skip_reason"] == "account not linked"
    assert by["done"]["skip_reason"] == "nothing left to earn"
    assert by["a"]["drops"][0]["required"] == 60


def test_games_api_and_save(tmp_path):
    import json as _json
    from dropsfarmer.games import GameSettings
    from dropsfarmer.status import Status, serve

    async def go():
        st = Status()
        st.games = GameSettings(Store(tmp_path))
        st.config_games["twitch"] = {"mode": "all", "priority": ["Rust"], "exclude": []}
        st.set("twitch", platform="twitch", account_name="default", inventory=[
            {"id": "1", "game": "Marvel Rivals", "state": "active", "linked": False, "link_url": "https://x", "image": ""},
            {"id": "2", "game": "Marvel Rivals", "state": "upcoming", "linked": True, "image": ""}])
        calls = []
        st.on_reselect.append(lambda: calls.append(1))
        server = await serve(st, 0, "127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        out = {"api": await _http(port, "GET", "/api/games"), "page": await _http(port, "GET", "/games"),
               "inv": await _http(port, "GET", "/inventory")}
        body = _json.dumps({"mode": "only", "priority": ["Marvel Rivals"]}).encode()
        out["nocsrf"] = await _http(port, "POST", "/api/games/twitch", body)
        out["save"] = await _http(port, "POST", "/api/games/twitch", body, {"X-Requested-With": "dropsfarmer"})
        out["bad"] = await _http(port, "POST", "/api/games/twitch", b'{"mode":"weird"}', {"X-Requested-With": "dropsfarmer"})
        out["refresh"] = await _http(port, "POST", "/api/refresh", b"", {"X-Requested-With": "dropsfarmer"})
        out["after"] = await _http(port, "GET", "/api/games")
        server.close()
        return out, calls

    out, calls = asyncio.run(go())
    api = _json.loads(out["api"][1])
    assert set(api) == {"twitch"}   # kick isn't running here
    games = api["twitch"]["games"]
    assert games[0] == {"name": "Marvel Rivals", "image": "", "active": 1, "upcoming": 1, "unlinked": True,
                        "link_url": "https://x", "live": True}
    assert any(g["name"] == "Rust" and not g["live"] for g in games)
    assert any(g["name"] == "EVE Online" for g in games) and any(g["name"] == "World of Warships" for g in games)
    assert not any(g["name"] == "Marvel Rivals" and not g["live"] for g in games)   # no duplicate
    assert api["twitch"]["settings"]["priority"] == ["Rust"] and not api["twitch"]["saved"]
    assert out["page"][0] == 200 and "Game Library" in out["page"][1] and out["inv"][0] == 200
    assert out["nocsrf"][0] == 403 and out["save"][0] == 200 and out["bad"][0] == 400
    assert out["refresh"][0] == 200 and len(calls) == 2
    after = _json.loads(out["after"][1])["twitch"]
    assert after["saved"] and after["settings"]["mode"] == "only"


def test_new_game_picks_interrupt_the_current_watch(monkeypatch):
    import dropsfarmer.engine as engine
    monkeypatch.setattr(engine, "jitter", lambda s, spread=0.15: s)
    fp = FakePlatform()
    fp.camp.drops[0].current_minutes = 0   # far from done, so only a reselect ends the watch
    farmer = Farmer(fp, PlatformConfig(), Config(refresh_minutes=60))

    async def go():
        task = asyncio.ensure_future(farmer.watch(fp.camp, fp.channels[0]))
        await asyncio.sleep(0.05)
        farmer.request_reselect()
        await asyncio.wait_for(task, 1)

    asyncio.run(go())


def test_docker_config_farms_nothing_until_games_are_picked(monkeypatch):
    import dropsfarmer.engine as engine
    monkeypatch.delenv("DROPSFARMER_DATA_DIR", raising=False)
    cfg = load_config(Path(__file__).parent.parent / "deploy" / "config.docker.toml")
    assert cfg.twitch.priority_only and not cfg.twitch.priority
    assert rank_campaigns([mk_campaign("a", "Rust", 5)], cfg.twitch) == []

    fp = FakePlatform()
    seen = {}

    class St:
        def set(self, key, **f):
            seen.update(f)
    farmer = Farmer(fp, PlatformConfig(priority_only=True), Config(idle_minutes=0.001), status=St())
    asyncio.run(farmer._cycle())
    assert "no games picked" in seen["state"] and fp.watching is None


# ------------------------------------------------------------------ alerts, free games, steam, skips

class FakeHttp:
    """Answers by URL; records what was sent."""

    def __init__(self, answers=None, fail=None):
        self.answers, self.fail, self.sent = answers or {}, fail, []

    async def request(self, method, url, **kw):
        self.sent.append((method, url, kw))
        if self.fail:
            raise self.fail

    async def get_json(self, url, **kw):
        self.sent.append(("GET", url, kw))
        return next(v for k, v in self.answers.items() if k in url)


HOOK = "https://discord.com/api/webhooks/123/s3cret"


def test_alerts_never_leak_secrets_and_keep_blank_ones(tmp_path):
    from dropsfarmer.alerts import Alerts
    a = Alerts(Store(tmp_path), FakeHttp())
    a.update("discord", {"webhook": HOOK})
    a.update("push", {"topic": "my-topic", "token": "tk_abc"})
    a.update("email", {"to": "a@b.co", "host": "smtp.x", "port": "465", "user": "a@b.co", "password": "hunter2"})
    text = repr(a.public())
    assert not any(x in text for x in ("s3cret", "tk_abc", "hunter2"))
    a.update("push", {"topic": "other", "token": ""})
    assert a.data["push"]["token"] == "tk_abc"
    a.update("push", {"topic": "other", "server": "https://elsewhere.example", "token": ""})
    assert a.data["push"]["token"] == ""      # a saved token never follows you to a new server
    for bad in ({"webhook": "https://evil.example/api/webhooks/1/x"}, {"webhook": "http://discord.com/api/webhooks/1/x"}):
        with pytest.raises(ValueError):
            a.update("discord", bad)
    assert Alerts(Store(tmp_path), FakeHttp()).data["discord"]["webhook"] == HOOK
    a.update("discord", {"forget": True})     # forgotten beats config.toml
    assert not Alerts(Store(tmp_path), FakeHttp(), HOOK).public()["discord"]["enabled"]


def test_alerts_send_to_enabled_channels_only_and_hide_the_webhook_on_failure(tmp_path):
    from dropsfarmer.alerts import Alert, AlertError, Alerts
    from dropsfarmer.http import HttpError

    async def go():
        http = FakeHttp()
        a = Alerts(Store(tmp_path), http, HOOK)
        a.update("push", {"topic": "t1"})
        a.update("push", {"enabled": False})
        a.notify(Alert("claimed", "Claimed: Hat", "Rust", "https://x"))
        a.notify(Alert("free_games", "off by default", ""))
        await a.flush()
        assert [u for _, u, _ in http.sent] == [HOOK]
        assert http.sent[0][2]["json"]["allowed_mentions"] == {"parse": []}
        http.fail = HttpError(404, HOOK)
        with pytest.raises(AlertError) as e:
            await a.test("discord")
        assert "404" in str(e.value) and "s3cret" not in str(e.value) + repr(a.public())
    asyncio.run(go())


def test_new_campaign_alert_first_look_is_silent(tmp_path):
    class Rec:
        def __init__(self):
            self.got = []

        def notify(self, alert):
            self.got.append(alert)

    fp, rec, store = FakePlatform(), Rec(), Store(tmp_path)
    f = Farmer(fp, PlatformConfig(priority=["Rust"]), Config(), rec, seen=store)
    camps = [mk_campaign("a", "Rust", 5)]

    async def fetch():
        return camps
    fp.fetch_campaigns = fetch
    asyncio.run(f.refresh())
    assert rec.got == []
    camps += [mk_campaign("b", "Rust", 5), mk_campaign("c", "Fortnite", 5)]
    asyncio.run(f.refresh())
    asyncio.run(f.refresh())
    assert [(a.event, a.title) for a in rec.got] == [("new_campaign", "New Fake drop: Rust")]   # once, picked games only


def test_skipped_campaigns_are_not_farmed(tmp_path):
    from dropsfarmer.games import Skips
    skips = Skips(Store(tmp_path))
    f = Farmer(FakePlatform(), PlatformConfig(), Config(), skips=skips)
    f.campaigns = [mk_campaign("a", "Rust", 5), mk_campaign("b", "Rust", 9)]
    skips.set("a", "camp a")
    assert [c.id for c in f._ranked(f.cfg)] == ["b"]
    assert Skips(Store(tmp_path)).ids() == {"a"}
    skips.set("a", on=False)
    assert [c.id for c in f._ranked(f.cfg)] == ["a", "b"]


def test_claim_history_survives_a_restart(tmp_path):
    from dropsfarmer.status import Status
    Status(Store(tmp_path)).claimed("twitch", "Hat", "Camp", "Rust", "https://img")
    s = Status(Store(tmp_path)).snapshot()
    assert s["claim_count"] == 1 and s["claims"][0]["image"] == "https://img"


EPIC = {"data": {"Catalog": {"searchStore": {"elements": [
    {"id": "1", "title": "Alien: Isolation", "productSlug": "alien-isolation", "keyImages": [{"type": "OfferImageWide", "url": "https://i"}],
     "price": {"totalPrice": {"fmtPrice": {"originalPrice": "$39.99"}}},
     "promotions": {"promotionalOffers": [{"promotionalOffers": [{"startDate": "2020-01-01T00:00:00Z", "endDate": "2999-01-01T00:00:00Z", "discountSetting": {"discountPercentage": 0}}]}]}},
    {"id": "2", "title": "Mystery Game", "productSlug": "[]",
     "promotions": {"promotionalOffers": [], "upcomingPromotionalOffers": [{"promotionalOffers": [{"startDate": "2998-01-01T00:00:00Z", "endDate": "2999-01-01T00:00:00Z", "discountSetting": {"discountPercentage": 0}}]}]}},
    {"id": "3", "title": "Merely 40% off", "promotions": {"promotionalOffers": [{"promotionalOffers": [{"discountSetting": {"discountPercentage": 60}}]}]}},
    {"id": "4", "title": "No promo", "promotions": None}]}}}}
GP = [{"id": 609, "title": "Alien: Isolation (Epic Games) Giveaway", "type": "Game", "platforms": "PC, Epic Games Store", "end_date": "2999-01-01 23:59:00"},
      {"id": 7, "title": "Maze Burrow (itch.io) Giveaway", "type": "Game", "worth": "$2.99", "platforms": "PC, Itch.io, DRM-Free", "end_date": "N/A",
       "open_giveaway_url": "javascript:alert(1)"},
      {"id": 8, "title": "Some Skin Key Giveaway", "type": "DLC", "platforms": "PC, Steam", "worth": "N/A"}]


def test_free_games_merge_and_alert_only_for_new_ones(tmp_path):
    from dropsfarmer.extras import FreeGames

    class Rec:
        got = []

        def notify(self, alert):
            self.got.append(alert)
    http = FakeHttp({"epicgames": EPIC, "gamerpower": list(GP)})
    fg = FreeGames(Store(tmp_path), http, Rec())
    asyncio.run(fg.refresh())
    items = {g["title"]: g for g in fg.public()["items"]}
    assert set(items) == {"Alien: Isolation", "Mystery Game", "Maze Burrow", "Some Skin Key"}
    assert items["Alien: Isolation"]["url"].endswith("/p/alien-isolation") and items["Mystery Game"]["upcoming"]
    assert items["Maze Burrow"]["url"] == "" and items["Maze Burrow"]["ends"] == ""
    assert items["Some Skin Key"]["kind"] == "loot" and Rec.got == []
    http.answers["gamerpower"].append({"id": 9, "title": "New One (Steam) Giveaway", "type": "Game", "platforms": "PC, Steam"})
    asyncio.run(fg.refresh())
    asyncio.run(fg.refresh())
    assert len(Rec.got) == 1 and "New One" in Rec.got[0].text
    http.answers["gamerpower"] = {"status": 0}   # what it says when there's nothing
    http.answers["epicgames"] = None
    asyncio.run(fg.refresh())
    assert fg.public()["items"] == [] and not fg.errors


def test_steam_matches_drop_games(tmp_path):
    from dropsfarmer.extras import Steam
    http = FakeHttp({
        "GetOwnedGames": {"response": {"games": [{"appid": 730, "name": "Counter-Strike 2"}, {"appid": 1, "name": "Solitaire"}]}},
        "GetWishlist": {"response": {"items": [{"appid": 252490}]}},
        "GetItems": {"response": {"store_items": [{"appid": 252490, "name": "Rust®"}, {"success": 42}]}}})
    st = Steam(Store(tmp_path), http)
    platforms = {"twitch": {"games": [{"name": "Rust", "active": 2, "upcoming": 0}, {"name": "Counter-Strike", "active": 0, "upcoming": 0}]}}
    asyncio.run(st.connect("https://steamcommunity.com/profiles/76561197960287930/", "A" * 32))
    pub = st.public(platforms)
    assert [(m["name"], m["where"]) for m in pub["matches"]] == [("Rust®", "wishlist"), ("Counter-Strike 2", "library")]
    assert pub["has_key"] and "A" * 32 not in repr(pub)
    for bad in ("", "../../etc", "https://evil.example/id/x"):
        with pytest.raises(ValueError):
            asyncio.run(st.connect(bad))
    st.disconnect()
    assert Steam(Store(tmp_path), http).data == {}


def test_every_page_and_api_answers(tmp_path):
    import json as _json
    from dropsfarmer.alerts import Alerts
    from dropsfarmer.engine import inventory_rows
    from dropsfarmer.extras import FreeGames, Steam
    from dropsfarmer.games import GameSettings, Skips
    from dropsfarmer.status import PAGES, Status, serve
    from dropsfarmer.webapi import build_api
    store, http = Store(tmp_path), FakeHttp()

    async def go():
        st = Status(store)
        st.games, st.alerts, st.free = GameSettings(store), Alerts(store, http), FreeGames(store, http)
        st.api = build_api(st, st.alerts, st.free, Steam(store, http), Skips(store))
        c = mk_campaign("camp1", "<script>evil", 30)
        c.image = 'https://x/"onerror="alert(1)'
        c.link_url, c.linked = "javascript:alert(1)", False
        cfg = PlatformConfig()
        st.set("twitch", platform="twitch", account_name="default", account="bob", state="watching",
               inventory=inventory_rows([c], [], cfg))
        server = await serve(st, 0, "127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        h = {"X-Requested-With": "dropsfarmer"}
        for path in ("/", *PAGES, *(p for m, p in st.api if m == "GET")):
            code, body = await _http(port, "GET", path)
            assert code == 200, path
            if path == "/":
                assert "&lt;script&gt;evil" in body and "<script>evil" not in body
                assert "javascript:" not in body and '"onerror="' not in body
        assert (await _http(port, "POST", "/api/skip", b'{"id":"camp1"}'))[0] == 403
        assert (await _http(port, "POST", "/api/skip", b'{"id":"camp1"}', h))[0] == 200
        assert st.platforms["twitch"]["inventory"][0]["skipped"]
        assert (await _http(port, "POST", "/api/skip", b'[]', h))[0] == 400
        assert (await _http(port, "POST", "/api/alerts/discord", b'{"webhook":"nope"}', h))[0] == 400
        assert (await _http(port, "POST", "/api/alerts/discord", _json.dumps({"webhook": HOOK}).encode(), h))[0] == 200
        assert (await _http(port, "POST", "/api/alerts/discord/test", b"", h))[0] == 200
        assert "s3cret" not in (await _http(port, "GET", "/api/alerts"))[1]
        assert (await _http(port, "POST", "/games", b"", h))[0] == 405
        server.close()
    asyncio.run(go())


def test_twitch_minute_watched_payload():
    import base64, json as _json
    ch = Channel(id="9", login="junin", game_id="263490", game_name="Rust", stream_id="555")
    ev = _json.loads(base64.b64decode(twitch.minute_watched_payload(ch, "42")))[0]
    assert ev["event"] == "minute-watched"
    p = ev["properties"]
    assert (p["broadcast_id"], p["channel_id"], p["channel"], p["user_id"], p["game_id"]) == \
        ("555", "9", "junin", "42", "263490")
    assert twitch.SPADE_RE.search('x "spade_url":"https://video-edge-1.abc.ttvnw.net/v1/segment?x=1" y').group(1) \
        == "https://video-edge-1.abc.ttvnw.net/v1/segment?x=1"


# ------------------------------------------------------------------ added accounts + VPN page
def _crew(tmp_path, config=None):
    from dropsfarmer.accounts import AccountBook, Crew
    from dropsfarmer.config import Config, Store
    from dropsfarmer.engine import Farmer
    from dropsfarmer.games import GameSettings
    from dropsfarmer.status import Status
    config, store, st = config or Config(data_dir=tmp_path), Store(tmp_path), Status()
    games = GameSettings(store)

    def platform(name, cfg):
        p = FakePlatform()
        p.name, p.account, p.closed, p.forgot = name, cfg.account, False, False

        async def close():
            p.closed = True
        p.close, p.logout = close, lambda: setattr(p, "forgot", True)
        return p
    return Crew(st, AccountBook(store, config), platform,
                lambda p, cfg: Farmer(p, cfg, config, status=st, games=games), lambda f: None), st


def test_accounts_join_and_leave_while_farming(tmp_path):
    async def go():
        crew, st = _crew(tmp_path)
        cfg = crew.book.config.twitch
        main = crew.make_farmer(crew.make_platform("twitch", cfg), cfg)
        crew.enlist(main)
        crew.start(main)
        runner = asyncio.ensure_future(crew.run())
        assert await crew.add("twitch", " EVE 2! ", ["EVE Online", "eve online"]) == "eve-2"
        assert await crew.add("twitch", "", []) == "account-2"
        assert await crew.add("twitch", "", []) == "account-3"
        await asyncio.sleep(0.05)
        alt = crew.farmers["twitch:eve-2"]
        assert st.platforms["twitch:eve-2"]["account"] == "tester" and st.platforms["twitch:eve-2"]["added"]
        assert alt.pcfg().priority == ["EVE Online"] and alt.pcfg().priority_only
        assert "EVE Online" in st.tracked() and main.pcfg().priority == []
        await crew.set_games("twitch", "eve-2", [])
        assert alt.pcfg().priority_only is False
        for bad in (("twitch", "eve-2"), ("twitch", "default"), ("youtube", "a")):
            with pytest.raises(ValueError):
                await crew.add(*bad, [])
        with pytest.raises(ValueError):
            await crew.remove("twitch", "default")
        await crew.remove("twitch", "eve-2")
        assert alt.p.closed and alt.p.forgot and "twitch:eve-2" not in st.platforms
        assert not main.p.closed and not runner.done()
        crew.stop()
        await asyncio.wait_for(runner, 5)
        assert main.p.closed
    asyncio.run(go())


def test_added_accounts_survive_a_restart_and_never_inherit_logins(tmp_path):
    from dropsfarmer.accounts import AccountBook
    from dropsfarmer.cli import make_platforms
    from dropsfarmer.config import Config, Store
    cfg = Config(data_dir=tmp_path, kick=PlatformConfig(extra={"session_token": "main-secret-token", "x": 1}))
    AccountBook(Store(tmp_path), cfg).add("kick", "rust-2", ["Rust"])
    main, alt = make_platforms(cfg, "kick")
    assert (main.key, alt.key, alt.store_key) == ("kick", "kick:rust-2", "kick-rust-2")
    assert main.token == "main-secret-token" and alt.token == ""
    # a platform that's switched off for a while keeps its saved accounts
    off = Config(data_dir=tmp_path, kick=PlatformConfig(enabled=False))
    AccountBook(Store(tmp_path), off).add("twitch", "eve-2", [])
    assert [a.account for a in AccountBook(Store(tmp_path), cfg).cfgs("kick")] == ["rust-2"]
    with pytest.raises(ValueError):
        AccountBook(Store(tmp_path), off).add("kick", "more", [])


def test_vpn_check_and_guide(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from dropsfarmer.vpn import PROVIDERS, PROXY, Vpn
    exits = {PROXY: "ip=9.9.9.9\nloc=CA\n", None: "ip=1.1.1.1\nloc=CA\n"}

    class Net:
        def __init__(self, proxy=None, timeout=0):
            self.proxy = proxy

        async def request(self, *a, **k):
            if exits[self.proxy] is None:
                raise OSError("proxy down")
            return SimpleNamespace(text=exits[self.proxy])

        async def close(self):
            pass
    assert "9.9.9.9 (CA)" in asyncio.run(Vpn(PROXY, Net).check())
    exits[None] = exits[PROXY]
    with pytest.raises(ValueError, match="normal address"):
        asyncio.run(Vpn(PROXY, Net).check())
    exits[PROXY] = None
    with pytest.raises(ValueError, match="nothing is farming"):
        asyncio.run(Vpn(PROXY, Net).check())
    with pytest.raises(ValueError, match="isn't switched on"):
        asyncio.run(Vpn("", Net).check())
    assert "secret" not in str(Vpn("http://u:secret@h:1").public())
    assert len({p["id"] for p in PROVIDERS}) == len(PROVIDERS) and PROVIDERS[0]["id"] == "nordvpn"
    for p in PROVIDERS:
        assert all(re.fullmatch(r"(# )?[A-Z_]+='[^']+'.*", line) for line in p["env"].splitlines())
    monkeypatch.setenv("DROPSFARMER_PROXY", PROXY)
    f = tmp_path / "c.toml"
    f.write_text("")
    assert load_config(f).proxy == PROXY


# ------------------------------------------------------------------ farming order + turns
def test_soonest_order_puts_finishable_campaigns_first():
    late, soon = mk_campaign("late", "Rust", 48), mk_campaign("soon", "EVE Online", 5)
    partial = mk_campaign("partial", "Apex", 2)   # first drop fits (30m), the chained one doesn't
    partial.drops.append(Drop(id="p2", name="Big", required_minutes=100, preconditions=[partial.drops[0].id]))
    hopeless = mk_campaign("hopeless", "Apex", 0.25)
    cs = [late, partial, hopeless, soon]
    assert not partial.finishable() and soon.finishable()
    picks = ["Rust", "EVE Online", "Apex"]
    assert [c.id for c in rank_campaigns(cs, PlatformConfig(priority=picks))] == ["late", "soon", "partial"]
    assert [c.id for c in rank_campaigns(cs, PlatformConfig(priority=picks, order="soonest"))] == ["soon", "late", "partial"]
    with pytest.raises(ValueError):
        PlatformConfig(order="random")


def test_order_and_turns_are_saved_and_kept(tmp_path):
    from dropsfarmer.games import GameSettings
    g = GameSettings(Store(tmp_path))
    g.update("twitch", {"mode": "only", "priority": ["Rust"], "order": "soonest", "take_turns": True})
    g.update("twitch", {"mode": "only", "priority": ["Rust", "EVE Online"]})   # e.g. from the Steam page
    cfg = GameSettings(Store(tmp_path)).apply("twitch", PlatformConfig(own_games=["EVE Online"]))
    assert (cfg.order, cfg.take_turns, cfg.priority) == ("soonest", True, ["EVE Online"])
    for bad in ({"order": "x"}, {"take_turns": "yes"}):
        with pytest.raises(ValueError):
            g.update("twitch", bad)


def test_accounts_take_turns_per_game():
    from dropsfarmer.games import Turns

    async def go(on):
        turns, log = Turns(), []

        def mk(name, camps):
            p = FakePlatform()
            p.name, p.account = "twitch", name

            async def fetch():
                return camps
            p.fetch_campaigns = fetch
            f = Farmer(p, PlatformConfig(take_turns=on), Config(), turns=turns)

            async def watch(campaign, channel):
                log.append((name, campaign.game_name))
            async def nap(seconds):
                log.append((name, "nap"))
            f.watch, f._nap = watch, nap
            return f
        rust = mk_campaign("r1", "Rust", 24)
        a = mk("a", [rust])
        b = mk("b", [mk_campaign("r2", "Rust", 24), mk_campaign("e", "EVE Online", 48)])
        c = mk("c", [mk_campaign("r3", "Rust", 24)])
        for f in (a, b, c, a):
            await f._cycle()
        rust.drops[0].claimed = True     # a is done with Rust...
        for f in (a, c, b):              # ...so c, the next one to look, gets it
            await f._cycle()
        a._release(), c._release()       # c gets logged out: b mustn't wait for a ghost
        await b._cycle()
        return log
    assert asyncio.run(go(True)) == [("a", "Rust"), ("b", "EVE Online"), ("c", "nap"), ("a", "Rust"), ("a", "nap"),
                                     ("c", "Rust"), ("b", "EVE Online"), ("b", "Rust")]
    assert asyncio.run(go(False))[:3] == [("a", "Rust"), ("b", "Rust"), ("c", "Rust")]


def test_disconnect_deletes_the_login_and_waits_for_a_new_one(tmp_path):
    from dropsfarmer.engine import LoginRequired

    async def go():
        crew, st = _crew(tmp_path)
        cfg = crew.book.config.kick
        p = crew.make_platform("kick", cfg)
        alerts, state = [], {"in": True}

        async def login(interactive=True):
            if not state["in"]:
                raise LoginRequired("log in please")
            return "erebus"

        async def forget():
            state["in"] = False
        p.login, p.forget = login, forget
        f = crew.make_farmer(p, cfg)
        f._alert = lambda *a, **k: alerts.append(a)
        crew.enlist(f)
        crew.start(f)
        runner = asyncio.ensure_future(crew.run())
        await asyncio.sleep(0.1)
        assert st.platforms["kick"]["account"] == "erebus"
        assert await crew.disconnect("kick", "default")
        await asyncio.sleep(0.05)
        now_ = st.platforms["kick"]
        assert (now_["account"], now_["state"], now_["watching"], now_["inventory"]) == ("", "needs login", None, [])
        assert p.watching is None and alerts == []     # no "you've been logged out!" alert for your own click
        with pytest.raises(ValueError):
            await crew.disconnect("kick", "default")
        state["in"] = True
        f.wake.set()
        await asyncio.sleep(0.05)
        assert st.platforms["kick"]["account"] == "erebus"
        crew.stop()
        await asyncio.wait_for(runner, 5)
    asyncio.run(go())


def test_forget_clears_saved_logins(tmp_path):
    store, calls = Store(tmp_path), []
    store.save("twitch", {"access_token": "tok", "user_id": "1", "login": "bob"})
    store.save("kick", {"session_token": "k" * 30, "username": "bob"})
    t = twitch.TwitchPlatform(PlatformConfig(), Config(data_dir=tmp_path), store)
    k = kick.KickPlatform(PlatformConfig(), Config(data_dir=tmp_path), store)

    async def request(method, url, **kw):
        calls.append((url, kw["data"]["token"]))
        raise OSError("offline")     # the login must be gone here even if Twitch can't be told
    t.http.request = request

    async def go():
        await t.forget()
        await k.forget()
    asyncio.run(go())
    assert calls == [("https://id.twitch.tv/oauth2/revoke", "tok")]
    assert (t.access_token, t.login_name, k.token, k.username) == ("", "", "", "")
    assert store.load("twitch") == {} and store.load("kick") == {}
