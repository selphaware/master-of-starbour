"""Turn resolution in the fixed phase order TP-01...08 - OV-02, D-12.

``resolve_turn(state, cfg, rng)`` mutates ``state`` in place (the engine is its only
owner, BUS-04) and returns ``(state, events)``; the turn's counters land in
``state.last_stats``.  M2 resolves orders, impulse movement netted by gravity with
persistent moves (TP-02), warp (TP-02), hazards - countdowns, drain, destruction and
wormhole crossings (TP-03), upkeep, mutiny and shield recharge (TP-06).  M3 adds combat
(TP-04, ``starbour.engine.combat``), reputation (TP-07, ``starbour.engine.reputation``),
fleet movement (MV-06), the wormhole exit distance (D-114), the mutiny placement
(D-115, D-129) and the AI's battle, roaming and yielding rules (``starbour.engine.ai``).
M4 adds trade, upgrades and pickups at TP-05 (``starbour.engine.economy``,
``starbour.engine.items``), planets as combatants (TP-01 decisions, EF-05), the AI economy
(restock trips, docking, automatic pickups; D-144) and AI supplies at TP-06 (D-60 lifted).
No I/O, no clocks.
"""
from __future__ import annotations

import random

from starbour.commands.parse import CommandError, Order, parse_buy, parse_escape, parse_move, parse_pickup, parse_sell, parse_trade, parse_upgrade, parse_warp
from starbour.config import GameConfig
from starbour.engine import ai
from starbour.engine import combat as CB
from starbour.engine import economy as E
from starbour.engine import endgame as EG
from starbour.engine import hazards as H
from starbour.engine import items as I
from starbour.engine import movement as MV
from starbour.engine import reputation as R
from starbour.engine.orders import _counterparty, stop, take_all, warp_factor
from starbour.engine.state import GameState
from starbour.entities.captain import Captain
from starbour.entities.planet import Planet
from starbour.entities.ship import Ship
from starbour.world import names
from starbour.world.generate import VOID, flatten_cell
from starbour.world.grid import Coord, chebyshev, free_cell_at_distance, nearest_free_cell
from starbour.world.stellar import STAR, WORMHOLE

PHASES: tuple[tuple[str, str], ...] = (
    ("TP-01", "Orders"), ("TP-02", "Movement"), ("TP-03", "Hazards"), ("TP-04", "Combat"),
    ("TP-05", "Trade & pickup"), ("TP-06", "Upkeep"), ("TP-07", "Reputation"), ("TP-08", "Publish & render"),
)
PHASE_ORDER = {code: i for i, (code, _) in enumerate(PHASES)}
PHASE_TITLES = dict(PHASES)
SEVERITIES = ("muted", "info", "warning", "alert", "error", "highlight")
COMBAT_ORDERS = ("fire", "peace", CB.SURRENDER)    # resolved in TP-04, not TP-02
ECONOMY_ORDERS = ("buy", "sell", "trade", "upgrade", "pickup")   # resolved in TP-05

# re-exported for the M1 tests and callers (the rules live in starbour.engine.movement)
impulse_cells = MV.impulse_cells
step_towards = MV.step_towards
sign = MV.sign


def event(phase: str, type_: str, severity: str, text: str, ids: tuple[str, ...] | list[str] = ()) -> dict:
    """One MSG-03 event dict."""
    return {"phase": phase, "type": type_, "severity": severity, "text": text, "ids": list(ids)}


def kind_text(kind: str) -> str:
    return kind.replace("_", " ")


def sector_text(galaxy: Coord, sector: Coord) -> str:
    return f"{galaxy[0]},{galaxy[1]}/{sector[0]},{sector[1]}"


# --------------------------------------------------------------------------- TP-01 orders

def phase_orders(state: GameState, cfg: GameConfig, rng: random.Random, events: list[dict], stats: dict,
                 ai_player: bool | str, ai_passive: bool = False) -> dict[str, list[Order]]:
    """TP-01: the player's queued orders (persisting moves included, D-98) plus every AI captain's decisions (OV-10, D-125)
    and every planet's (EF-05, CM-11, D-145).  ``ai_player`` False | True / 'starve' | 'trade' (C12, D-161): the AI drives the
    player's ship, trading like any AI captain only in 'trade' mode."""
    by_ship: dict[str, list[Order]] = take_all(state)
    player_count = sum(len(q) for q in by_ship.values())
    index = state.ships_by_sector()
    trace: list[ai.Decision] = stats.setdefault("ai_decisions", [])   # the gameplay log reads these (M3 step 2)
    roamers: set[str] = stats.setdefault("roamers", set())
    econ = stats["ai_economy"]
    if ai_player and not state.game_over:
        for order in ai.decide(state.player, state, rng, cfg, passive=ai_passive, index=index, trace=trace, roamers=roamers, stats=econ,
                               trade=(ai_player == "trade")):
            if order.ship_id not in by_ship:
                by_ship[order.ship_id] = [order]
                player_count += 1
            else:
                by_ship[order.ship_id].append(order)
                player_count += 1
    ai_count = 0
    watched = _watched(state)
    for cid in sorted(state.captains):
        cap = state.captains[cid]
        if cap.is_player:
            continue
        for order in ai.decide(cap, state, rng, cfg, passive=ai_passive, index=index, trace=trace, roamers=roamers, stats=econ):
            by_ship.setdefault(order.ship_id, []).append(order)
            ai_count += 1
            if order.command == "fire":
                open_ai_battle(state, cfg, order, by_ship, events, stats, watched, ai_player)
    for (g, s), here in sorted(index.items()):
        for planet in state.planets_in(g, s):
            orders, opens_on = ai.planet_orders(planet, state, cfg, here, passive=ai_passive, trace=trace)
            if not orders:
                continue
            by_ship.setdefault(planet.id, []).extend(orders)
            if opens_on is not None:
                open_planet_battle(state, cfg, planet, opens_on, by_ship, events, stats, watched, ai_player)
    stats["orders_executed"] = {"player": player_count, "ai": ai_count}
    events.append(event("TP-01", "orders", "muted", f"Orders: {player_count} from you, {ai_count} from AI captains", ["TP-01"]))
    return by_ship


