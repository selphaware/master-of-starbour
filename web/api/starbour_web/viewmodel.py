"""What the page draws, built from a snapshot - the web form of T2 Grid, T4 Status and T1's prompt (C4, GRD-*, PNL-*).

Pure: ``build_view(snapshot, cfg)`` -> a JSON-ready dict.  Nothing here makes a rule:

* the grid follows ``starbour/terminals/render_grid.py`` cell for cell (fog of war, hazard
  tints, planet colours, ship precedence, the target marker, the countdown) but hands the
  page each cell's *kind* instead of a glyph, so the page can draw it on a canvas;
* the status column is T4's own renderer (``render_status.render``) exported from Rich
  to HTML, so every panel, number and colour is the terminal's;
* the snapshot itself never leaves the server: it holds every AI ship, planet and item in
  the universe, and fog of war (GRD-04) only works if the page sees just what T2 shows.
"""
from __future__ import annotations

import io

from rich.console import Console, Group, RenderableType
from rich.terminal_theme import TerminalTheme
from rich.text import Text

from starbour.commands.catalogue import available_names, group_names
from starbour.commands.parse import CommandError, parse_escape, parse_move
from starbour.config import GameConfig
from starbour.engine import economy as E
from starbour.engine import movement as MV
from starbour.terminals import render_command as RC
from starbour.terminals import render_grid as RG
from starbour.terminals import render_status as RS

# The terminal's ANSI colours, re-tuned to read on the site's deep-space background (display only).
SPACE_THEME = TerminalTheme(
    (6, 10, 24),
    (226, 234, 255),
    [
        (12, 16, 32), (255, 84, 112), (88, 240, 160), (255, 214, 90),
        (92, 150, 255), (232, 110, 255), (64, 222, 255), (206, 214, 236),
    ],
    [
        (90, 100, 130), (255, 120, 140), (130, 255, 190), (255, 236, 140),
        (140, 186, 255), (255, 150, 255), (130, 240, 255), (255, 255, 255),
    ],
)
HTML_FORMAT = '<pre class="rich">{code}</pre>'
DEADLY = ("star", "black_hole", "neutron_star", "wormhole")      # phases.resolve_impulse keeps a course off these (D-175)
STATUS_WIDTH = 64      # T4 draws every panel at most 64 wide (render_status.PANEL_WIDTH); the battle table is cut to fit


def rich_html(renderable: RenderableType, width: int) -> str:
    """A Rich renderable as an HTML fragment with inline colours (the terminal's own output)."""
    con = Console(record=True, width=width, file=io.StringIO(), force_terminal=True, color_system="truecolor",
                  legacy_windows=False, highlight=False)
    con.print(renderable)
    return con.export_html(theme=SPACE_THEME, inline_styles=True, code_format=HTML_FORMAT)


def rich_html_lines(lines: list[Text], width: int) -> str:
    return rich_html(Group(*lines), width)


# ---------------------------------------------------------------------- helpers
def _player(snapshot: dict) -> tuple[dict, dict | None]:
    cap = (snapshot.get("captains") or {}).get(snapshot.get("player_id")) or {}
    return cap, (snapshot.get("ships") or {}).get(cap.get("active_ship"))


def _visited(snapshot: dict, gx: int, gy: int, sx: int, sy: int) -> bool:
    lst = (snapshot.get("galaxies") or {}).get(f"{gx},{gy}", {}).get("visited") or []
    return any(list(v) == [sx, sy] for v in lst)


