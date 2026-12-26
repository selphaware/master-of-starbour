"""The command deck (web/site/deck.js) must only ever build lines the game's own parser accepts.

For several real game states this builds the page's view, runs every command spec of the deck in node (its
defaults, then every choice of every select and segmented field), and parses each resulting line with
``starbour.commands.parse.parse``.  It then sends a sample of them through the real engine, which may refuse
for a game reason (out of range, too far) but never for syntax.
"""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from starbour import paths
from starbour.commands.parse import CommandError, parse
from starbour.config import load_config
from starbour.engine.server import Engine
from starbour_web import viewmodel as V
from starbour_web.game import WebGame

CFG = load_config(paths.config_path())
DECK = Path(__file__).resolve().parents[2] / "site" / "deck.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.timeout(90)      # every request rebuilds a universe, about a second apiece (two on a CI machine)

RUNNER = r"""
const vm = require("vm"), fs = require("fs");
const sandbox = { globalThis: {} };
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const { SPECS, context } = sandbox.StarbourDeckSpecs;
const views = JSON.parse(fs.readFileSync(0, "utf8"));
const out = [];
for (const view of views) {
  const c = context(view);
  for (const [name, spec] of Object.entries(SPECS)) {
    const why = spec.available ? spec.available(c) : null;
    const quick = spec.quick ? spec.quick(c) : null;
    if (quick) out.push({ name, line: quick, why });
    if (why || !spec.fields) continue;
    const base = spec.defaults ? spec.defaults(c) : {};
    if (spec.fix) spec.fix(base, c);
    const variants = [base];
    for (const f of spec.fields(c)) {
      if (f.type !== "select" && f.type !== "seg") continue;
      const opts = typeof f.options === "function" ? f.options(base) : f.options;
      for (const [val] of opts) {
        const v = JSON.parse(JSON.stringify(base)); v[f.key] = val;
        if (spec.fix) spec.fix(v, c);
        variants.push(v);
      }
    }
    for (const v of variants) {
      out.push({ name, line: spec.line(v, c), valid: spec.valid ? spec.valid(v, c) : true, info: (spec.info ? spec.info(v, c) : []).map((x) => x[1]) });
    }
  }
}
process.stdout.write(JSON.stringify(out));
"""


def _views() -> list[dict]:
    views = []
    # 1. a fresh game
    eng = Engine(CFG, seed=2024, bus=False, resume=False)
    views.append(V.build_view(eng.state.snapshot(), CFG))
    # 2. docked on a planet with cargo, coins and a second ship
    probe = Engine(CFG, seed=31, bus=False, resume=False)
    (g, s, _) = probe.state.active_ship().position
    planet = next(t for t in probe.state.snapshot()["sectors"][f"{g[0]},{g[1]}/{s[0]},{s[1]}"]["terrain"] if t["kind"] == "planet")
    eng = Engine(CFG, seed=31, bus=False, resume=False, teleport=(g, s, tuple(planet["cell"])),
                 give={"iridium": 2, "rhodium": 1, "moonstone": 1, "orichalcum": 1}, coins=(20, 300), respect=60)
    view = V.build_view(eng.state.snapshot(), CFG)
    assert view["deck"]["market"] and view["deck"]["market"]["trades"], "the docked fixture must be able to trade"
    views.append(view)
    # 3. a battle with an AI ship next door
    eng = Engine(CFG, seed=4040, bus=False, resume=False, ai_passive=True)
    (gx, gy), (sx, sy), (cx, cy) = eng.state.active_ship().position
    eng.apply_spawn(f"bastion {gx} {gy} {sx} {sy} {min(23, cx + 1)} {cy} 20 20")
    target = next(sid for sid, sh in eng.state.ships.items() if sh.captain_id != eng.state.player_id and sh.position[:2] == ((gx, gy), (sx, sy)))
    eng.apply_script_line(f"fire {target}")
    eng.resolve_and_publish()
    view = V.build_view(eng.state.snapshot(), CFG)
    views.append(view)
    # 4. the same, made synthetic where a real state is hard to stage: an offer standing, a stack underfoot
    v4 = copy.deepcopy(views[-1])
    if v4["deck"]["battle"] is None:
        v4["deck"]["battle"] = {"id": "b-001", "enemy": "c-163", "enemy_name": "Captain X", "enemy_is_planet": False, "their_offer": True, "my_offer": False}
    else:
        v4["deck"]["battle"]["their_offer"] = True
    v4["deck"]["here_items"] = [{"element": "sapphire", "units": 2, "special": False, "ultimate": False},
                                {"element": "lodestone", "units": 1, "special": False, "ultimate": True}]
    v4["deck"]["fleet"].append({"id": "s-999", "name": "Spare Hull", "class": "kestrel", "active": False, "where": "galaxy 0,0 sector 0,0 cell 0,0"})
    views.append(v4)
    return views


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_every_line_the_deck_builds_parses():
    views = _views()
    raw = subprocess.run([NODE, "-e", RUNNER, str(DECK)], input=json.dumps(views), capture_output=True, text=True, timeout=60, check=True).stdout
    built = json.loads(raw)
    names = {b["name"] for b in built}
    for must in ("move", "warp", "fire", "peace", "escape", "buy", "sell", "trade", "upgrade", "pickup", "ship", "stop", "scan", "help"):
        assert must in names, f"the fixtures never exercised {must}"
    bad = []
    for b in built:
        try:
            parse(b["line"], "s-000")
        except CommandError as e:
            bad.append((b["name"], b["line"], str(e)))
    assert not bad, bad
    assert len(built) > 60


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_valid_deck_lines_are_not_refused_for_syntax_by_the_engine():
    """Send the deck's default lines for the docked fixture through the real engine: refusals may be about the game, never the form."""
    views = _views()[1:2]
    raw = subprocess.run([NODE, "-e", RUNNER, str(DECK)], input=json.dumps(views), capture_output=True, text=True, timeout=60, check=True).stdout
    built = [b for b in json.loads(raw) if b.get("valid", True)]
    probe = Engine(CFG, seed=31, bus=False, resume=False)
    (g, s, _) = probe.state.active_ship().position
    planet = next(t for t in probe.state.snapshot()["sectors"][f"{g[0]},{g[1]}/{s[0]},{s[1]}"]["terrain"] if t["kind"] == "planet")
    eng = Engine(CFG, seed=31, bus=False, resume=False, teleport=(g, s, tuple(planet["cell"])),
                 give={"iridium": 2, "rhodium": 1, "moonstone": 1, "orichalcum": 1}, coins=(20, 300), respect=60)
    with WebGame(CFG, {"schema": 1, "config_path": str(CFG.path), "snapshot": eng.state.snapshot(),
                       "rng_state": [eng.rng.getstate()[0], list(eng.rng.getstate()[1]), eng.rng.getstate()[2]]}) as game:
        for b in built:
            if b["name"] in ("help", "status", "fleet", "shields", "orders", "scan"):
                continue
            r = game.command(b["line"], confirmed=True)
            for reply in r.replies:
                assert "unknown command" not in reply["text"] and "needs" not in reply["text"].split(":")[0], (b["line"], reply["text"])