def _hold_target(state: GameState, bt, target_captain: str, by_ship: dict[str, list[Order]], stats: dict, ai_player: bool) -> None:
    """D-132: an AI-decided move or warp of the captain targeted at TP-01 is dropped - its ships are in a battle now.  The human
    player's own queued moves stand."""
    if target_captain == state.player_id and not ai_player:
        return
    tcap = state.captains.get(target_captain)
    for sid in (tcap.ships if tcap else []):
        s = state.ships.get(sid)
        if s is None or s.galaxy != bt.galaxy or s.sector != bt.sector or sid not in by_ship:
            continue
        kept = [o for o in by_ship[sid] if o.command not in ("move", "warp")]
        if len(kept) != len(by_ship[sid]):
            by_ship[sid] = kept
            stats["held_for_battle"] = stats.get("held_for_battle", 0) + 1


def open_ai_battle(state: GameState, cfg: GameConfig, order: Order, by_ship: dict[str, list[Order]], events: list[dict], stats: dict,
                   watched: tuple[Coord, Coord] | None, ai_player: bool) -> None:
    """CM-01 / D-119 / D-128 / D-132: an AI's fire opens its battle when the order is accepted (TP-01), so the target holds its
    cell - an AI-decided move or warp the targeted captain already planned this turn is dropped (its ships are in a battle now)."""
    ship = state.ships.get(order.ship_id)
    target = state.combatant(order.args[1]) if len(order.args) > 1 else None
    if ship is None or target is None or target.captain_id == ship.captain_id:
        return
    if CB.open_battle_between(state, ship.captain_id, target.captain_id) is not None:
        return
    bt, ev = CB.open_battle(state, cfg, ship, target, state.turn_no, stats["reputation"])
    stats["battles_opened"] = stats.get("battles_opened", 0) + 1
    if state.player_id not in bt.sides:
        stats["ai_vs_ai_opened"] = stats.get("ai_vs_ai_opened", 0) + 1
    _hold_target(state, bt, target.captain_id, by_ship, stats, ai_player)
    if state.player_id in bt.sides or (watched is not None and (bt.galaxy, bt.sector) == watched):
        events.append(dict(ev, phase="TP-01"))


def open_planet_battle(state: GameState, cfg: GameConfig, planet: Planet, target: Ship, by_ship: dict[str, list[Order]], events: list[dict],
                       stats: dict, watched: tuple[Coord, Coord] | None, ai_player: bool) -> None:
    """EF-05 / D-145: a planet opens on a low-respect weaker ship in range at TP-01 (no FR-06: planets have no respect)."""
    if CB.open_battle_between(state, planet.id, target.captain_id) is not None:
        return
    bt, ev = CB.open_battle(state, cfg, planet, target, state.turn_no, stats["reputation"])
    stats["battles_opened"] = stats.get("battles_opened", 0) + 1
    _hold_target(state, bt, target.captain_id, by_ship, stats, ai_player)
    if state.player_id in bt.sides or (watched is not None and (bt.galaxy, bt.sector) == watched):
        events.append(dict(ev, phase="TP-01"))


# --------------------------------------------------------------------------- TP-02 movement

def _watched(state: GameState) -> tuple[Coord, Coord] | None:
    ship = state.active_ship()
    return (ship.galaxy, ship.sector) if ship else None


def resolve_impulse(state: GameState, cfg: GameConfig, ship: Ship, order: Order, events: list[dict], stats: dict,
                    visible: bool) -> bool:
    """MV-01 / CMD-06 / CMD-11 / D-98 / D-175: floor(speed - pull at departure) cells towards the target; the rest persists.

    Returns True when the ship changed cell.  A ship whose cells come to <= 0 is held by
    gravity (HZ-04) and keeps its order for next turn.  An ``escape`` is the same move;
    whether it left every enemy's range is judged in TP-04 (CB-02, D-123).
    """
    try:
        spec = parse_escape(order.args) if order.command == "escape" else parse_move(order.args)
    except CommandError as e:
        events.append(event("TP-02", "error", "error", f"{ship.name}: {e}", ["CMD-06" if order.command == "move" else "CMD-11"]))
        return False
    speed = min(spec.speed if spec.speed is not None else ship.engine, ship.engine)
    pull = state.pull_at(ship)                     # MV-03 / M2 section 5: the pull at the departure cell
    cells = MV.impulse_cells(speed, pull)
    target = MV.clamp_target(spec.target(ship.cell), cfg.sector_size)
    old = ship.cell
    if cells <= 0:
        new = old
        if visible:
            events.append(event("TP-02", "hazard", "warning",
                                f"{ship.name} is held by gravity at {old[0]},{old[1]}: pull {pull:.2f} against speed {speed:g} - "
                                f"floor({speed:g} - {pull:.2f}) = 0 cells (HZ-04, MV-01)", ["HZ-04", "MV-01", "OUT-03"]))
    else:
        deadly = {tuple(t.cell) for t in state.terrain_of(ship) if t.kind == STAR or t.kind in H.HOLE_KINDS}
        new = MV.safe_step(old, target, cells, deadly, cfg.sector_size)      # D-175: never stops on a star or hole on the way
        ship.position = (ship.galaxy, ship.sector, new)
    rx, ry = MV.remaining(new, target)
    player_owned = ship.captain_id == state.player_id
    if (rx, ry) != (0, 0) and player_owned:
        # D-98 / D-111: the move persists for the player's ships; AI moves are planned within reach (D-103)
        args: tuple[str, ...] = (MV.signed(rx), MV.signed(ry))
        if len(order.args) == 3:
            args += (order.args[2],)
        state.queues.setdefault(ship.id, []).insert(0, Order(order.command, args, ship.id, order.kind, persisting=True))
    if visible and cells > 0:
        netted = f", pull {pull:.2f} netted" if pull > 0 else ""
        text = f"{ship.name} moved {old[0]},{old[1]} -> {new[0]},{new[1]} (speed {speed:g}{netted}, {cells} cells)"
        in_the_way = MV.step_towards(old, target, cells)
        if new != in_the_way:
            body = next((kind_text(t.kind) for t in state.terrain_of(ship) if tuple(t.cell) == in_the_way), "star")
            text += f" - kept off the {body} at {in_the_way[0]},{in_the_way[1]} on the way (D-175)"
        if new == old:
            text = f"{ship.name} held position at {old[0]},{old[1]}"
        events.append(event("TP-02", "movement", "info", text, ["MV-01", "CMD-06", "OUT-02"]))
        if (rx, ry) != (0, 0) and player_owned:
            events.append(event("TP-02", "movement", "info",
                                f"{ship.name} continues towards {target[0]},{target[1]} next turn ({MV.signed(rx)} {MV.signed(ry)} remaining; "
                                f"'stop' cancels, a new 'move' replaces) (D-98)", ["CMD-06", "CMD-21", "D-98"]))
    return new != old