# ---------------------------------------------------------------------- grid (T2)
def grid_sector(snapshot: dict, cfg: GameConfig) -> dict:
    """VW-03 / SYM-* / GRD-03 as data: render_grid.render_sector, cell kind for cell glyph."""
    cap, ship = _player(snapshot)
    sw, sh = snapshot.get("sizes", {}).get("sector", list(cfg.sector_size))
    fog = bool(snapshot.get("fog_of_war", cfg.fog_of_war))
    out: dict = {"level": "sector", "size": [sw, sh], "fog": fog, "turn": snapshot.get("turn_no", 0)}
    if ship is None:
        out.update({"no_ship": True, "cells": []})
        return out
    (gx, gy), (sx, sy), (cx, cy) = ship["position"]
    skey = f"{gx},{gy}/{sx},{sy}"
    sector = (snapshot.get("sectors") or {}).get(skey) or {}
    show_terrain = _visited(snapshot, gx, gy, sx, sy) or not fog
    player_id = snapshot.get("player_id")
    my_battles = {s.get("in_battle") for s in (snapshot.get("ships") or {}).values() if s.get("captain") == player_id and s.get("in_battle")}
    stacks: dict[tuple[int, int], list[dict]] = {}      # everything in a cell, bottom to top (SYM-14: the top one is T2's glyph)

    def put(cell: tuple, thing: dict) -> None:
        stacks.setdefault((int(cell[0]), int(cell[1])), []).append(thing)

    sector_tint, star_tints = None, {}
    planet_cells: dict[tuple[int, int], str] = {}
    planet_names: dict[tuple[int, int], str] = {}
    if show_terrain:
        terrain = sector.get("terrain") or []
        sector_tint, star_tints = RG.hazard_tints(terrain)
        trades, records = RG.planet_states(snapshot, cfg, skey, cap)
        for t in terrain:
            kind = t.get("kind", "")
            cell = tuple(t.get("cell", (-1, -1)))
            if kind == "star":
                put(cell, {"kind": "star", "colour": str(t.get("colour", ""))})
            elif kind == "planet":
                rec = records.get(cell) or {}
                if rec.get("destroyed"):
                    continue
                hostile = bool((rec.get("in_battle") in my_battles and my_battles) or (rec and rec.get("trades_with_player") is False) or not trades)
                pid = str(rec.get("id") or t.get("id") or "")
                planet_cells[cell] = pid
                planet_names[cell] = str(rec.get("name") or t.get("name") or pid)
                put(cell, {"kind": "planet", "hostile": hostile, "id": pid, "name": planet_names[cell]})
            elif kind in ("black_hole", "neutron_star", "wormhole"):
                put(cell, {"kind": kind})
        for item in sector.get("items") or []:
            if item.get("revealed") or not fog:
                cell = tuple(item.get("cell", (-1, -1)))
                special = item.get("rarity") == "special"
                put(cell, {"kind": "item_special" if special else "item", "name": str(item.get("name", item.get("element", "")))})
    target_id = ship.get("target")
    target_cell = None
    for cell, pid in planet_cells.items():
        if pid and pid == target_id:
            target_cell = cell
    groups: dict[str, list[tuple[tuple[int, int], dict]]] = {"ship_ai": [], "ship_ai_battle": [], "ship_owned": []}
    captains = snapshot.get("captains") or {}
    for sid, s in (snapshot.get("ships") or {}).items():
        pos = s.get("position")
        if not pos or list(pos[0]) != [gx, gy] or list(pos[1]) != [sx, sy]:
            continue
        cell = (int(pos[2][0]), int(pos[2][1]))
        if sid == target_id:
            target_cell = cell
        if sid == cap.get("active_ship"):
            continue
        info = {"id": sid, "name": str(s.get("name", sid)), "class": str(s.get("class", "")),
                "captain": str((captains.get(s.get("captain")) or {}).get("name", s.get("captain", "")))}
        if s.get("captain") == player_id:
            groups["ship_owned"].append((cell, info))
        elif s.get("in_battle") and s.get("in_battle") in my_battles:
            groups["ship_ai_battle"].append((cell, info))
        else:
            groups["ship_ai"].append((cell, info))
    for kind in ("ship_ai", "ship_ai_battle", "ship_owned"):       # the precedence render_sector draws them in
        for cell, info in groups[kind]:
            put(cell, dict(info, kind=kind))
    put((cx, cy), {"kind": "ship_active", "name": str(ship.get("name", "")), "id": str(cap.get("active_ship", ""))})
    hazard = ship.get("hazard") if isinstance(ship.get("hazard"), dict) else None
    out.update({
        "galaxy": [gx, gy], "sector": [sx, sy], "ship": [cx, cy],
        "deep": sector.get("kind") == "void",
        "explored": show_terrain,
        "battle": ship.get("in_battle"),
        "docked": planet_names.get((cx, cy)),
        "tint": sector_tint,
        "star_tints": [[x, y] for (x, y) in star_tints],
        "target": list(target_cell) if target_cell and target_cell != (cx, cy) else None,
        "countdown": hazard.get("turns_left") if hazard else None,
        "hazard": {"kind": str(hazard.get("kind", "")), "cell": hazard.get("cell"), "pull": hazard.get("pull"),
                   "drain": hazard.get("drain"), "turns_left": hazard.get("turns_left")} if hazard else None,
        # D-171: "under" is what the top thing would hide - the planet a ship is docked at, a second ship, an item
        "cells": [dict(v[-1], x=k[0], y=k[1], **({"under": v[:-1]} if len(v) > 1 else {})) for k, v in sorted(stacks.items())],
    })
    return out


