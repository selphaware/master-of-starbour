"""What the page shows and offers must be what the engine does (D-171, D-174).

* nothing in a cell is hidden: a planet stays on the chart, at its own cell, whoever is on it - so sailing from one
  planet to the next never looks as if ship and planet had swapped places;
* the course drawn is the course the engine sails;
* every one-tap button, suggestion and picker default is an order the engine accepts at that moment;
* the numbers a picker shows before you commit (cost, proceeds, new level, distance, "they will accept") are the
  numbers the turn produces.
"""
from __future__ import annotations

import functools
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from starbour import paths
from starbour.commands.parse import parse, parse_escape, parse_move
from starbour.config import load_config
from starbour.engine import economy as E
from starbour.engine import movement as MV
from starbour.engine import orders as O
from starbour.engine.server import Engine
from starbour_web import viewmodel as V

CFG = load_config(paths.config_path())
SITE = Path(__file__).resolve().parents[2] / "site"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
pytestmark = pytest.mark.timeout(90)      # each fixture builds whole universes, about a second apiece

LOAD = r"""
const vm = require("vm"), fs = require("fs");
const sb = { matchMedia: () => ({ matches: true }) }; sb.window = sb; sb.globalThis = sb;
vm.createContext(sb);
for (const f of ["deck.js", "chart.js"]) vm.runInContext(fs.readFileSync(process.argv[1] + "/" + f, "utf8"), sb);
const { SPECS, context } = sb.StarbourDeckSpecs, { Chart } = sb.StarChart;
const input = JSON.parse(fs.readFileSync(0, "utf8"));
"""


def node(script: str, data: object) -> object:
    out = subprocess.run([NODE, "-e", LOAD + script, str(SITE)], input=json.dumps(data), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout)


@functools.lru_cache(maxsize=None)
def probe(seed: int) -> Engine:
    """An untouched game to look places up in; tests must not play it."""
    return Engine(CFG, seed=seed, bus=False, resume=False)


def view_of(eng: Engine) -> dict:
    return json.loads(json.dumps(V.build_view(eng.state.snapshot(), CFG)))


def things(view: dict) -> dict[str, tuple[int, int]]:
    """Every id the chart carries, top glyph or not, and its cell."""
    return {t["id"]: (c["x"], c["y"]) for c in view["grid"]["cells"] for t in [c, *c.get("under", [])] if t.get("id")}


def turn(eng: Engine, *lines: str) -> dict:
    for line in lines:
        ok, text = eng.apply_script_line(line)
        assert ok, (line, text)
    return eng.resolve_and_publish()


def docked(seed: int = 31, **kw) -> Engine:
    st = probe(seed).state
    g, s, _ = st.active_ship().position
    kw = {"give": {"iridium": 3, "rhodium": 2, "moonstone": 1, "orichalcum": 1}, "coins": (20, 300), "respect": 60, **kw}
    return Engine(CFG, seed=seed, bus=False, resume=False, ai_passive=True, teleport=(g, s, tuple(st.planets_in(g, s)[0].cell)), **kw)


# ---------------------------------------------------------------- D-171: ship and planet never look swapped
@pytest.mark.parametrize("seed", [1, 3, 31])
def test_sailing_between_planets_keeps_every_planet_on_the_chart(seed):
    eng = Engine(CFG, seed=seed, bus=False, resume=False, ai_passive=True)
    st = eng.state
    ship = st.active_ship()
    home = (ship.galaxy, ship.sector)
    planets = {p.id: tuple(p.cell) for p in st.planets_in(*home)}
    assert len(planets) >= 2, "the fixture needs planets to sail between"
    docks = 0
    for pid, cell in [*sorted(planets.items()), sorted(planets.items())[0]]:
        for _ in range(12):
            if ship.cell == cell:
                break
            assert eng.apply_script_line(f"move {cell[0]} {cell[1]}")[0]
            eng.resolve_and_publish()
            assert (ship.galaxy, ship.sector) == home
            view = view_of(eng)
            shown = things(view)
            assert {p: shown.get(p) for p in planets} == planets, "every planet, at its own cell, on every turn"
            assert shown[ship.id] == ship.cell
            assert {p["id"]: tuple(p["cell"]) for p in view["targets"]["planets"]} == planets, "and in the Nearby list"
        assert ship.cell == cell
        docks += 1
        view = view_of(eng)
        top = next(c for c in view["grid"]["cells"] if (c["x"], c["y"]) == cell)
        assert top["kind"] == "ship_active" and [u["id"] for u in top["under"]] == [pid], "SYM-14 keeps the ship on top; the planet is sent with it"
        assert view["targets"]["docked"]["id"] == pid
    assert docks == len(planets) + 1