def resolve_warp(state: GameState, cfg: GameConfig, ship: Ship, order: Order, events: list[dict], stats: dict,
                 visible: bool) -> bool:
    """CMD-07 / MV-02 / MV-03 / MV-05 / HZ-10 / D-101: a single-turn warp netted by the pull at departure."""
    try:
        spec = parse_warp(order.args)
    except CommandError as e:
        events.append(event("TP-02", "error", "error", f"{ship.name}: {e}", ["CMD-07"]))
        return False
    factor = min(warp_factor(spec.factor, ship.warp), ship.warp)
    pull = state.pull_at(ship)
    dest_g, dest_s = spec.galaxy, spec.sector
    sector = state.sector_at(dest_g, dest_s)        # D-153: a Void cell is deep space, materialised on arrival (D-156)
    distance = MV.warp_distance(ship.galaxy, ship.sector, dest_g, dest_s, cfg.galaxy_size)
    ok, eff, reach = MV.within_reach(distance, factor, pull, cfg.warp_curve_base, cfg.warp_curve_exponent)
    here = sector_text(ship.galaxy, ship.sector)
    there = sector_text(dest_g, dest_s)
    if sector is None:
        events.append(event("TP-02", "error", "error", f"{ship.name}: warp to {there} impossible - outside the universe (CMD-07, VW-01)", ["CMD-07"]))
        return False
    if eff <= 0:
        if visible:
            events.append(event("TP-02", "hazard", "warning",
                                f"{ship.name}: warp to {there} failed - the pull of {pull:.2f} here nets factor {factor:g} to {eff:.2f} "
                                f"(HZ-10, MV-03)", ["HZ-10", "MV-03", "OUT-03"]))
        return False
    if not ok:
        if visible:
            events.append(event("TP-02", "hazard", "warning",
                                f"{ship.name}: warp to {there} failed - {distance} sectors is beyond the reach {reach:.2f} at effective "
                                f"factor {eff:.2f} (MV-02, MV-03)", ["MV-02", "MV-03"]))
        return False
    cell = nearest_free_cell(sector.grid, MV.sector_centre(cfg.sector_size))
    if cell is None:
        events.append(event("TP-02", "error", "error", f"{ship.name}: warp to {there} failed - the sector has no free cell (MV-05)", ["MV-05"]))
        return False
    old_g, old_s = ship.galaxy, ship.sector
    ship.position = (dest_g, dest_s, cell)
    ship.hazard_turns = 0
    ship.hazard_key = None
    deep = sector.kind == VOID
    if ship.captain_id == state.player_id:
        state.mark_visited(dest_g, dest_s)
        if deep and ship.id == state.player.active_ship:
            stats["void_visits"] = True                 # C12: the player entered a deep-space sector this turn
    elif deep:
        stats["ai_void_visits"] = stats.get("ai_void_visits", 0) + 1   # C12: an AI arrival in deep space (D-156)
    if ship.id in stats.get("roamers", ()):
        stats["roams"] = stats.get("roams", 0) + 1     # C10: AI roams (CFG-73, D-125); a restock warp is not a roam (D-144)
    stats["warps"].append({"ship": ship.id, "captain": ship.captain_id, "from": [[old_g[0], old_g[1]], [old_s[0], old_s[1]]],
                           "to": [[dest_g[0], dest_g[1]], [dest_s[0], dest_s[1]]], "factor": float(factor), "effective": round(eff, 3)})
    if visible:
        netted = f", effective {eff:.2f} after pull {pull:.2f}" if pull > 0 else f", effective {eff:g}"
        kind = " - deep space: no star, planet or hazard here (D-153)" if deep else ""
        events.append(event("TP-02", "warp", "info",
                            f"{ship.name} warped {here} -> {there}: {distance} sectors at factor {factor:g}{netted}; arrived at cell "
                            f"{cell[0]},{cell[1]} nearest the centre (MV-05){kind}", ["CMD-07", "MV-02", "MV-05", "OUT-02"] + (["D-153"] if deep else [])))
    return True


def follow_active_ships(state: GameState, start: dict[str, tuple], by_ship: dict[str, list[Order]], events: list[dict], stats: dict) -> int:
    """MV-06 / FL-03 / D-124: owned ships that shared the active ship's cell at the start of the turn and had no move or warp
    of their own go where it went; every other owned ship holds position."""
    followed = 0
    for cid in sorted(state.captains):
        cap = state.captains[cid]
        active = state.ships.get(cap.active_ship or "")
        if active is None or active.id not in start or start[active.id] == active.position:
            continue
        for sid in cap.ships:
            other = state.ships.get(sid)
            if other is None or sid == active.id or start.get(sid) != start[active.id]:
                continue
            if any(o.command in ("move", "warp", "escape") for o in by_ship.get(sid, [])):
                continue
            moved_sector = other.sector != active.sector or other.galaxy != active.galaxy
            other.position = active.position
            if moved_sector:
                other.hazard_turns = 0
                other.hazard_key = None
            followed += 1
            if cap.is_player:
                events.append(event("TP-02", "movement", "info", f"{other.name} moves with the {active.name} to {active.cell[0]},{active.cell[1]} (MV-06, FL-03)",
                                    ["MV-06", "FL-03", "D-124"]))
    stats["followed"] = followed
    return followed