def grid_galaxy(snapshot: dict, cfg: GameConfig) -> dict:
    """VW-02 / SYM-03 as data: render_grid.render_galaxy."""
    _, ship = _player(snapshot)
    gw, gh = snapshot.get("sizes", {}).get("galaxy", list(cfg.galaxy_size))
    fog = bool(snapshot.get("fog_of_war", cfg.fog_of_war))
    out: dict = {"level": "galaxy", "size": [gw, gh], "fog": fog, "turn": snapshot.get("turn_no", 0)}
    if ship is None:
        out.update({"no_ship": True})
        return out
    (gx, gy), (sx, sy), _ = ship["position"]
    gal = (snapshot.get("galaxies") or {}).get(f"{gx},{gy}") or {}
    sectors = {tuple(c) for c in gal.get("sectors") or []}
    visited = {tuple(c) for c in gal.get("visited") or []}
    hazards = {tuple(c) for c in gal.get("hazards") or []}
    shown_hazards = {c for c in hazards if c in visited or not fog}
    out.update({"galaxy": [gx, gy], "here": [sx, sy], "sectors": sorted(map(list, sectors)), "visited": sorted(map(list, visited)),
                "hazards": sorted(map(list, shown_hazards))})
    return out


def grid_universe(snapshot: dict, cfg: GameConfig) -> dict:
    """VW-01 / SYM-02 as data: render_grid.render_universe."""
    _, ship = _player(snapshot)
    uw, uh = snapshot.get("sizes", {}).get("universe", list(cfg.universe_size))
    galaxies = sorted(list(c) for c in (snapshot.get("universe") or {}).get("galaxies") or [])
    here = list(ship["position"][0]) if ship else None
    return {"level": "universe", "size": [uw, uh], "here": here, "galaxies": galaxies, "turn": snapshot.get("turn_no", 0)}


def grid(snapshot: dict, cfg: GameConfig) -> dict:
    level = RG.resolve_level(None, snapshot)
    if level == "galaxy":
        return grid_galaxy(snapshot, cfg)
    if level == "universe":
        return grid_universe(snapshot, cfg)
    return grid_sector(snapshot, cfg)


# ---------------------------------------------------------------------- where the ship is going (CMD-06, CMD-11, D-98)
def course(snapshot: dict, cfg: GameConfig) -> dict | None:
    """The active ship's queued or persisting move as the engine will read it at TP-02: the destination cell, where the ship will
    be after this turn, and the cells it covers (0 = held by gravity, HZ-04)."""
    _, ship = _player(snapshot)
    if not ship:
        return None
    cell = tuple(int(v) for v in ship["position"][2])
    for o in reversed(ship.get("orders") or []):
        if o.get("command") not in ("move", "escape"):
            continue
        try:
            spec = (parse_move if o["command"] == "move" else parse_escape)([str(a) for a in o.get("args") or []])
        except CommandError:
            return None
        size = snapshot.get("sizes", {}).get("sector", list(cfg.sector_size))
        target = MV.clamp_target(spec.target(cell), size)
        hz = ship.get("hazard") if isinstance(ship.get("hazard"), dict) else None
        engine = float(ship.get("engine", 0) or 0)
        cells = MV.impulse_cells(min(spec.speed if spec.speed is not None else engine, engine), float(hz.get("pull", 0) or 0) if hz else 0.0)
        (gx, gy), (sx, sy), _ = ship["position"]
        terrain = ((snapshot.get("sectors") or {}).get(f"{gx},{gy}/{sx},{sy}") or {}).get("terrain") or []
        deadly = {tuple(t["cell"]) for t in terrain if t.get("kind") in DEADLY}
        return {"cell": list(target), "next": list(MV.safe_step(cell, target, cells, deadly, size)), "cells": cells}      # D-175
    return None


def ways_out(ship: dict, pull: float, cfg: GameConfig) -> dict:
    """MV-01, MV-02, MV-03: whether impulse moves the ship at all against this pull, and whether a warp reaches even the next sector."""
    eff = MV.effective_factor(float(ship.get("warp", 0) or 0), pull)
    return {"can_move": MV.impulse_cells(float(ship.get("engine", 0) or 0), pull) > 0,
            "can_warp": eff > 0 and MV.warp_reach(eff, cfg.warp_curve_base, cfg.warp_curve_exponent) >= 1.0}


def leaving_with_orders(snapshot: dict, cfg: GameConfig) -> str | None:
    """TP-02 comes before TP-05: a purchase, sale, barter or pickup queued here fails if the ship has moved off by then."""
    _, ship = _player(snapshot)
    if not ship:
        return None
    here = [str(o.get("command")) for o in ship.get("orders") or [] if o.get("command") in ("buy", "sell", "trade", "pickup")]
    if not here:
        return None
    warping = any(o.get("command") == "warp" for o in ship.get("orders") or [])
    c = course(snapshot, cfg)
    cell = [int(v) for v in ship["position"][2]]
    if not warping and (c is None or c["next"] == cell):
        return None
    what = {"buy": "purchase", "sell": "sale", "trade": "barter", "pickup": "pickup"}
    named = " and ".join(dict.fromkeys(what[h] for h in here))
    return f"Your ship moves before it trades, so the {named} you queued here will fail once you leave. End the turn first, then set your course."