@needs_node
def test_the_chart_paints_the_planet_and_the_ship_beside_it():
    """chart.js: a planet under a ship is painted, and the ship stands off its centre, inside reach of the same cell."""
    eng = docked()
    grid = view_of(eng)["grid"]
    got = node(r"""
      const calls = [], grad = { addColorStop() {} };
      const ctx = new Proxy({}, { get: (t, k) => k in t ? t[k] : (...a) => { calls.push([k, ...a]); return grad; }, set: (t, k, v) => ((t[k] = v), true) });
      const chart = Object.assign(Object.create(Chart.prototype), { grid: input, side: 600, course: null });
      const G = chart.geometry();
      chart.drawSector(ctx, G);
      const at = calls.filter((c) => c[0] === "ellipse").map((c) => [Math.floor((c[1] - G.x0) / G.cell), Math.floor((c[2] - G.y0) / G.cell)]);
      const [x, y] = input.ship;
      process.stdout.write(JSON.stringify({ at, berth: chart.berth(input), about: chart.describe(x, y) }));
    """, grid)
    planets = sorted([c["x"], c["y"]] for c in grid["cells"] for t in [c, *c.get("under", [])] if t["kind"] == "planet")
    assert sorted(got["at"]) == planets, "one ringed disc per planet, the docked one included"
    b, (x, y) = got["berth"], grid["ship"]
    assert (b["x"], b["y"]) != (x, y) and abs(b["x"] - x) < 0.5 and abs(b["y"] - y) < 0.5
    assert got["about"]["title"].startswith("Your ship") and "Also here: Planet" in got["about"]["sub"]


def test_two_ships_and_a_planet_in_one_cell_are_all_sent():
    eng = docked()
    (g, s, c) = eng.state.active_ship().position
    for cls in ("kestrel", "corsair"):
        eng.apply_spawn(f"{cls} {g[0]} {g[1]} {s[0]} {s[1]} {c[0]} {c[1]} 20 20")
    view = view_of(eng)
    here = [t for t, cell in things(view).items() if cell == tuple(c)]
    assert len(here) == 4 and len(view["targets"]["ships"]) == 2


# ---------------------------------------------------------------- the course drawn is the course sailed
@pytest.mark.parametrize("line", ["move 0 0", "move 23 23", "move +3 -2", "move +0 +5 1"])
def test_the_course_on_the_chart_is_where_the_ship_goes(line):
    eng = Engine(CFG, seed=2024, bus=False, resume=False, ai_passive=True)
    ship = eng.state.active_ship()
    if not eng.apply_script_line(line)[0]:
        pytest.skip("outside the sector from this start")
    want = MV.clamp_target(parse_move(parse(line, ship.id).args).target(ship.cell), CFG.sector_size)
    for _ in range(40):
        c = view_of(eng)["course"]
        if c is None:
            break
        assert tuple(c["cell"]) == want, "a persisting course keeps its destination"
        eng.resolve_and_publish()
        assert list(ship.cell) == c["next"]
    assert ship.cell == want


def test_a_wormhole_crossing_clears_the_course_on_the_chart():
    """D-172: the old course would otherwise be drawn, and sailed, from the new cell in another sector."""
    sec, hole = next((s, t) for s in probe(31).state.world.sectors.values() for t in s.terrain() if t.kind == "wormhole")
    x = hole.cell[0] + (2 if hole.cell[0] < 20 else -2)
    eng = Engine(CFG, seed=31, bus=False, resume=False, ai_passive=True, teleport=(sec.galaxy, sec.coord, (x, hole.cell[1])))
    assert eng.apply_script_line("move 0 0")[0]
    for _ in range(9):
        eng.resolve_and_publish()
        if eng.state.last_stats["wormhole_crossings"]:
            break
    assert eng.state.last_stats["wormhole_crossings"] == 1
    view = view_of(eng)
    assert view["course"] is None and view["orders"] == []