def phase_movement(state: GameState, cfg: GameConfig, by_ship: dict[str, list[Order]], events: list[dict], stats: dict) -> None:
    """TP-02: impulse (MV-01, netted by pull), escape (CMD-11) and warp (MV-02...05) for every ship with orders; fleet following (MV-06)."""
    watched = _watched(state)
    start = {sid: s.position for sid, s in state.ships.items()}
    moved_ai = 0
    for sid in sorted(by_ship):
        ship = state.ships.get(sid)
        if ship is None:
            continue
        is_player = ship.captain_id == state.player_id
        visible = is_player or (watched is not None and (ship.galaxy, ship.sector) == watched)
        orders = by_ship[sid]
        warp = next((o for o in orders if o.command == "warp"), None)
        moves = [o for o in orders if o.command in ("move", "escape")]
        for o in orders:
            if o.command not in ("move", "escape", "warp") and o.command not in COMBAT_ORDERS and o.command not in ECONOMY_ORDERS:
                events.append(event("TP-02", "system", "muted", f"{ship.name}: {o.command} orders resolve in a later milestone", ["OV-02b"]))
        moved = False
        if warp is not None:
            if moves and visible:
                events.append(event("TP-02", "movement", "muted",
                                    f"{ship.name}: the warp takes precedence over the queued move, which is dropped (D-109 [ASSUMED])", ["D-109"]))
            moved = resolve_warp(state, cfg, ship, warp, events, stats, visible)
        elif moves:
            moved = resolve_impulse(state, cfg, ship, moves[-1], events, stats, visible)
        if is_player:
            state.mark_visited(ship.galaxy, ship.sector)
            stats["player_moved"] = stats.get("player_moved", False) or moved
        elif moved:
            moved_ai += 1
    follow_active_ships(state, start, by_ship, events, stats)
    pship = state.active_ship()
    if pship is not None:
        state.mark_visited(pship.galaxy, pship.sector)
    stats["ai_ships_moved"] = moved_ai
    # the phase is never silently absent (OB-01 hides AI moves elsewhere; this line says so)
    yours = "you moved" if stats.get("player_moved") else "you held position"
    events.append(event("TP-02", "movement", "muted", f"Movement: {yours}; {moved_ai} AI ship(s) moved across the universe", ["TP-02", "OB-01"]))


# --------------------------------------------------------------------------- TP-03 hazards

def destroy_ship(state: GameState, ship: Ship, hazard: H.Hazard, events: list[dict], stats: dict, visible: bool) -> None:
    """OV-09b / FL-04 / OUT-11 / OUT-16 / D-105: a ship pulled into a star, black hole or neutron star."""
    cause = hazard.cause
    cell = ship.cell
    where = f"{kind_text(cause)} at {hazard.cell[0]},{hazard.cell[1]} in sector {sector_text(ship.galaxy, ship.sector)}"
    stats["destroyed"].append({"ship": ship.id, "captain": ship.captain_id, "cause": cause, "cell": [cell[0], cell[1]]})
    lost = {"ship_class": ship.cls, "position": [[ship.galaxy[0], ship.galaxy[1]], [ship.sector[0], ship.sector[1]], [cell[0], cell[1]]],
            "shield_current": ship.shield_current, "shield_max": ship.shield_max, "hazard": hazard.to_dict(0), "name": ship.name}
    cap_name = state.captains[ship.captain_id].name if ship.captain_id in state.captains else "an unknown captain"
    cap, was_active = state.remove_ship(ship.id)
    if cap is not None and cap.guardian:
        stats["guardians_destroyed"] = stats.get("guardians_destroyed", 0) + 1      # C12
    if cap is not None and cap.is_player and was_active:
        state.game_over_turn = state.turn_no
        stats["game_over"] = {"cause": f"pulled into the {where}", "kind": cause, "cell": [cell[0], cell[1]]}
        stats["player_lost"] = lost
        events.append(event("TP-03", "destroyed", "alert",
                            f"{ship.name} destroyed: pulled into the {where} - game over at turn {state.turn_no}. Type 'new' to start again.",
                            ["OV-09b", "OUT-16", "CMD-19"]))
    elif cap is not None and cap.is_player:
        events.append(event("TP-03", "destroyed", "alert",
                            f"{ship.name} destroyed: pulled into the {where} - ship lost from your fleet", ["FL-04", "OUT-11"]))
    elif visible:
        events.append(event("TP-03", "destroyed", "alert",
                            f"{cap_name}'s {ship.name} was pulled into the {where} - ship lost", ["OUT-11", "D-105"]))
    else:
        stats["ai_lost_elsewhere"] = stats.get("ai_lost_elsewhere", 0) + 1


def cross_wormhole(state: GameState, cfg: GameConfig, ship: Ship, hazard: H.Hazard, events: list[dict], stats: dict, visible: bool) -> None:
    """HZ-05 / ST-04 / CFG-62 / D-114: emerge alive wormhole_exit_distance cells from the partner hole, counter reset."""
    pg, ps, pc = hazard.partner   # type: ignore[misc]
    sector = state.world.sector(pg, ps)
    cell = free_cell_at_distance(sector.grid, pc, cfg.wormhole_exit_distance) if sector is not None else None
    if cell is None:
        destroy_ship(state, ship, hazard, events, stats, visible)   # [ASSUMED] a missing exit is a plain black hole
        return
    old = sector_text(ship.galaxy, ship.sector)
    ship.position = (pg, ps, cell)
    ship.hazard_turns = 0
    ship.hazard_key = None
    dropped = stop(state, [ship.id])              # D-172: a course is a cell of the sector it was plotted in; it ends with the crossing
    if ship.captain_id == state.player_id:
        state.mark_visited(pg, ps)
    stats["wormhole_crossings"] = stats.get("wormhole_crossings", 0) + 1
    if visible or ship.captain_id == state.player_id:
        events.append(event("TP-03", "hazard", "alert",
                            f"{ship.name} was pulled into the wormhole at {hazard.cell[0]},{hazard.cell[1]} in {old} and emerged in sector "
                            f"{sector_text(pg, ps)} at cell {cell[0]},{cell[1]}, {chebyshev(cell, pc)} cells from the partner hole - inside its pull "
                            f"(HZ-05, CFG-62, D-114)", ["HZ-05", "ST-04", "D-114", "OUT-03"]))
    if dropped and ship.captain_id == state.player_id:
        events.append(event("TP-03", "movement", "info",
                            f"{ship.name}: the course plotted in {old} ended with the crossing - set a new one (D-172)", ["CMD-06", "D-98", "D-172"]))