# ---------------------------------------------------------------------- HUD (T4 at a glance)
def hud(snapshot: dict, cfg: GameConfig) -> dict:
    cap, ship = _player(snapshot)
    h: dict = {
        "captain": str(cap.get("name", "?")),
        "gold": int(cap.get("gold", 0)), "silver": int(cap.get("silver", 0)),
        "infinite": bool(cap.get("infinite_wealth")), "master": bool(cap.get("master")),
        "fear": int(cap.get("fear", 0)), "respect": int(cap.get("respect", 0)),
        "food": int(cap.get("food", 0)), "water": int(cap.get("water", 0)),
        "warn_turns": int(cfg.warn_turns), "mutiny": cap.get("mutiny_countdown"),
        "fleet": len(cap.get("ships") or []),
        "mastery": " ".join(RS.mastery_line(snapshot, cap, cfg)[:2]),
        "ship": None,
    }
    if ship:
        pos = ship.get("position") or [[0, 0], [0, 0], [0, 0]]
        key = f"{pos[0][0]},{pos[0][1]}/{pos[1][0]},{pos[1][1]}"
        hz = ship.get("hazard") if isinstance(ship.get("hazard"), dict) else None
        h["ship"] = {
            "id": str(cap.get("active_ship", "")), "name": str(ship.get("name", "")), "class": str(ship.get("class", "")),
            "torpedoes": int(ship.get("torpedoes", 0)),
            "phasers": float(ship.get("phasers", 0)), "phaser_max": float(cfg.phaser_max),
            "shields": float(ship.get("shield_current", 0)), "shield_max": float(ship.get("shield_max", 0)), "shield_cap": float(cfg.shield_cap),
            "engine": float(ship.get("engine", 0)), "engine_max": float(cfg.impulse_max),
            "warp": float(ship.get("warp", 0)), "warp_max": float(cfg.warp_max),
            "galaxy": list(pos[0]), "sector": list(pos[1]), "cell": list(pos[2]),
            "deep": ((snapshot.get("sectors") or {}).get(key) or {}).get("kind") == "void",
            "battle": ship.get("in_battle"),
            "hazard": {"kind": str(hz.get("kind", "")), "turns_left": hz.get("turns_left"), "pull": float(hz.get("pull", 0) or 0),
                       **ways_out(ship, float(hz.get("pull", 0) or 0), cfg)} if hz else None,
            "orders_queued": int(ship.get("orders_queued", 0)),
        }
    return h


# ---------------------------------------------------------------------- what is around (for one-click orders)
def targets(snapshot: dict, cfg: GameConfig) -> dict:
    """Ships and planets in the active ship's sector, as T1 would complete them (UX-05), nearest first."""
    cap, ship = _player(snapshot)
    if not ship:
        return {"ships": [], "planets": [], "docked": None}
    (gx, gy), (sx, sy), (cx, cy) = ship["position"]
    pid = snapshot.get("player_id")
    captains = snapshot.get("captains") or {}
    fighting = {str(x) for b in (snapshot.get("battles") or []) if isinstance(b, dict) and b.get("ended") is None and pid in (b.get("sides") or [])
                for x in (b.get("sides") or []) if x != pid}
    ships = []
    for sid, s in (snapshot.get("ships") or {}).items():
        p = s.get("position") or []
        if len(p) != 3 or list(p[0]) != [gx, gy] or list(p[1]) != [sx, sy] or s.get("captain") == pid:
            continue
        c = captains.get(s.get("captain")) or {}
        ships.append({"id": sid, "name": str(s.get("name", sid)), "class": str(s.get("class", "")), "captain_id": str(s.get("captain", "")),
                      "captain": str(c.get("name", "")), "cell": [int(p[2][0]), int(p[2][1])],
                      "distance": max(abs(int(p[2][0]) - cx), abs(int(p[2][1]) - cy)),
                      "fighting": str(s.get("captain")) in fighting, "guardian": bool(c.get("guardian"))})
    ships.sort(key=lambda e: (e["distance"], e["id"]))
    planets = []
    g = grid_sector(snapshot, cfg)
    for cell in g.get("cells") or []:
        for c in [*(cell.get("under") or []), cell]:
            if c.get("kind") == "planet":
                planets.append({"id": c["id"], "name": c["name"], "cell": [cell["x"], cell["y"]], "hostile": c["hostile"],
                                "distance": max(abs(cell["x"] - cx), abs(cell["y"] - cy)), "fighting": c["id"] in fighting})
    planets.sort(key=lambda e: (e["distance"], e["id"]))
    docked = RS.docked_planet(snapshot)
    return {"ships": ships, "planets": planets,
            "docked": {"id": docked[0], "name": str(docked[1].get("name", docked[0])), "trades": bool(docked[1].get("trades_with_player"))} if docked else None}