# ---------------------------------------------------------------- every offer is one the engine accepts
def one_tap_lines(view: dict) -> list[str]:
    """The buttons of the Nearby pane and the chart's popup (app.js nearPane, pickCell)."""
    t, d = view["targets"], view["deck"]
    fire = {f["id"]: f for f in d["fire"]}
    out = [q["line"] for q in d["market"]["quick"]] if t["docked"] and t["docked"]["trades"] else []
    for s in t["ships"]:
        out += [f"fire {s['id']}"] if fire[s["id"]]["weapons"] else []
        out += [f"move {s['cell'][0]} {s['cell'][1]}"] if s["distance"] else []
        out += [f"peace offer {s['captain_id']}"] if s["fighting"] else []
    for p in t["planets"]:
        out += [f"move {p['cell'][0]} {p['cell'][1]}"] if p["distance"] else []
        out += [f"fire {p['id']}"] if p["distance"] and fire[p["id"]]["weapons"] else []
    return out + [f"pickup {i['element']}" for i in d["here_items"] if not i["guarded"]]


OFFERS = r"""
const out = input.map((view) => {
  const c = context(view), lines = [];
  for (const [name, spec] of Object.entries(SPECS)) {
    if (!spec.fields || (spec.available && spec.available(c))) continue;
    const base = spec.defaults ? spec.defaults(c) : {};
    if (spec.fix) spec.fix(base, c);
    const all = [base];
    for (const f of spec.fields(c)) {
      if (f.type === "select" || f.type === "seg") {
        const opts = typeof f.options === "function" ? f.options(base) : f.options;
        if (!opts.length) throw new Error(name + ": no choices for " + f.key);
        for (const [val] of opts) { const v = structuredClone(base); v[f.key] = val; if (spec.fix) spec.fix(v, c); all.push(v); }
      } else if (f.type === "stepper") {
        for (const b of all.slice()) {
          if (f.showIf && !f.showIf(b)) continue;
          const v = structuredClone(b); v[f.key] = typeof f.max === "function" ? f.max(b) : f.max; if (spec.fix) spec.fix(v, c); all.push(v);
        }
      }
    }
    for (const v of all) if (!spec.valid || spec.valid(v, c)) lines.push([name, spec.line(v, c)]);
  }
  return lines;
});
process.stdout.write(JSON.stringify(out));
"""


@functools.lru_cache(maxsize=None)
def staged() -> tuple[tuple[str, Engine], ...]:
    """One game in each situation the page has to describe; shared, so tests only look at them."""
    st = probe(31).state
    out = [("fresh", Engine(CFG, seed=2024, bus=False, resume=False)), ("docked", docked()),
           ("docked and poor", docked(coins=(0, 7), give=None)), ("refused by the planet", docked(respect=5)), ("penniless", docked(coins=(0, 0), give=None))]
    for kind in ("black_hole", "neutron_star", "wormhole", "star"):
        sec, t = next((s, t) for s in st.world.sectors.values() for t in s.terrain() if t.kind == kind)
        off = 0 if kind == "star" else 1
        x = t.cell[0] + off if t.cell[0] < 20 else t.cell[0] - off
        out.append((kind, Engine(CFG, seed=31, bus=False, resume=False, ai_passive=True, teleport=(sec.galaxy, sec.coord, (x, t.cell[1])))))
    for name, dx in (("battle", 1), ("battle, out of reach", 0)):
        eng = Engine(CFG, seed=4040, bus=False, resume=False, ai_passive=True)
        (gx, gy), (sx, sy), (cx, cy) = eng.state.active_ship().position
        eng.apply_spawn(f"bastion {gx} {gy} {sx} {sy} {min(23, cx + 1)} {cy} 20 20")
        foe = next(sid for sid, s in eng.state.ships.items() if s.captain_id != eng.state.player_id and s.position[:2] == ((gx, gy), (sx, sy)))
        turn(eng, f"fire phaser {foe}")
        if not dx:
            eng.state.ships[foe].position = ((gx, gy), (sx, sy), (0 if cx > 11 else 23, cy))
        out.append((name, eng))
    return tuple(out)


