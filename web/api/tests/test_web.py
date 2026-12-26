"""Tests for the web adapter: the rules of play time, the API, and that the page sees what T2 shows - no more, no less.

Run from the repository root:  python -m pytest web/api/tests -q
"""
from __future__ import annotations

import base64
import gzip
import json
import random

import pytest

from starbour import paths
from starbour.config import load_config
from starbour.engine.server import Engine
from starbour.terminals import palette as P
from starbour.terminals import render_grid as RG

from starbour_web import handler as H
from starbour_web import quota as Q
from starbour_web import viewmodel as V
from starbour_web.game import WebGame
from starbour_web.store import MemoryStore

CFG = load_config(paths.config_path())
OWNER = "owner@example.com"
PLAYER = "player@example.com"
pytestmark = pytest.mark.timeout(90)      # every request rebuilds a universe, about a second apiece (two on a CI machine)


def claims(email: str, verified: bool = True) -> dict:
    return {"email": email, "email_verified": "true" if verified else "false"}


@pytest.fixture()
def app() -> H.App:
    return H.App(CFG, MemoryStore(), Q.MemoryQuota(), {OWNER})


# ---------------------------------------------------------------- play time rules
def test_first_ping_is_free_then_gaps_count_up_to_the_cap():
    assert Q.credit(None, 1000.0) == 0
    assert Q.credit(1000.0, 1060.0) == 60
    assert Q.credit(1000.0, 1000.0 + 3600) == Q.CREDIT_CAP_S
    assert Q.credit(1000.0, 990.0) == 0


def test_allowance_is_five_hours_a_calendar_month_in_utc():
    q = Q.MemoryQuota()
    t = 1_764_547_200.0            # 2025-12-01T00:00:00Z
    u = q.ping("u1", False, t)
    assert (u.month, u.used_s, u.remaining_s) == ("2025-12", 0, 5 * 3600)
    for i in range(1, 6):
        u = q.ping("u1", False, t + 60 * i)
    assert u.used_s == 300
    assert Q.month_of(t - 1) == "2025-11"
    assert Q.resets_at(t + 10) == "2026-01-01T00:00:00Z"
    assert Q.resets_at(1_798_675_200.0) == "2027-01-01T00:00:00Z"   # 2026-12-31 crosses the year


def test_exhausted_and_unlimited():
    assert Q.Usage("2026-12", 5 * 3600, False, 0).exhausted
    assert not Q.Usage("2026-12", 5 * 3600 - 1, False, 0).exhausted
    u = Q.Usage("2026-12", 10**7, True, 0)
    assert not u.exhausted and u.remaining_s is None and u.limit_s is None


# ---------------------------------------------------------------- the API
def test_an_unconfirmed_email_cannot_play(app):
    with pytest.raises(H.ApiError) as e:
        app.handle("GET", "/api/me", claims(PLAYER, verified=False), {})
    assert e.value.status == 403


def test_me_new_command_end_load(app):
    me = app.handle("GET", "/api/me", claims(PLAYER), {})
    assert me["owner"] is False and me["has_game"] is False and me["quota"]["remaining_s"] == 5 * 3600
    assert app.handle("POST", "/api/game", claims(PLAYER), {"action": "load"})["game"] is None
    new = app.handle("POST", "/api/game", claims(PLAYER), {"action": "new", "seed": 4242})
    assert new["game"]["turn"] == 0 and new["game"]["seed"] == 4242
    out = app.handle("POST", "/api/game", claims(PLAYER), {"action": "command", "line": "move +1 +0"})
    assert out["result"]["replies"][0]["kind"] == "ok"
    assert out["game"]["hud"]["ship"]["orders_queued"] == 1          # queued orders survive between requests
    out = app.handle("POST", "/api/game", claims(PLAYER), {"action": "command", "line": "end"})
    assert out["result"]["turn"]["turn_no"] == 1 and out["game"]["turn"] == 1
    loaded = app.handle("POST", "/api/game", claims(PLAYER), {"action": "load"})["game"]
    assert loaded["turn"] == 1 and loaded["hud"] == out["game"]["hud"]