def phase_hazards(state: GameState, cfg: GameConfig, events: list[dict], stats: dict) -> None:
    """TP-03 / HZ-02...09 / D-100: counters, shield drain, destruction and wormhole crossings for every ship."""
    watched = _watched(state)
    in_range = 0
    for sid in sorted(state.ships):
        ship = state.ships.get(sid)
        if ship is None:
            continue
        terrain = state.terrain_of(ship)
        hz = H.strongest(terrain, ship.cell, cfg)
        if hz is None:
            ship.hazard_turns = 0
            ship.hazard_key = None
            continue
        in_range += 1
        key = H.hazard_key(ship.galaxy, ship.sector, hz)
        if ship.hazard_key == key:
            ship.hazard_turns += 1          # D-100: incremented at TP-03 each turn still in range after movement
        else:
            ship.hazard_key = key
            ship.hazard_turns = 1           # HZ-08: a new range starts the count afresh
        drain = H.drain_at(terrain, ship.cell, cfg)
        if drain:
            ship.shield_current = H.apply_drain(ship.shield_current, drain)
        left = hz.turns_left(ship.hazard_turns, cfg)
        is_player = ship.captain_id == state.player_id
        visible = is_player or (watched is not None and (ship.galaxy, ship.sector) == watched)
        if left <= 0:
            if hz.kind == WORMHOLE and hz.partner is not None:
                cross_wormhole(state, cfg, ship, hz, events, stats, visible)
            else:
                destroy_ship(state, ship, hz, events, stats, visible)
            continue
        if visible:
            drained = f"; shields drained by {drain} to {ship.shield_current:g}" if drain else ""
            note = ""
            if is_player and (ship.galaxy, ship.sector) != state.hazard_note_sector:
                state.hazard_note_sector = (ship.galaxy, ship.sector)     # D-127: once per sector entry
                note = (" - planet cells are safe (HZ-07)" if hz.kind == "star"
                        else " - nowhere in this sector is out of its reach, planet cells included (HZ-04, D-173)")
            events.append(event("TP-03", "hazard", "warning",
                                f"{ship.name} is in the pull of the {kind_text(hz.kind)} at {hz.cell[0]},{hz.cell[1]} ({hz.distance} cells): "
                                f"pull {hz.pull:.2f}, {left} turn(s) until pulled in{drained} (HZ-0{2 if hz.kind == 'star' else 4}, D-100){note}",
                                ["OUT-03", "HZ-02", "HZ-04", "D-100", "HZ-07"]))
    elsewhere = stats.get("ai_lost_elsewhere", 0)
    tail = f"; {elsewhere} AI ship(s) lost to hazards elsewhere" if elsewhere else ""
    events.append(event("TP-03", "hazard", "muted",
                        f"Hazards: {in_range} ship(s) inside a pull range, {len(stats['destroyed'])} destroyed{tail}", ["TP-03", "D-105"]))


# --------------------------------------------------------------------------- TP-04 combat

def phase_combat(state: GameState, cfg: GameConfig, rng: random.Random, by_ship: dict[str, list[Order]], events: list[dict], stats: dict) -> None:
    """TP-04 / CM-01...12 / CB-01...04: ``starbour.engine.combat`` does the work; the player's active sector is the watched one.
    Guardians of the ultimate item fire first - after movement, at anything non-guardian in range, CM-10 waived (CM-13, D-158)."""
    EG.guardian_fire_orders(state, cfg, by_ship, stats.setdefault("ai_decisions", []))
    CB.phase_combat(state, cfg, rng, by_ship, events, stats, _watched(state))


# --------------------------------------------------------------------------- TP-05 trade, upgrades & pickup

def _visible(state: GameState, ship, watched: tuple[Coord, Coord] | None) -> bool:
    return ship.captain_id == state.player_id or (watched is not None and (ship.galaxy, ship.sector) == watched)


def _record_trade(state: GameState, res: E.TradeResult, ship, events: list[dict], stats: dict, watched: tuple[Coord, Coord] | None, type_: str) -> None:
    """A resolved buy / sell / barter: the C11 row, the OUT-07 line (player and watched sector), the FR-07 rows."""
    stats["trades"].append(res.row)
    stats["reputation"].extend(res.rep)
    if _visible(state, ship, watched):
        events.append(event("TP-05", type_, "info" if res.ok else "warning", res.text, res.ids))
    with_ = res.row.get("with")
    if not res.ok and with_ and state.planet(with_) is not None and "EF-04" in str(res.row.get("reason") or ""):
        CB.planet_event(stats, with_, "refused_trade", res.row.get("captain", ""))