@needs_node
def test_the_page_never_offers_what_the_engine_refuses():
    games = staged()
    views = [view_of(e) for _, e in games]
    picker = node(OFFERS, views)
    checked, bad = 0, []
    for (name, eng), view, lines in zip(games, views, picker):
        sid = eng.state.player.active_ship
        offers = [("picker " + n, ln) for n, ln in lines] + [("button", ln) for ln in one_tap_lines(view)] + \
                 [("suggestion", s["line"]) for s in view["suggestions"] if s.get("line")]
        for where, line in offers:
            order = parse(line, sid)
            if order.kind != O.QUEUED:
                continue
            checked += 1
            why = O.validate(eng.state, order, CFG)
            if why:
                bad.append((name, where, line, why))
    assert not bad, bad[:10]
    assert checked > 150


@needs_node
def test_the_page_stays_honest_through_random_play():
    """Tap offers at random for a while, end turns, and check every view on the way."""
    rng = random.Random(7)
    for seed, start in ((31, docked()), (2024, Engine(CFG, seed=2024, bus=False, resume=False))):
        for _ in range(12):
            if start.state.game_over:
                break
            view, sid = view_of(start), start.state.player.active_ship
            lines = [ln for _, ln in node(OFFERS, [view])[0]] + one_tap_lines(view) + [s["line"] for s in view["suggestions"] if s.get("line")]
            queued = [ln for ln in lines if parse(ln, sid).kind == O.QUEUED]
            assert not [(ln, O.validate(start.state, parse(ln, sid), CFG)) for ln in queued if O.validate(start.state, parse(ln, sid), CFG)]
            turn(start, rng.choice(queued))


# ---------------------------------------------------------------- the numbers shown are the numbers you get
INFO = r"""
const [view, name, v] = input, c = context(view), spec = SPECS[name];
const val = Object.assign(spec.defaults(c), v);
if (spec.fix) spec.fix(val, c);
process.stdout.write(JSON.stringify({ line: spec.line(val, c), info: spec.info(val, c).map((i) => i[1]).join(" "), valid: spec.valid ? spec.valid(val, c) : true }));
"""


@needs_node
@pytest.mark.parametrize("item,n", [("food", 7), ("water", 3), ("torpedo", 2)])
def test_the_price_shown_is_the_price_paid(item, n):
    eng = docked()
    got = node(INFO, [view_of(eng), "buy", {"item": item, "_item": item, "n": n}])
    cap = eng.state.player
    before = E.wealth(cap, CFG)
    turn(eng, got["line"])
    paid = before - E.wealth(cap, CFG)
    assert paid > 0 and got["valid"] and f"About {paid} silver;" in got["info"], (paid, got)


@needs_node
def test_the_proceeds_and_the_new_level_shown_are_what_the_turn_gives():
    eng = docked()
    cap, ship = eng.state.player, eng.state.active_ship()
    got = node(INFO, [view_of(eng), "sell", {"item": "iridium", "n": 2}])
    before = E.wealth(cap, CFG)
    turn(eng, got["line"])
    assert f"About {E.wealth(cap, CFG) - before} silver" in got["info"], got
    checked = 0
    for u in view_of(eng)["deck"]["upgrades"]:
        opt = next((o for o in u["options"] if o["have"] > 0), None)
        if opt is None:
            continue
        got = node(INFO, [view_of(eng), "upgrade", {"comp": u["component"], "el": opt["element"]}])
        turn(eng, got["line"])
        after = float(getattr(ship, E.COMPONENT_STAT[u["component"]]))
        assert f"→ {after:g}" in got["info"], (after, got)
        checked += 1
    assert checked >= 2


@needs_node
@pytest.mark.parametrize("give,get", [({"iridium": 1}, {"food": 5}), ({"silver": 1}, {"food": 10}), ({"silver": 40}, {"water": 2}), ({"rhodium": 2}, {"food": 9})])
def test_the_barter_picker_knows_the_answer(give, get):
    eng = docked()
    got = node(INFO, [view_of(eng), "trade", {"give": [list(x) for x in give.items()], "get": [list(x) for x in get.items()]}])
    assert got["valid"], got
    turn(eng, got["line"])
    row = next(r for r in eng.state.last_stats["trades"] if r["captain"] == eng.state.player_id)
    assert ("They will accept" in got["info"]) is bool(row["accepted"]), (row, got)