def completions(snapshot: dict, cfg: GameConfig) -> list[str]:
    """T1's tab-completion words (UX-05): commands, help groups, view levels, ships, captains, planets, elements."""
    cap, ship = _player(snapshot)
    ships = snapshot.get("ships") or {}
    words = available_names() + group_names() + ["universe", "galaxy", "sector", "follow", "cancel", "all", "status", "offer", "accept", "reject"]
    words += [str(ships[s]["name"]) for s in cap.get("ships") or [] if s in ships]
    pos = (ship or {}).get("position") or []
    for sid, s in ships.items():
        p = s.get("position") or []
        if len(p) == 3 and len(pos) == 3 and list(p[:2]) == list(pos[:2]) and s.get("captain") != snapshot.get("player_id"):
            words += [sid, str(s.get("name", sid)), str(s.get("captain", ""))]
    if len(pos) == 3:
        key = f"{pos[0][0]},{pos[0][1]}/{pos[1][0]},{pos[1][1]}"
        for ppid, p in (snapshot.get("planets") or {}).items():
            if isinstance(p, dict) and str(p.get("sector")) == key and not p.get("destroyed"):
                words += [ppid, str(p.get("name", ppid))]
    words += sorted(cfg.elements) + ["food", "water", "torpedo", "gold", "silver", "ship", "with", "give", "for",
                                     "torpedoes", "phasers", "shields", "engine", "warp"]
    seen: set[str] = set()
    return [w for w in words if w and not (w.lower() in seen or seen.add(w.lower()))]


# ---------------------------------------------------------------------- the command deck (pick a command, fill in what it needs)
COMPONENTS = ("torpedoes", "phasers", "shields", "engine", "warp")
COMPONENT_FIELD = {"torpedoes": "torpedoes", "phasers": "phasers", "shields": "shield_max", "engine": "engine", "warp": "warp"}


def _cargo(cap: dict) -> dict[str, int]:
    raw = cap.get("items") or {}
    if isinstance(raw, dict):
        return {str(k): int(v) for k, v in sorted(raw.items()) if int(v) > 0}
    out: dict[str, int] = {}
    for name in raw:
        out[str(name)] = out.get(str(name), 0) + 1
    return out


def _battle_for(snapshot: dict, ship: dict) -> dict | None:
    """The open battle the active ship is in: the other side, and who has a peace offer standing (D-122: this turn or last)."""
    bid = ship.get("in_battle")
    if not bid:
        return None
    b = next((x for x in snapshot.get("battles") or [] if isinstance(x, dict) and x.get("id") == bid), None)
    if not b:
        return None
    me = snapshot.get("player_id")
    enemy = next((str(s) for s in b.get("sides") or [] if s != me), "")
    turn = int(snapshot.get("turn_no", 0))
    offers = b.get("offers") or {}
    stands = lambda cid: cid in offers and turn - 1 <= int(offers[cid]) <= turn   # noqa: E731 - battle.offer_stands on the record
    captains, planets = snapshot.get("captains") or {}, snapshot.get("planets") or {}
    name = (captains.get(enemy) or {}).get("name") or (planets.get(enemy) or {}).get("name") or enemy
    return {"id": bid, "enemy": enemy, "enemy_name": str(name), "enemy_is_planet": enemy in planets,
            "their_offer": stands(enemy), "my_offer": stands(me)}