def resolve_economy_order(state: GameState, cfg: GameConfig, rng: random.Random, cap: Captain, ship: Ship, order: Order, events: list[dict], stats: dict,
                          watched: tuple[Coord, Coord] | None) -> None:
    """One queued economy order at TP-05 (CMD-12, CMD-13, CMD-15, CMD-20); every refusal names its rule (M4 section 6)."""
    turn_no = state.turn_no
    planet = state.planet_at(ship.galaxy, ship.sector, ship.cell)
    if order.command == "buy":
        spec = parse_buy(order.args)
        if spec.item == "ship":
            res = E.resolve_buy(cap, ship, planet, "ship", 1, cfg, turn_no, cls=spec.cls, new_ship_id="pending", ship_name="pending")
            if res.ok:
                cls_spec = cfg.ships[spec.cls]
                sid = state.new_ship_id()
                name = names.unique(names.ship_name, rng, {s.name for s in state.ships.values()})
                new = Ship.of_class(sid, name, cls_spec, cap.id, ship.position)
                state.ships[sid] = new
                cap.ships = [s for s in cap.ships if s != "pending"] + [sid]
                res.row["received"] = {"ship": spec.cls, "id": sid}
                res.text = (f"Bought a {cls_spec.name.capitalize()}, the {name} ({sid}), from {planet.name} for {cfg.prices[f'ship_{spec.cls}']} gold; "
                            f"it joins your fleet here (OUT-07, PRC-05, FL-02)")
                state.touch_planet(planet)
            _record_trade(state, res, ship, events, stats, watched, "trade")
            return
        res = E.resolve_buy(cap, ship, planet, spec.item, spec.count, cfg, turn_no)
        if res.ok and planet is not None:
            state.touch_planet(planet)
        _record_trade(state, res, ship, events, stats, watched, "trade")
    elif order.command == "sell":
        spec = parse_sell(order.args)
        res = E.resolve_sell(cap, ship, planet, spec.item, spec.count, cfg, turn_no)
        if res.ok and planet is not None:
            state.touch_planet(planet)
        _record_trade(state, res, ship, events, stats, watched, "trade")
    elif order.command == "trade":
        spec = parse_trade(order.args)
        holder, their_ship, reason = _counterparty(state, ship, spec.counterparty)
        if reason:
            res = E.TradeResult(False, E.trade_row(cap.id, spec.counterparty, "barter", spec.give, spec.want, accepted=False, reason=reason),
                                f"trade rejected: {reason}", ids=("OUT-07", "CMD-12"))
        else:
            res = E.resolve_barter(cap, ship, holder, their_ship, spec.give, spec.want, cfg, turn_no)
            if res.ok and isinstance(holder, Planet):
                state.touch_planet(holder)
        _record_trade(state, res, ship, events, stats, watched, "trade")
    elif order.command == "upgrade":
        spec = parse_upgrade(order.args)
        res = E.resolve_upgrade(cap, ship, spec.component, spec.element, cfg)
        if res.ok:
            stats["upgrades"].append(res.row)
        if _visible(state, ship, watched):
            events.append(event("TP-05", "upgrade", "info" if res.ok else "warning", res.text, res.ids))
    elif order.command == "pickup":
        element = parse_pickup(order.args)
        sector = state.sector_of(ship)
        stack = I.revealed_stack(sector, ship.cell, element) if sector is not None else None
        if stack is None:
            if _visible(state, ship, watched):
                events.append(event("TP-05", "pickup", "warning", f"pickup rejected: no scanned {element} in cell {ship.cell[0]},{ship.cell[1]} (IT-04, CMD-15)",
                                    ["OUT-10", "CMD-15", "IT-04"]))
            return
        row, rep = I.pickup(sector, cap, stack, cfg)
        state.note_pickup(sector)                       # D-156: a deep-space stack never respawns
        stats["pickups"].append(row)
        if rep is not None:
            stats["reputation"].append(rep)
        if _visible(state, ship, watched):
            bonus = f"; a special item: respect +{cfg.respect_special_item_delta} (FR-08)" if rep else ""
            events.append(event("TP-05", "pickup", "highlight", f"Picked up {stack.units} {stack.element} ({stack.rarity}){bonus} (OUT-10, CMD-15)",
                                ["OUT-10", "CMD-15", "IT-04"] + (["FR-08"] if rep else [])))
        if stack.ultimate and cap.is_player and not cap.master:
            # EG-07 / OUT-15 / D-159: the ultimate item with no guardian left (the CM-13 check sat at submission) - mastery, this turn
            events.append(EG.become_master(state, cfg, cap))
            stats["mastery"] = {"captain": cap.id, "captain_name": cap.name, "item": cfg.ultimate_item_name}


def ai_pickups(state: GameState, cfg: GameConfig, cap: Captain, ship: Ship, stats: dict) -> None:
    """D-144 [ASSUMED]: an AI ship scans its cell and picks up every stack lying there - never the ultimate item (D-158)."""
    sector = state.sector_of(ship)
    if sector is None:
        return
    for item in I.reveal(sector, ship.cell):
        if item.ultimate:
            continue
        row, rep = I.pickup(sector, cap, item, cfg)
        state.note_pickup(sector)
        stats["pickups"].append(row)
        if rep is not None:
            stats["reputation"].append(rep)


def phase_trade(state: GameState, cfg: GameConfig, rng: random.Random, by_ship: dict[str, list[Order]], events: list[dict], stats: dict,
                ai_passive: bool, ai_player: bool | str = False) -> None:
    """TP-05 / CMD-12/13/15/20 / D-144: the queued economy orders (ship-id order), then every AI captain's docking economy and
    automatic pickups - the AI-driven player's too with ``--ai-player trade`` (D-161).  ``--ai passive`` keeps the AI out of the
    economy as it keeps it out of everything else (D-125, D-132)."""
    watched = _watched(state)
    for sid in sorted(by_ship):
        ship = state.ships.get(sid)
        if ship is None:
            continue
        cap = state.captains.get(ship.captain_id)
        if cap is None:
            continue
        for o in by_ship[sid]:
            if o.command in ECONOMY_ORDERS:
                try:
                    resolve_economy_order(state, cfg, rng, cap, ship, o, events, stats, watched)
                except CommandError as e:
                    events.append(event("TP-05", "trade", "error", f"{ship.name}: {o.text()} rejected: {e}", ["OUT-13"]))
    if not ai_passive:
        for cid in sorted(state.captains):
            cap = state.captains[cid]
            if (cap.is_player and ai_player != "trade") or cap.guardian:     # D-158: guardians never trade or pick up
                continue
            for sid in list(cap.ships):
                ship = state.ships.get(sid)
                if ship is None:
                    continue
                ai_pickups(state, cfg, cap, ship, stats)
                if sid != cap.active_ship:
                    continue
                planet = ai.docked_at(ship, cap, state, cfg)       # D-150: docked = a trading planet in the cell or next to it (orbit)
                if planet is not None:
                    stats["reputation"].extend(E.ai_dock(cap, ship, planet, cfg, state.turn_no, stats))
                    for orbit in state.planets_in(ship.galaxy, ship.sector):
                        # [ASSUMED] D-165: every planet in docking orbit of the ship is listed in this turn's snapshot (C11 additive last_docked)
                        if chebyshev(orbit.cell, ship.cell) <= 1 and E.trades_with(orbit, cap, cfg):
                            orbit.last_docked = state.turn_no
                            state.touch_planet(orbit)
                    state.touch_planet(planet)
    econ = stats["ai_economy"]
    accepted = sum(1 for r in stats["trades"] if r.get("accepted"))
    events.append(event("TP-05", "trade", "muted",
                        f"Trade & pickup: {accepted} trade(s) accepted, {len(stats['pickups'])} pickup(s), {len(stats['upgrades'])} upgrade(s); "
                        f"AI: {econ.get('docked', 0)} docked, {econ.get('purchases', 0)} purchase(s), {econ.get('sales', 0)} sale(s), "
                        f"{econ.get('restock_trips', 0)} restock trip(s) started", ["TP-05", "D-144"]))