def test_the_same_seed_and_orders_give_the_same_game_as_the_engine(app):
    """D-67: one request at a time must not change the game - compare with the engine run in one go."""
    app.handle("POST", "/api/game", claims(PLAYER), {"action": "new", "seed": 777})
    lines = ["move +2 +1", "end", "scan", "end", "move -1 +0", "end"]
    for line in lines:
        app.handle("POST", "/api/game", claims(PLAYER), {"action": "command", "line": line})
    web_snap = app.store.load(H.user_key(PLAYER))["snapshot"]
    eng = Engine(CFG, seed=777, bus=False, resume=False)
    for line in lines:
        if line == "end":
            eng.resolve_and_publish()
        else:
            eng.apply_script_line(line)
    assert web_snap["turn_no"] == 3
    assert json.dumps(web_snap, sort_keys=True) == json.dumps(eng.state.snapshot(), sort_keys=True)


def test_new_asks_first_and_out_of_time_refuses_play_but_not_load(app):
    app.handle("POST", "/api/game", claims(PLAYER), {"action": "new", "seed": 99})
    ask = app.handle("POST", "/api/game", claims(PLAYER), {"action": "command", "line": "new"})
    assert ask["result"]["confirm"]["line"] == "new"
    uid = H.user_key(PLAYER)
    month = Q.month_of(__import__("time").time())
    app.quota.rows[(uid, month)] = (5 * 3600, None)
    with pytest.raises(H.ApiError) as e:
        app.handle("POST", "/api/game", claims(PLAYER), {"action": "command", "line": "scan"})
    assert e.value.code == "out_of_time" and e.value.extra["quota"]["exhausted"]
    assert app.handle("POST", "/api/game", claims(PLAYER), {"action": "load"})["game"]["seed"] == 99


def test_the_owner_has_no_limit(app):
    app.quota.rows[(H.user_key(OWNER), Q.month_of(__import__("time").time()))] = (10**6, None)
    me = app.handle("GET", "/api/me", claims(OWNER.upper()), {})
    assert me["owner"] and me["quota"]["unlimited"] and not me["quota"]["exhausted"]
    assert app.handle("POST", "/api/game", claims(OWNER), {"action": "new"})["game"]["turn"] == 0


def test_lambda_event_round_trip_with_gzip(monkeypatch, app):
    monkeypatch.setattr(H, "_app", app)
    event = {"rawPath": "/api/game", "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": claims(PLAYER)}}},
             "headers": {"Accept-Encoding": "gzip, br"}, "body": json.dumps({"action": "new", "seed": 5})}
    res = H.handler(event)
    assert res["statusCode"] == 200 and res["headers"]["content-encoding"] == "gzip"
    body = json.loads(gzip.decompress(base64.b64decode(res["body"])))
    assert body["game"]["seed"] == 5
    bad = H.handler(dict(event, body="not json", headers={}))
    assert bad["statusCode"] == 400 and json.loads(bad["body"])["error"] == "bad_json"


# ---------------------------------------------------------------- the page sees what T2 shows
GLYPH_OF = {"ship_ai_battle": "ship_ai", "planet": "planet"}


def _t2_glyphs(snapshot: dict) -> dict[tuple[int, int], str]:
    """The glyph T2 draws in each cell of the sector view (render_grid.render_sector at full size)."""
    lines = RG.render_sector(snapshot, CFG, 400, None)
    sw, sh = snapshot["sizes"]["sector"]
    rows = [ln.plain for ln in lines[3:3 + sh]]     # head, tens, units, then one line per row
    out = {}
    for y, row in enumerate(rows):
        assert row.startswith(f"{y:>2} ")
        for x in range(sw):
            out[(x, y)] = row[3 + x * RG.CELL_W]
    return out


