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
from starbour.config import GameConfig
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
    cells: dict[tuple[int, int], dict] = {}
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
                cells[cell] = {"kind": "star", "colour": str(t.get("colour", ""))}
            elif kind == "planet":
                rec = records.get(cell) or {}
                if rec.get("destroyed"):
                    continue
                hostile = bool((rec.get("in_battle") in my_battles and my_battles) or (rec and rec.get("trades_with_player") is False) or not trades)
                pid = str(rec.get("id") or t.get("id") or "")
                planet_cells[cell] = pid
                planet_names[cell] = str(rec.get("name") or t.get("name") or pid)
                cells[cell] = {"kind": "planet", "hostile": hostile, "id": pid, "name": planet_names[cell]}
            elif kind in ("black_hole", "neutron_star", "wormhole"):
                cells[cell] = {"kind": kind}
        for item in sector.get("items") or []:
            if item.get("revealed") or not fog:
                cell = tuple(item.get("cell", (-1, -1)))
                special = item.get("rarity") == "special"
                cells[cell] = {"kind": "item_special" if special else "item", "name": str(item.get("name", item.get("element", "")))}
    target_id = ship.get("target")
    target_cell = None
    for cell, pid in planet_cells.items():
        if pid and pid == target_id:
            target_cell = cell
    groups: dict[str, dict[tuple[int, int], dict]] = {"ship_ai": {}, "ship_ai_battle": {}, "ship_owned": {}}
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
            groups["ship_owned"][cell] = info
        elif s.get("in_battle") and s.get("in_battle") in my_battles:
            groups["ship_ai_battle"][cell] = info
        else:
            groups["ship_ai"][cell] = info
    for kind in ("ship_ai", "ship_ai_battle", "ship_owned"):       # the precedence render_sector draws them in
        for cell, info in groups[kind].items():
            cells[cell] = dict(info, kind=kind)
    cells[(cx, cy)] = {"kind": "ship_active", "name": str(ship.get("name", "")), "id": str(cap.get("active_ship", ""))}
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
        "cells": [dict(v, x=k[0], y=k[1]) for k, v in sorted(cells.items())],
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
            "hazard": {"kind": str(hz.get("kind", "")), "turns_left": hz.get("turns_left")} if hz else None,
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
    for c in g.get("cells") or []:
        if c.get("kind") == "planet":
            planets.append({"id": c["id"], "name": c["name"], "cell": [c["x"], c["y"]], "hostile": c["hostile"],
                            "distance": max(abs(c["x"] - cx), abs(c["y"] - cy)), "fighting": c["id"] in fighting})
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


# ---------------------------------------------------------------------- everything
def build_view(snapshot: dict, cfg: GameConfig) -> dict:
    cap, ship = _player(snapshot)
    return {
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
        "targets": targets(snapshot, cfg),
        "completions": completions(snapshot, cfg),
    }