# --------------------------------------------------------------------------- TP-06 upkeep, mutiny & recharge

def mutiny(state: GameState, cap: Captain, cfg: GameConfig, rng: random.Random, stats: dict) -> list[dict]:
    """SUP-03, SUP-04, SUP-04b, SUP-04c, D-47, D-51, D-52, D-72, D-115, D-129: the crew take the active ship."""
    out: list[dict] = []
    old_ship = state.ships[cap.active_ship]
    others = [s for s in cap.ships if s != old_ship.id and s in state.ships]
    cap.ships = [s for s in cap.ships if s != old_ship.id]
    # the mutineers keep the ship where it is and become a new AI captain (SUP-04c, D-52, D-115)
    mid = state.new_captain_id()
    mutineers = Captain.new(mid, names.captain_name(rng), False, cfg, gold=0, silver=0)   # [ASSUMED] D-93: no coins
    mutineers.ships = [old_ship.id]
    mutineers.active_ship = old_ship.id
    old_ship.captain_id = mid
    old_ship.target = None
    state.captains[mid] = mutineers
    state.queues.pop(old_ship.id, None)
    cap.restock_target = None
    if others:
        here = flatten_cell(old_ship.position, cfg)
        nearest = min(others, key=lambda s: (chebyshev(flatten_cell(state.ships[s].position, cfg), here), s))
        cap.active_ship = nearest
        result, where = "moved", f"moves to the {state.ships[nearest].name}"
    else:
        spec = cfg.ship_class(cfg.mutiny_ship_class)
        sid = state.new_ship_id()
        cell = state.mutiny_cell(old_ship, spec.engine)
        new_ship = Ship.of_class(sid, names.ship_name(rng), spec, cap.id, (old_ship.galaxy, old_ship.sector, cell))
        state.ships[sid] = new_ship
        cap.ships.append(sid)
        cap.active_ship = sid
        placed = f" at {cell[0]},{cell[1]}" + (" (the nearest cell outside every pull range, D-115)" if cell != old_ship.cell else "")
        result, where = "demoted", f"is demoted to a {spec.name.capitalize()}-class ship, the {new_ship.name}{placed}"
    fear_before = cap.fear
    cap.food = cap.water = cfg.mutiny_supplies
    cap.zero_turns = 0
    cap.fear = max(0, cap.fear - cfg.mutiny_fear_delta)
    if cap.is_player:
        state.player_mutinies += 1
    out.append(event("TP-06", "mutiny", "alert",
                     f"Mutiny! The crew seize the {old_ship.name}; {cap.name} {where} with {cfg.mutiny_supplies} food and "
                     f"{cfg.mutiny_supplies} water; fear {fear_before} -> {cap.fear}",
                     ["SUP-03", "SUP-04" if others else "SUP-04b", "OUT-18", "D-115", "D-129"]))
    out.append(event("TP-06", "mutiny", "info", f"The mutineers under {mutineers.name} now captain the {old_ship.name}", ["SUP-04c"]))
    stats.setdefault("mutinies", []).append({"turn_no": state.turn_no, "captain": "player" if cap.is_player else cap.id, "result": result})
    return out


def _consume(cap: Captain) -> None:
    cap.food = max(0, cap.food - 1)
    cap.water = max(0, cap.water - 1)
    if cap.food == 0 or cap.water == 0:
        cap.zero_turns += 1
    else:
        cap.zero_turns = 0


def phase_upkeep(state: GameState, cfg: GameConfig, rng: random.Random, events: list[dict], stats: dict, ai_passive: bool = False) -> None:
    """TP-06 / SUP-01 / SUP-02 / SUP-03 / D-76 / D-144: consumption, warning, zero counter and mutiny for the player and (D-60 lifted)
    every AI captain; ``--ai passive`` keeps the AI on D-60 (no consumption) so a parked opponent never starves [ASSUMED D-150]."""
    cap = state.player
    if cap.master:
        cap.zero_turns = 0          # SUP-05 / D-159: a Master's food and water never fall
        events.append(event("TP-06", "upkeep", "info", f"Upkeep: food {cap.food}, water {cap.water} - a Master's supplies never fall (SUP-05)", ["SUP-05", "EG-07"]))
    else:
        _consume(cap)
        events.append(event("TP-06", "upkeep", "info", f"Upkeep: food {cap.food}, water {cap.water}", ["SUP-01", "CP-07"]))
    if cap.zero_turns > cfg.mutiny_turns_at_zero and cap.active_ship in state.ships:
        events.extend(mutiny(state, cap, cfg, rng, stats))
    else:
        low = min(cap.food, cap.water)
        if low <= cfg.warn_turns:
            if low > 0:
                text = f"Supplies warning: food {cap.food}, water {cap.water} - {low} turn(s) before they run out"
            else:
                text = (f"Supplies warning: food {cap.food}, water {cap.water} - the crew mutiny in "
                        f"{cap.mutiny_countdown(cfg)} turn(s) unless you buy supplies")
            events.append(event("TP-06", "supplies", "warning", text, ["SUP-02", "OUT-17"]))
    if ai_passive:
        return
    watched = _watched(state)
    starving = 0
    for cid in sorted(state.captains):
        other = state.captains.get(cid)
        if other is None or other.is_player or other.guardian:      # D-158: a guardian's supplies are frozen
            continue
        _consume(other)
        if other.zero_turns > cfg.mutiny_turns_at_zero and other.active_ship in state.ships:
            ship = state.ships[other.active_ship]
            rows = mutiny(state, other, cfg, rng, stats)
            if watched is not None and (ship.galaxy, ship.sector) == watched:
                events.extend(rows)
        elif other.zero_turns > 0:
            starving += 1
    if starving:
        events.append(event("TP-06", "upkeep", "muted", f"Upkeep: {starving} AI captain(s) out of food or water (SUP-03, D-144)", ["SUP-03", "D-144"]))