@pytest.mark.parametrize("seed", [11, 2024, 31337, 8080])
def test_sector_cells_match_t2_cell_for_cell(seed):
    g = P.glyphs(CFG)
    eng = Engine(CFG, seed=seed, bus=False, resume=False)
    rng = random.Random(seed)
    for _ in range(6):    # a few turns so ships move about
        eng.apply_script_line(f"move {rng.randrange(24)} {rng.randrange(24)}")
        eng.resolve_and_publish()
        if eng.state.game_over:
            break
    snap = eng.state.snapshot()
    view = V.grid_sector(snap, CFG)
    want = _t2_glyphs(snap)
    got = {(c["x"], c["y"]): g[GLYPH_OF.get(c["kind"], c["kind"])] for c in view["cells"]}
    for cell, glyph in want.items():
        assert got.get(cell, g["void"]) == glyph, (seed, cell)


def test_ships_battle_and_target_match_t2():
    """AI ships, one in battle with the player (SYM-12), the GRD-08 target marker, revealed items."""
    g = P.glyphs(CFG)
    eng = Engine(CFG, seed=4040, bus=False, resume=False)
    (gx, gy), (sx, sy), (cx, cy) = eng.state.active_ship().position
    for i, (dx, dy) in enumerate([(1, 0), (0, 2), (3, 3), (-2, 1)]):
        x, y = min(23, max(0, cx + dx)), min(23, max(0, cy + dy))
        eng.apply_spawn(f"{['kestrel', 'corsair', 'bastion', 'kestrel'][i]} {gx} {gy} {sx} {sy} {x} {y} 20 20")
    eng.apply_script_line("scan")
    target = next(sid for sid, s in eng.state.ships.items() if s.captain_id != eng.state.player_id and s.position[:2] == ((gx, gy), (sx, sy)))
    eng.apply_script_line(f"fire {target}")
    eng.resolve_and_publish()
    snap = eng.state.snapshot()
    view = V.grid_sector(snap, CFG)
    kinds = {c["kind"] for c in view["cells"]}
    assert {"ship_ai", "ship_active"} <= kinds
    want = _t2_glyphs(snap)
    got = {(c["x"], c["y"]): g[GLYPH_OF.get(c["kind"], c["kind"])] for c in view["cells"]}
    for cell, glyph in want.items():
        assert got.get(cell, g["void"]) == glyph, cell
    if snap["ships"][snap["captains"][snap["player_id"]]["active_ship"]].get("target"):
        assert view["target"] is not None
    tg = V.targets(snap, CFG)
    assert len(tg["ships"]) >= 3 and tg["ships"] == sorted(tg["ships"], key=lambda e: (e["distance"], e["id"]))


def test_view_never_carries_the_snapshot(app):
    """GRD-04: the snapshot holds every ship and planet in the universe; the page must only get what the grid shows."""
    game = app.handle("POST", "/api/game", claims(PLAYER), {"action": "new", "seed": 31})["game"]
    for leaked in ("captains", "ships", "galaxies", "sectors", "planets", "rng_state", "snapshot"):
        assert leaked not in game
    text = json.dumps(game)
    snap = app.store.load(H.user_key(PLAYER))["snapshot"]
    me = snap["player_id"]
    far = [s for s in snap["ships"].values() if s["captain"] != me and s["position"][:2] != snap["ships"][snap["captains"][me]["active_ship"]]["position"][:2]]
    assert far and not any(f'"{s["name"]}"' in text for s in far[:50])


def test_web_game_confirms_like_t1():
    with WebGame(CFG, None, seed=123) as g:
        r = g.command("quit")
        assert r.replies[0]["kind"] == "info"
        r = g.command("help fighting")
        assert r.replies[0]["kind"] == "html" and "fire" in r.replies[0]["html"]
        r = g.command("flarp")
        assert r.replies[0]["kind"] == "error"