def deck(snapshot: dict, cfg: GameConfig, tg: dict) -> dict:
    """Everything the page's command pickers need, computed with the engine's own formulas so a picker never offers what
    the engine would refuse for a reason the page could have known: prices (PRC-01...05), upgrade amounts and caps
    (UP-01...05), warp reach (MV-02, MV-03), weapon ranges and hit chance (CM-02...04, UX-09), standing peace offers (D-122)."""
    cap, ship = _player(snapshot)
    out: dict = {
        "rules": {"torpedo_range": int(cfg.torpedo_range), "phaser_range": int(cfg.phaser_range), "warp_base": float(cfg.warp_curve_base),
                  "warp_exponent": float(cfg.warp_curve_exponent), "warp_anywhere": float(MV.WARP_ANYWHERE),
                  "silver_per_gold": int(cfg.silver_per_gold), "sizes": snapshot.get("sizes") or {}},
        "cargo": _cargo(cap), "fleet": [], "upgrades": [], "here_items": [], "market": None, "battle": None, "fire": [],
        "counterparties": [],
        "list_values": {k: E.list_unit_value(cfg, k) for k in ["food", "water", "torpedo", "gold", "silver", *sorted(cfg.elements)]},   # D-148 (2)
        "elements": [{"name": n, "value": int(s.value), "rarity": s.rarity, "category": s.category.replace("_", " ")}
                                           for n, s in sorted(cfg.elements.items())],
    }
    ships = snapshot.get("ships") or {}
    for sid in cap.get("ships") or []:
        s = ships.get(sid)
        if s:
            p = s.get("position") or [[0, 0], [0, 0], [0, 0]]
            out["fleet"].append({"id": sid, "name": str(s.get("name", sid)), "class": str(s.get("class", "")), "active": sid == cap.get("active_ship"),
                                 "where": f"galaxy {p[0][0]},{p[0][1]} sector {p[1][0]},{p[1][1]} cell {p[2][0]},{p[2][1]}"})
    if not ship:
        return out
    (gx, gy), (sx, sy), (cx, cy) = ship["position"]
    hz = ship.get("hazard") if isinstance(ship.get("hazard"), dict) else None
    out["pull"] = float(hz.get("pull", 0)) if hz else 0.0
    # upgrades: which element raises which component, by how much, against the cap
    for comp in COMPONENTS:
        current = float(ship.get(COMPONENT_FIELD[comp], 0) or 0)
        limit = E.cap_for(comp, cfg)
        opts = [{"element": el, "amount": float(amt), "have": out["cargo"].get(el, 0)} for el, amt in sorted((cfg.upgrades.get(comp) or {}).items())]
        out["upgrades"].append({"component": comp, "current": current, "cap": limit, "options": opts})
    # item stacks scanned in this very cell (IT-04: pickup needs a scan first)
    sector = (snapshot.get("sectors") or {}).get(f"{gx},{gy}/{sx},{sy}") or {}
    guardians = any(c.get("guardian") and c.get("ships") for c in (snapshot.get("captains") or {}).values())      # CM-13: no Lodestone while one lives
    for it in sector.get("items") or []:
        if it.get("revealed") and list(it.get("cell") or []) == [cx, cy] and it.get("element"):
            out["here_items"].append({"element": str(it["element"]), "units": int(it.get("units", 1)),
                                      "special": it.get("rarity") == "special", "ultimate": bool(it.get("ultimate")),
                                      "guarded": bool(it.get("ultimate")) and guardians})
    # the planet in this cell: prices at the captain's respect, its stock, ships for sale
    docked = RS.docked_planet(snapshot)
    respect = float(cap.get("respect", 0))
    if docked:
        pid, p = docked
        stock = p.get("stock") or {}
        rows = []
        for item in ["food", "water", "torpedo", *sorted(cfg.elements)]:
            buy = E.planet_unit_price(cfg, item, respect, selling=False)
            sell = E.planet_unit_price(cfg, item, respect, selling=True)
            have = int(cap.get(item, 0)) if item in ("food", "water") else int(ship.get("torpedoes", 0)) if item == "torpedo" else out["cargo"].get(item, 0)
            in_stock = stock.get(item) if item in ("food", "water") else (stock.get("elements") or {}).get(item, 0) if item in cfg.elements else None
            if item in cfg.elements and not in_stock and not have:
                continue
            rows.append({"item": item, "buy": buy or None, "sell": sell or None,
                         "stock": in_stock, "have": have})
        out["market"] = {"planet": pid, "name": str(p.get("name", pid)), "trades": bool(p.get("trades_with_player")), "items": rows,
                         "ships": [{"class": k[5:], "gold": int(v)} for k, v in sorted(cfg.prices.items()) if k.startswith("ship_")],
                         "wealth": int(cap.get("gold", 0)) * int(cfg.silver_per_gold) + int(cap.get("silver", 0)),   # economy.wealth (TR-01)
                         "gold": int(cap.get("gold", 0)), "infinite": bool(cap.get("infinite_wealth"))}
        out["market"]["quick"] = [q for q in (_quick_buy(out["market"], item, n) for item, n in (("food", 10), ("water", 10), ("torpedo", 2))) if q]
        if p.get("trades_with_player"):
            out["counterparties"].append({"id": pid, "name": str(p.get("name", pid)), "kind": "planet",
                                          "factor": E.barter_factor(E.disposition(respect), float(cfg.planet_price_band))})       # TR-06, D-142
    # captains in this very cell can be traded with (TR-02)
    captains = snapshot.get("captains") or {}
    for s in tg.get("ships") or []:
        if s["distance"] == 0 and s["captain_id"] not in {c["id"] for c in out["counterparties"]}:
            out["counterparties"].append({"id": s["captain_id"], "name": f"Captain {s['captain']}", "kind": "captain",
                                          "factor": E.barter_factor(E.disposition(respect), float(cfg.respect_price_band))})
    # fire: every ship and planet in the sector, with range and the live hit chance (UX-09)
    my_phasers = float(ship.get("phasers", 0) or 0)
    for s in tg.get("ships") or []:
        eng = float((ships.get(s["id"]) or {}).get("engine", 0) or 0)
        n = RC.fire_numbers(cfg, eng, my_phasers)
        d = s["distance"]
        out["fire"].append({"id": s["id"], "name": s["name"], "kind": "ship", "captain": s["captain"], "captain_id": s["captain_id"],
                            "distance": d, "fighting": s["fighting"], "torpedo_in_range": d <= cfg.torpedo_range,
                            "phaser_in_range": d <= cfg.phaser_range, "hit_pct": n["hit_pct"], "torpedo_damage": n["torpedo_damage"],
                            "phaser_damage": n["phaser_damages"][d] if d < len(n["phaser_damages"]) else 0})
    for pl in tg.get("planets") or []:
        d = pl["distance"]
        n = RC.fire_numbers(cfg, 0.0, my_phasers)
        out["fire"].append({"id": pl["id"], "name": pl["name"], "kind": "planet", "captain": "", "captain_id": pl["id"], "distance": d,
                            "fighting": pl["fighting"], "torpedo_in_range": d <= cfg.torpedo_range, "phaser_in_range": d <= cfg.phaser_range,
                            "hit_pct": n["hit_pct"], "torpedo_damage": n["torpedo_damage"],
                            "phaser_damage": n["phaser_damages"][d] if d < len(n["phaser_damages"]) else 0})
    for f in out["fire"]:
        f["weapons"], f["why"] = _weapons(ship, f["distance"], cfg)
    out["battle"] = _battle_for(snapshot, ship)
    return out