def phase_recharge(state: GameState, cfg: GameConfig, events: list[dict], stats: dict) -> None:
    """TP-06 / CM-05 / SH-03 / CFG-27: shields recharge outside any hazard and outside battle, capped at shield_max - ships and
    damaged planets alike (CM-11)."""
    player_ship = state.active_ship()
    battled = set(stats.get("battled") or ())
    for sid in sorted(state.ships):
        ship = state.ships[sid]
        if ship.hazard_key is not None or ship.shield_current >= ship.shield_max:
            continue
        if sid in battled or state.battle_of_ship(ship) is not None:
            if player_ship is not None and ship.id == player_ship.id:
                events.append(event("TP-06", "shields", "muted", f"Shields hold at {ship.shield_current:g} / {ship.shield_max:g}: no recharge in battle (CM-05)",
                                    ["CM-05", "SH-03"]))
            continue
        before = ship.shield_current
        ship.shield_current = H.recharge(ship.shield_current, ship.shield_max, cfg.shield_recharge)
        if player_ship is not None and ship.id == player_ship.id:
            events.append(event("TP-06", "shields", "info",
                                f"Shields recharge {before:g} -> {ship.shield_current:g} / {ship.shield_max:g} (+{cfg.shield_recharge:g} outside hazards and battle, CM-05)",
                                ["CM-05", "SH-03", "CFG-27"]))
    for pid in sorted(state.touched_planets):
        p = state.world.planets.get(pid)
        if p is None or p.destroyed or p.shield_current >= p.shield_max or pid in battled or state.battle_of_ship(p) is not None:
            continue
        p.shield_current = H.recharge(p.shield_current, p.shield_max, cfg.shield_recharge)
    EG.master_upkeep(state, cfg)      # D-159: a Master's ships back at the caps every turn, levels locked


# --------------------------------------------------------------------------- TP-07 reputation

def phase_reputation(state: GameState, cfg: GameConfig, events: list[dict], stats: dict) -> None:
    """TP-07 / FR-01...10 / LV-01 / LV-05 / OUT-09: apply the rows TP-04 and TP-05 collected; ints clamped 0...100."""
    rows = stats.get("reputation") or []
    applied = 0
    for row in rows:
        cap = state.captains.get(str(row.get("captain")))
        if cap is None or cap.master:       # D-159: a Master's fear and respect are locked at 100 - every delta is ignored
            continue
        delta = R.Delta(cap.id, str(row["rule"]), int(row["fear"]), int(row["respect"]), float(row.get("scale", 1.0)))
        cap.fear, cap.respect = R.apply(cap.fear, cap.respect, delta)
        applied += 1
        if cap.is_player:
            scaled = f" (x {delta.scale:.2f}, LV-03)" if abs(delta.scale - 1.0) > 1e-9 else ""
            events.append(event("TP-07", "reputation", "info",
                                f"{delta.rule}: fear {delta.fear:+d}, respect {delta.respect:+d} -> fear {cap.fear}, respect {cap.respect}{scaled}",
                                ["OUT-09", delta.rule, "LV-03"]))
    events.append(event("TP-07", "reputation", "muted", f"Reputation: {applied} change(s) applied" + ("" if applied else " (FR-10: nothing moves without a battle or a trade)"),
                        ["TP-07", "FR-10"]))


# --------------------------------------------------------------------------- the turn

def resolve_turn(state: GameState, cfg: GameConfig, rng: random.Random, *, ai_player: bool | str = False,
                 ai_passive: bool = False) -> tuple[GameState, list[dict]]:
    """Resolve one turn in the fixed order TP-01...08 (OV-02); ``state.turn_no`` increments first."""
    state.turn_no += 1
    events: list[dict] = []
    stats: dict = {"turn_no": state.turn_no, "orders_executed": {"player": 0, "ai": 0}, "ai_ships_moved": 0,
                   "mutinies": [], "player_moved": False, "warps": [], "destroyed": [], "game_over": None, "player_lost": None,
                   "wormhole_crossings": 0, "battles": [], "reputation": list(state.pending_reputation), "captures": [], "roams": 0,
                   "battles_opened": 0, "ai_vs_ai_opened": 0, "exchanges": 0,
                   "trades": [], "pickups": [], "upgrades": [], "planet_events": [], "planets_destroyed": 0,
                   "ai_economy": {"purchases": 0, "sales": 0, "restock_trips": 0, "docked": 0}, "roamers": set(),
                   "void_visits": False, "ai_void_visits": 0, "guardians_destroyed": 0}
    state.pending_reputation = []
    by_ship = phase_orders(state, cfg, rng, events, stats, ai_player, ai_passive)
    phase_movement(state, cfg, by_ship, events, stats)
    phase_hazards(state, cfg, events, stats)
    phase_combat(state, cfg, rng, by_ship, events, stats)
    phase_trade(state, cfg, rng, by_ship, events, stats, ai_passive, ai_player)
    phase_upkeep(state, cfg, rng, events, stats, ai_passive)
    phase_recharge(state, cfg, events, stats)
    phase_reputation(state, cfg, events, stats)
    EG.phase_endgame(state, cfg, rng, events, stats)      # TP-08 / EG-01...04: eligibility and placement (D-158)
    oe = stats["orders_executed"]
    events.append(event("TP-08", "summary", "info",
                        f"Turn {state.turn_no} resolved: {oe['player']} order(s) from you, {oe['ai']} from AI captains", ["OUT-01"]))
    state.last_stats = stats
    return state, events