@needs_node
def test_the_warp_picker_agrees_with_the_engine_on_what_is_in_reach():
    eng = Engine(CFG, seed=2024, bus=False, resume=False, ai_passive=True)
    ship, view = eng.state.active_ship(), view_of(eng)
    rng = random.Random(3)
    jumps = [{"gx": ship.galaxy[0], "gy": ship.galaxy[1], "sx": rng.randrange(16), "sy": rng.randrange(16), "factor": f} for f in (1, 2, ship.warp) for _ in range(12)]
    got = node(r"""const [view, jumps] = input, c = context(view), s = SPECS.warp;
      process.stdout.write(JSON.stringify(jumps.map((v) => [s.valid(v, c), s.line(v, c)])));""", [view, jumps])
    assert {ok for ok, _ in got} == {True, False}
    for ok, line in got:
        assert ok is (O.validate(eng.state, parse(line, ship.id), CFG) is None), line


@needs_node
def test_another_galaxy_stays_chosen_and_opens_at_its_nearest_sector():
    eng = Engine(CFG, seed=2024, bus=False, resume=False, ai_passive=True)
    ship, view = eng.state.active_ship(), view_of(eng)
    (gx, gy), gw = ship.galaxy, CFG.galaxy_size[0]
    to = gx + 1 if gx + 1 < CFG.universe_size[0] else gx - 1
    got = node("const [view, gx, gy] = input; process.stdout.write(JSON.stringify(SPECS.warp.nearest(gx, gy, context(view))));", [view, to, gy])
    assert got == {"gx": to, "gy": gy, "sx": 0 if to > gx else gw - 1, "sy": ship.sector[1]}


@needs_node
def test_an_escape_stops_at_the_edge_of_the_sector():
    eng = next(e for n, e in staged() if n == "battle")
    ship = eng.state.active_ship()
    for dx, dy in ((1, 0), (-1, -1), (0, 1)):
        got = node(INFO, [view_of(eng), "escape", {"dx": dx, "dy": dy, "dist": 24}])
        x, y = parse_escape(parse(got["line"], ship.id).args).target(ship.cell) if got["valid"] else ship.cell
        assert 0 <= x < CFG.sector_size[0] and 0 <= y < CFG.sector_size[1]


# ---------------------------------------------------------------- warnings
def test_leaving_before_a_purchase_is_warned_about_and_does_fail():
    """TP-02 comes before TP-05: the page says so before the turn, and only when it is true."""
    eng = docked()
    ship = eng.state.active_ship()
    assert eng.apply_script_line("buy food 5")[0] and view_of(eng)["clash"] is None
    x = ship.cell[0] + 2 if ship.cell[0] < 20 else ship.cell[0] - 2
    assert eng.apply_script_line(f"move {x} {ship.cell[1]}")[0]
    assert "purchase" in view_of(eng)["clash"]
    eng.resolve_and_publish()
    assert not next(r for r in eng.state.last_stats["trades"] if r["captain"] == eng.state.player_id)["accepted"]


def test_the_advice_in_a_pull_is_a_way_out_that_works():
    for name, eng in staged():
        view = view_of(eng)
        hz = (view["hud"]["ship"] or {}).get("hazard")
        if name not in ("black_hole", "neutron_star", "wormhole", "star"):
            continue
        assert hz, name
        ship, pull = eng.state.active_ship(), eng.state.pull_at(eng.state.active_ship())
        assert hz["can_move"] is (MV.impulse_cells(ship.engine, pull) > 0), name
        ok, _, _ = MV.within_reach(1, ship.warp, pull, CFG.warp_curve_base, CFG.warp_curve_exponent)
        assert hz["can_warp"] is ok, name
        composed = {s.get("compose") for s in view["suggestions"]}
        assert not ("warp" in composed and not ok) and not ("move" in composed and not hz["can_move"]), (name, view["suggestions"])