def _weapons(ship: dict, distance: int, cfg: GameConfig) -> tuple[list[str], str | None]:
    """orders._fire_weapons: what can be fired at this distance now - the engine refuses a fire order that is out of range when it is
    given, and judges the range again after everyone has moved (CMD-08, CM-02)."""
    torp, phas = int(ship.get("torpedoes", 0) or 0) >= 1, float(ship.get("phasers", 0) or 0) > 0
    usable = [w for w, ok in (("torpedo", torp and distance <= cfg.torpedo_range), ("phaser", phas and distance <= cfg.phaser_range)) if ok]
    if usable:
        return usable, None
    if not torp and not phas:
        return [], "you have no torpedoes and no phasers"
    reach = max(int(cfg.torpedo_range) if torp else 0, int(cfg.phaser_range) if phas else 0)
    return [], f"{distance} cells away, and your weapons reach {reach}"


def _quick_buy(market: dict, item: str, want: int) -> dict | None:
    """A one-tap purchase no larger than the planet's stock and the captain's purse, or None."""
    row = next((r for r in market["items"] if r["item"] == item), None)
    if not row or not row["buy"] or not market["trades"]:
        return None
    n = min(want, row["stock"] if row["stock"] is not None else want)
    if not market["infinite"]:
        n = E.affordable(row["buy"], n, market["wealth"])
    if n < 1:
        return None
    name = {"torpedo": "torpedo" if n == 1 else "torpedoes"}.get(item, item)
    return {"item": item, "n": n, "label": f"Buy {n} {name}", "line": f"buy {item} {n}"}


def suggestions(view: dict) -> list[dict]:
    """Up to four next moves worth one tap, from the situation alone (no rules of play are decided here):
    {label, line (a full command) or compose (a command to open in the picker), tone}.  A ``line`` is only offered when the engine
    would accept it now (web/api/tests/test_offers.py)."""
    h, d, g, t = view["hud"], view["deck"], view["grid"], view["targets"]
    s, out = h.get("ship"), []
    if view["game_over"] or not s:
        return out
    commands = {str(line).split(". ", 1)[-1].split(" ", 1)[0] for line in view.get("orders") or []}
    moving = bool(commands & {"move", "warp", "escape"})
    hz = s.get("hazard")
    if hz and not moving:
        kind = hz["kind"].replace("_", " ")
        if hz["kind"] == "star" and hz["can_move"]:
            out.append({"label": "Leave the star’s cell", "compose": "move", "tone": "danger"})
        elif hz["can_warp"]:
            out.append({"label": f"Warp out of the {kind}’s pull", "compose": "warp", "tone": "danger"})
        elif hz["can_move"]:
            out.append({"label": f"Move away from the {kind}", "compose": "move", "tone": "danger"})
        else:
            for part in ("warp", "engine"):
                u = next((u for u in d.get("upgrades") or [] if u["component"] == part and (u["cap"] is None or u["current"] < u["cap"])), None)
                opt = next((o for o in (u or {}).get("options", []) if o["have"] > 0), None)
                if opt:
                    out.append({"label": f"Upgrade {'the warp core' if part == 'warp' else 'the engine'} to break free",
                                "line": f"upgrade {part} with {opt['element']}", "tone": "danger"})
                    break
    b = d.get("battle")
    if b:
        enemy = next((f for f in d["fire"] if f["fighting"] and f["weapons"]), None)
        if b["their_offer"]:
            out.append({"label": f"Accept {b['enemy_name']}’s peace offer", "line": f"peace accept {b['enemy']}", "tone": "good"})
        if enemy and "fire" not in commands:
            out.append({"label": f"Fire on {'' if enemy['kind'] == 'planet' else 'the '}{enemy['name']}", "line": f"fire {enemy['id']}", "tone": "danger"})
        if not b["my_offer"] and not b["their_offer"]:
            out.append({"label": f"Offer peace to {b['enemy_name']}", "line": f"peace offer {b['enemy']}"})
        out.append({"label": "Escape out of range", "compose": "escape"})
    low = h.get("mutiny") is not None or min(h["food"], h["water"]) <= h["warn_turns"]
    m = d.get("market")
    if low and not h.get("master"):
        if m and m["trades"]:
            out += [{"label": q["label"], "line": q["line"], "tone": "good"} for q in m["quick"]
                    if q["item"] in ("food", "water") and h[q["item"]] <= h["warn_turns"] + 5]
        elif not moving:
            near = next((p for p in t.get("planets") or [] if not p["hostile"] and p["distance"] > 0), None)
            if near and not (hz and not hz["can_move"]):
                out.append({"label": f"Set course for {near['name']} to restock", "line": f"move {near['cell'][0]} {near['cell'][1]}"})
    for it in d.get("here_items") or []:
        if it["guarded"]:
            continue
        out.append({"label": f"Pick up {'the Lodestone' if it['ultimate'] else it['element'].replace('_', ' ')}", "line": f"pickup {it['element']}", "tone": "good"})
        break
    for u in d.get("upgrades") or []:
        opt = next((o for o in u["options"] if o["have"] > 0), None)
        if opt and (u["cap"] is None or u["current"] < u["cap"]) and not any(str(x.get("line", "")).startswith("upgrade") for x in out):
            out.append({"label": f"Upgrade {u['component']} with {opt['element'].replace('_', ' ')}", "line": f"upgrade {u['component']} with {opt['element']}"})
            break
    if m and m["trades"] and not low:
        out.append({"label": f"Trade at {m['name']}", "compose": "buy"})
    if not moving and not b and not hz and g.get("level") == "sector":
        out.append({"label": "Set a course", "compose": "move"})
    seen, uniq = set(), []
    for x in out:
        key = x.get("line") or x.get("compose")
        if key not in seen:
            seen.add(key)
            uniq.append(x)
    return uniq[:4]


# ---------------------------------------------------------------------- everything
def build_view(snapshot: dict, cfg: GameConfig) -> dict:
    cap, ship = _player(snapshot)
    tg = targets(snapshot, cfg)
    view = {
        "turn": int(snapshot.get("turn_no", 0)),
        "seed": snapshot.get("seed"),
        "version": snapshot.get("version"),
        "game_over": bool(snapshot.get("game_over")),
        "master": bool(cap.get("master")),
        "level": RG.resolve_level(None, snapshot),
        "hud": hud(snapshot, cfg),
        "grid": grid(snapshot, cfg),
        "status_html": rich_html(RS.render(snapshot, None, cfg, STATUS_WIDTH), STATUS_WIDTH),
        "orders": RS.order_lines(ship, cfg) if ship else [],
        "prompt": RC.prompt_plain(snapshot),
        "targets": tg,
        "completions": completions(snapshot, cfg),
        "deck": deck(snapshot, cfg, tg),
        "course": course(snapshot, cfg),
        "clash": leaving_with_orders(snapshot, cfg),
    }
    view["suggestions"] = suggestions(view)
    return view
