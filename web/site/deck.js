/* The command deck: pick a command, fill in only what it needs, see the exact command line it will send.
   Every command still goes through the engine's own parser (the typed console stays for anyone who prefers it).
   SPECS is pure (no DOM): each command says whether it applies right now, what its defaults are, what it will
   cost or do, and the line it builds. web/api/tests/test_deck_lines.py runs SPECS in node and parses every line
   it can build with starbour.commands.parse, so the deck cannot drift from the game's syntax. */
"use strict";

(function (root) {
  // ---------------------------------------------------------------- helpers (pure)
  const num = (n) => (Number.isInteger(n) ? String(n) : String(Math.round(n * 100) / 100));
  const cheb = (a, b) => Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]));
  const signed = (n) => (n >= 0 ? "+" + n : String(n));
  const words = (s) => String(s).replace(/_/g, " ");
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const EPS = 1e-9;

  function cellsPerTurn(speed, engine, pull) {                // movement.impulse_cells (MV-01)
    return Math.max(0, Math.floor(Math.min(speed, engine) - (pull || 0) + EPS));
  }
  function warpReach(factor, r) {                               // movement.warp_reach (MV-02)
    if (factor >= r.warp_anywhere - EPS) return Infinity;
    if (factor <= 0) return 0;
    return factor * Math.pow(r.warp_base, Math.pow(factor / r.warp_anywhere, r.warp_exponent));
  }
  function warpDistance(g1, s1, g2, s2, gsize) {                // movement.warp_distance (MV-02)
    const a = [g1[0] * gsize[0] + s1[0], g1[1] * gsize[1] + s1[1]], b = [g2[0] * gsize[0] + s2[0], g2[1] * gsize[1] + s2[1]];
    return cheb(a, b);
  }
  function stepOptions(max, step) {
    const out = [];
    for (let v = step; v <= max + EPS; v += step) out.push(Math.round(v * 100) / 100);
    if (!out.length || out[out.length - 1] < max - EPS) out.push(max);
    return out;
  }

  // ---------------------------------------------------------------- the commands
  const GROUPS = [
    ["about", "Navigate", ["move", "warp", "stop", "ship"]],
    ["fighting", "Fight", ["fire", "peace", "escape"]],
    ["trading", "Trade", ["buy", "sell", "trade", "upgrade", "pickup"]],
    ["looking", "Look", ["scan", "status", "fleet", "shields", "orders", "help"]],
  ];

  const SPECS = {
    move: {
      label: "Set course", summary: "Fly to a cell in this sector. A long course keeps going each turn until you arrive.",
      available(c) { return c.ship ? null : "You have no ship."; },
      defaults(c) {
        const t = c.course || c.ship.cell;
        return { x: t[0], y: t[1], speed: c.ship.engine, pick: true };
      },
      fields(c) {
        const [w, h] = c.sizes.sector;
        return [{ type: "cell", key: "x", key2: "y", label: "Destination", max: [w - 1, h - 1], pickLevel: "sector" },
                { type: "slider", key: "speed", label: "Speed", min: Math.min(1, c.ship.engine), max: c.ship.engine, step: 0.5, unit: "" }];
      },
      info(v, c) {
        const d = cheb([v.x, v.y], c.ship.cell);
        if (!d) return [["warn", "Tap a cell on the chart, or set x and y."]];
        const cells = cellsPerTurn(v.speed, c.ship.engine, c.pull);
        if (!cells) {
          const faster = cellsPerTurn(c.ship.engine, c.ship.engine, c.pull) > 0;
          const how = faster ? "Raise the speed." : c.hazard && c.hazard.can_warp ? "Warp out instead." : "Only an engine or warp core upgrade will break you free.";
          return [["bad", `Gravity holds you: speed ${num(v.speed)} minus pull ${num(c.pull)} moves no cells. ${how}`]];
        }
        const turns = Math.ceil(d / cells), out = [];
        // a hole's pull changes with distance, so the turns are only an estimate inside one (DQ-05)
        out.push(["", `${d} cell${d === 1 ? "" : "s"} away, ${cells} cell${cells === 1 ? "" : "s"} a turn: ${c.pull && turns > 1 ? "about " : ""}${turns} turn${turns === 1 ? "" : "s"} to arrive.`]);
        const there = c.at(v.x, v.y);
        if (there.includes("black_hole") || there.includes("neutron_star")) out.push(["bad", "That cell is the hole itself. Sailing into it destroys your ship."]);
        else if (there.includes("wormhole")) out.push(["warn", "That is a wormhole: you will come out somewhere else."]);
        else if (there.includes("star")) out.push(["bad", "That cell is a star. It drains your shields and pulls you in, and a heavy one destroys a ship the turn it arrives."]);
        if (c.tradesQueued) out.push(["warn", "You have trades or a pickup queued here. The ship moves first, so they will fail once you leave."]);
        return out;
      },
      valid(v, c) { return cheb([v.x, v.y], c.ship.cell) > 0 && cellsPerTurn(v.speed, c.ship.engine, c.pull) > 0; },
      line(v, c) { return `move ${v.x} ${v.y}` + (v.speed < c.ship.engine - EPS ? ` ${num(v.speed)}` : ""); },
    },

    warp: {
      label: "Warp", summary: "Jump to another sector, in this galaxy or another, in one turn. Higher factors reach further.",
      available(c) { return !c.ship ? "You have no ship." : c.ship.warp <= 0 ? "Your warp core is at 0." : null; },
      defaults(c) {
        const s = c.ship.sector, [gw, gh] = c.sizes.galaxy;
        return { gx: c.ship.galaxy[0], gy: c.ship.galaxy[1], sx: clamp(s[0] + 1, 0, gw - 1) === s[0] ? s[0] - 1 : s[0] + 1, sy: s[1],
                 factor: c.ship.warp, pick: true };
      },
      fields(c) {
        const [uw, uh] = c.sizes.universe, [gw, gh] = c.sizes.galaxy;
        return [{ type: "pair", key: "gx", key2: "gy", label: "Galaxy", max: [uw - 1, uh - 1], pickLevel: "universe" },
                { type: "pair", key: "sx", key2: "sy", label: "Sector", max: [gw - 1, gh - 1], pickLevel: "galaxy" },
                { type: "slider", key: "factor", label: "Warp factor", min: Math.min(1, c.ship.warp), max: c.ship.warp, step: 0.5 }];
      },
      check(v, c) {
        const d = warpDistance(c.ship.galaxy, c.ship.sector, [v.gx, v.gy], [v.sx, v.sy], c.sizes.galaxy);
        const eff = v.factor - (c.pull || 0), reach = eff > 0 ? warpReach(eff, c.rules) : 0;
        return { d, eff, reach, ok: d > 0 && eff > 0 && d <= reach + EPS };
      },
      info(v, c) {
        const k = this.check(v, c);
        if (!k.d) return [["warn", "That is your own sector. Pick another."]];
        if (k.eff <= 0) return [["bad", `Gravity cancels the jump: factor ${num(v.factor)} minus pull ${num(c.pull)} is not above 0.`]];
        const reach = k.reach === Infinity ? "anywhere" : `${num(k.reach)} sectors`;
        const out = this.reachInfo(k, reach, v.factor >= c.ship.warp - EPS);
        if (v.gx !== c.ship.galaxy[0] || v.gy !== c.ship.galaxy[1]) out.push(["", `The galaxy chart shows your own galaxy. In galaxy ${v.gx},${v.gy} only the sector’s coordinates count.`]);
        if (k.ok && c.tradesQueued) out.push(["warn", "You have trades or a pickup queued here. The ship moves first, so they will fail once you leave."]);
        return out;
      },
      reachInfo(k, reach, full) {
        return k.ok ? [["good", `${k.d} sector${k.d === 1 ? "" : "s"} away; reach at this factor: ${reach}.`]]
                    : [["bad", `${k.d} sectors away is beyond your reach ${full ? "at full power" : "at this factor"} (${reach}). ${full ? "Pick a nearer one and go in stages." : "Raise the factor or pick nearer."}`]];
      },
      valid(v, c) { return this.check(v, c).ok; },
      /* The sector of another galaxy that is nearest to the ship: the shortest jump there. */
      nearest(gx, gy, c) {
        const [gw, gh] = c.sizes.galaxy, side = (to, from, own, size) => (to > from ? 0 : to < from ? size - 1 : own);
        return { gx, gy, sx: side(gx, c.ship.galaxy[0], c.ship.sector[0], gw), sy: side(gy, c.ship.galaxy[1], c.ship.sector[1], gh) };
      },
      line(v, c) { return `warp ${v.gx} ${v.gy} ${v.sx} ${v.sy}` + (v.factor < c.ship.warp - EPS ? ` ${num(v.factor)}` : ""); },
    },

    stop: {
      label: "All stop", summary: "Cancel the course of this ship, or of every ship you own.", now: true,
      available(c) { return c.ship ? null : "You have no ship."; },
      defaults() { return { scope: "" }; },
      fields(c) {
        return c.fleet.length > 1 ? [{ type: "seg", key: "scope", label: "Which ships", options: [["", "This ship"], ["all", "Every ship"]] }] : [];
      },
      quick(c) { return c.fleet.length > 1 ? null : "stop"; },
      info() { return [["", "Takes effect at once; the ship stays where it is."]]; },
      line(v) { return v.scope ? "stop all" : "stop"; },
    },

    ship: {
      label: "Switch ship", summary: "Take command of another ship in your fleet. Each ship keeps its own orders.", now: true,
      available(c) { return c.fleet.length > 1 ? null : "You only have one ship."; },
      defaults(c) { const o = c.fleet.find((s) => !s.active); return { id: o ? o.id : "" }; },
      fields(c) {
        return [{ type: "select", key: "id", label: "Ship", options: c.fleet.filter((s) => !s.active).map((s) => [s.id, `${s.name} (${s.class}), ${s.where}`]) }];
      },
      line(v) { return `ship ${v.id}`; },
    },

    fire: {
      label: "Fire", summary: "Attack a ship or planet within reach. Your shots land after everyone has moved.",
      inReach(c) { return c.deck.fire.filter((f) => f.weapons.length); },
      available(c) {
        if (!c.ship) return "You have no ship.";
        if (!c.deck.fire.length) return "Nothing to fire at in this sector.";
        if (c.ship.torpedoes <= 0 && c.ship.phasers <= 0) return "You have no torpedoes or phasers.";
        if (!this.inReach(c).length) {
          const near = c.deck.fire.reduce((a, b) => (b.distance < a.distance ? b : a));
          return `Nothing is in reach. The nearest target, ${near.name}, is ${near.why}.`;
        }
        return null;
      },
      defaults(c) {
        const near = this.inReach(c), t = near.find((f) => f.fighting) || near.find((f) => f.kind === "ship") || near[0];
        return { target: t.id, weapon: "both", n: 1 };
      },
      choices(v, c) {
        const t = c.deck.fire.find((f) => f.id === v.target), w = t ? t.weapons : [];
        return w.length === 2 ? ["both", "torpedo", "phaser"] : w;
      },
      fields(c) {
        const opts = this.inReach(c).map((f) => [f.id, `${f.name}${f.kind === "planet" ? " (planet)" : `, Captain ${f.captain}`} · ${f.distance} away${f.fighting ? " · in battle" : ""}`]);
        const weapons = (v) => [["both", "Torpedo + phasers"], ["torpedo", "Torpedoes"], ["phaser", "Phasers"]].filter(([k]) => this.choices(v, c).includes(k));
        const f = [{ type: "select", key: "target", label: "Target", options: opts },
                   { type: "seg", key: "weapon", label: "Weapons", options: weapons }];
        f.push({ type: "stepper", key: "n", label: "Torpedoes", min: 1, max: Math.max(1, c.ship.torpedoes), showIf: (v) => v.weapon === "torpedo" });
        return f;
      },
      fix(v, c) {
        if (!this.inReach(c).some((f) => f.id === v.target)) v.target = this.defaults(c).target;
        const allowed = this.choices(v, c);
        if (!allowed.includes(v.weapon)) v.weapon = allowed[0];
        v.n = clamp(v.n, 1, Math.max(1, c.ship.torpedoes));
      },
      info(v, c) {
        const t = c.deck.fire.find((f) => f.id === v.target);
        if (!t) return [];
        const out = [];
        if (v.weapon !== "phaser") {
          out.push([t.torpedo_in_range ? "" : "bad", `Torpedoes: ${t.hit_pct}% to hit, ${num(t.torpedo_damage)} damage each, reach ${c.rules.torpedo_range} cells` +
                    (t.torpedo_in_range ? "." : `: out of range at ${t.distance}.`)]);
        }
        if (v.weapon !== "torpedo") {
          out.push([t.phaser_in_range ? "" : "bad", t.phaser_in_range ? `Phasers: always hit, ${num(t.phaser_damage)} damage at distance ${t.distance}.`
                                                                      : `Phasers: reach ${c.rules.phaser_range} cells, out of range at ${t.distance}.`]);
        }
        if (!t.fighting) out.push(["warn", "This starts a fight and costs respect. You will be asked to confirm."]);
        out.push(["", "The target must still be in reach after everyone has moved, or the shot is lost."]);
        return out;
      },
      line(v) {
        if (v.weapon === "torpedo") return `fire torpedo ${v.target} ${v.n}`;
        if (v.weapon === "phaser") return `fire phaser ${v.target}`;
        return `fire ${v.target}`;
      },
    },

    peace: {
      label: "Peace", summary: "Offer peace, or accept or reject the other side’s offer. The side that did not offer wins the loot.",
      available(c) { return c.deck.battle ? null : "You are not in a battle."; },
      defaults(c) { return { action: c.deck.battle.their_offer ? "accept" : "offer" }; },
      fields(c) {
        const b = c.deck.battle, opts = [["offer", "Offer peace"]];
        if (b.their_offer) opts.push(["accept", "Accept their offer"], ["reject", "Reject it"]);
        return [{ type: "seg", key: "action", label: `Battle ${b.id} with ${b.enemy_name}`, options: opts }];
      },
      info(v, c) {
        const b = c.deck.battle;
        if (v.action === "offer") return [["", b.my_offer ? "Your offer is already standing; offering again renews it." : "An offer stands this turn and next."],
                                          ["warn", "If they accept, they are the victor and may take some of your coins and items."]];
        if (v.action === "accept") return [["good", "You are the victor: you take some of their coins and items."]];
        return [["", "Rejecting is free; the battle goes on."]];
      },
      line(v, c) { return `peace ${v.action} ${c.deck.battle.enemy}`; },
    },

    escape: {
      label: "Escape", summary: "Move away to break off a battle. Any move that leaves every enemy’s weapon range ends it.",
      available(c) { return !c.ship ? "You have no ship." : c.ship.battle ? null : "You are not in a battle. Use Set course to move."; },
      defaults(c) {
        const foes = c.deck.fire.filter((f) => f.fighting && f.kind === "ship");
        let dir = [1, 0];
        if (foes.length) {
          const cell = c.cells[foes[0].id];
          if (cell) dir = [Math.sign(c.ship.cell[0] - cell[0]) || 1, Math.sign(c.ship.cell[1] - cell[1])];
        }
        const n = Math.max(1, cellsPerTurn(c.ship.engine, c.ship.engine, c.pull));
        return { dx: dir[0], dy: dir[1], dist: n, speed: c.ship.engine };
      },
      fields(c) {
        return [{ type: "compass", key: "dx", key2: "dy", label: "Direction" },
                { type: "stepper", key: "dist", label: "Cells", min: 1, max: Math.max(c.sizes.sector[0], c.sizes.sector[1]) }];
      },
      target(v, c) { return [c.ship.cell[0] + v.dx * v.dist, c.ship.cell[1] + v.dy * v.dist]; },
      info(v, c) {
        const [w, h] = c.sizes.sector, t = this.target(v, c);
        const out = [["", `Heading for cell ${clamp(t[0], 0, w - 1)}, ${clamp(t[1], 0, h - 1)}; ${cellsPerTurn(c.ship.engine, c.ship.engine, c.pull)} cells a turn.`]];
        if (t[0] < 0 || t[1] < 0 || t[0] >= w || t[1] >= h) out.push(["warn", "The chart ends there, so you stop at its edge."]);
        if (!this.vector(v, c).some(Boolean)) out.push(["bad", "You are already at the edge in that direction."]);
        else if (!cellsPerTurn(c.ship.engine, c.ship.engine, c.pull)) out.push(["bad", "Gravity holds you: this move covers no cells."]);
        return out;
      },
      /* The engine refuses a destination outside the sector, so the vector stops at the edge. */
      vector(v, c) {
        const t = this.target(v, c), [w, h] = c.sizes.sector;
        return [clamp(t[0], 0, w - 1) - c.ship.cell[0], clamp(t[1], 0, h - 1) - c.ship.cell[1]];
      },
      valid(v, c) { return this.vector(v, c).some(Boolean) && cellsPerTurn(c.ship.engine, c.ship.engine, c.pull) > 0; },
      line(v, c) { const [dx, dy] = this.vector(v, c); return `escape ${signed(dx)} ${signed(dy)}`; },
    },

    buy: {
      label: "Buy", summary: "Buy from the planet you are docked at. Paid in silver; gold converts when silver runs out.",
      available(c) {
        const m = c.deck.market;
        if (!m) return "Dock on a planet’s cell first.";
        return m.trades ? null : `${m.name} will not trade with you: your respect is too low.`;
      },
      defaults(c) { return { item: "food", n: 10, cls: (c.deck.market.ships[0] || {}).class || "" }; },
      fields(c) {
        const m = c.deck.market;
        const opts = m.items.filter((r) => r.buy && (r.stock == null || r.stock > 0)).map((r) => [r.item, `${words(r.item)} · ${num(r.buy)} silver each` +
                     (r.stock != null ? ` · ${r.stock} in stock` : "")]);
        if (m.ships.length) opts.push(["ship", "A ship · paid in gold"]);
        return [{ type: "select", key: "item", label: "Item", options: opts },
                { type: "stepper", key: "n", label: "How many", min: 1, max: (v) => this.most(v, c), showIf: (v) => v.item !== "ship" },
                { type: "select", key: "cls", label: "Class", options: m.ships.map((s) => [s.class, `${s.class} · ${s.gold} gold`]), showIf: (v) => v.item === "ship" }];
      },
      most(v, c) {
        const m = c.deck.market, r = m.items.find((x) => x.item === v.item);
        if (!r || !r.buy) return 1;
        const byMoney = m.infinite ? 999 : Math.floor((m.wealth + 1 - EPS) / r.buy);
        return Math.max(1, Math.min(999, r.stock != null ? r.stock : 999, byMoney));
      },
      info(v, c) {
        const m = c.deck.market;
        if (v.item === "ship") {
          const s = m.ships.find((x) => x.class === v.cls);
          if (!s) return [];
          return m.infinite || m.gold >= s.gold ? [["", `${s.gold} gold. The ship joins your fleet here.`]]
                                                : [["bad", `${s.gold} gold, and you have ${m.gold}. Ships are paid for in gold only.`]];
        }
        const r = m.items.find((x) => x.item === v.item);
        if (!r) return [];
        const cost = Math.floor(r.buy * v.n + EPS);
        return [[cost > m.wealth && !m.infinite ? "bad" : "", `About ${cost} silver; you have ${m.infinite ? "unlimited" : m.wealth + " silver counting gold"}.`],
                ["", "Paid when the turn ends, so stay docked until then."]];
      },
      valid(v, c) {
        const m = c.deck.market;
        if (v.item === "ship") { const s = m.ships.find((x) => x.class === v.cls); return !!s && (m.infinite || m.gold >= s.gold); }
        const r = m.items.find((x) => x.item === v.item);
        return !!r && !!r.buy && (r.stock == null || r.stock >= v.n) && (m.infinite || Math.floor(r.buy * v.n + EPS) <= m.wealth);
      },
      fix(v, c) {
        const opts = this.fields(c)[0].options.map((o) => o[0]);
        if (!opts.includes(v.item)) v.item = opts[0];
        if (v._item !== v.item) { v.n = v.item === "food" || v.item === "water" ? 10 : 1; v._item = v.item; }   // a sensible amount per item
        v.n = clamp(v.n, 1, this.most(v, c));
      },
      line(v) { return v.item === "ship" ? `buy ship ${v.cls}` : `buy ${v.item} ${v.n}`; },
    },

    sell: {
      label: "Sell", summary: "Sell to the planet you are docked at. Elements fetch part of their value.",
      available(c) {
        const m = c.deck.market;
        if (!m) return "Dock on a planet’s cell first.";
        if (!m.trades) return `${m.name} will not trade with you: your respect is too low.`;
        return m.items.some((r) => r.sell && r.have > 0) ? null : "You have nothing this planet buys.";
      },
      defaults(c) { const r = c.deck.market.items.find((x) => x.sell && x.have > 0); return { item: r.item, n: 1 }; },
      fields(c) {
        const opts = c.deck.market.items.filter((r) => r.sell && r.have > 0).map((r) => [r.item, `${words(r.item)} · ${num(r.sell)} silver each · you have ${r.have}`]);
        return [{ type: "select", key: "item", label: "Item", options: opts },
                { type: "stepper", key: "n", label: "How many", min: 1, max: (v) => (c.deck.market.items.find((r) => r.item === v.item) || { have: 1 }).have }];
      },
      fix(v, c) {
        const r = c.deck.market.items.find((x) => x.item === v.item && x.have > 0) || c.deck.market.items.find((x) => x.sell && x.have > 0);
        v.item = r.item;
        v.n = clamp(v.n, 1, r.have);
      },
      info(v, c) {
        const r = c.deck.market.items.find((x) => x.item === v.item);
        return r ? [["", `About ${Math.floor(r.sell * v.n + EPS)} silver, paid when the turn ends.`]] : [];
      },
      line(v) { return `sell ${v.item} ${v.n}`; },
    },

    trade: {
      label: "Barter", summary: "Swap goods with the planet or a captain in your cell. They accept if what they get is worth at least what they give.",
      available(c) {
        if (c.deck.counterparties.length) return null;
        const m = c.deck.market;
        return m && !m.trades ? `${m.name} will not trade with you: your respect is too low.` : "Nobody to barter with: dock on a planet or share a cell with a captain.";
      },
      defaults(c) {
        const give = Object.keys(c.deck.cargo)[0] || (c.hud.silver > 0 ? "silver" : c.hud.gold > 0 ? "gold" : "food");
        const who = c.deck.counterparties[0], stock = who.kind === "planet" ? this.stock("food", c) : null;
        return { who: who.id, give: [[give, 1]], get: [["food", clamp(stock == null ? 10 : stock, 1, 10)]] };
      },
      /* What you hold, and what the planet can part with (null = no limit known here; the counterparty's captain keeps theirs to themselves). */
      held(item, c) {
        const h = c.hud;
        if (item === "gold" || item === "silver") return h.infinite ? Infinity : h[item];
        return item === "food" || item === "water" ? h[item] : item === "torpedo" ? c.ship.torpedoes : c.deck.cargo[item] || 0;
      },
      stock(item, c) {
        if (item === "gold" || item === "silver") return 0;
        const r = ((c.deck.market || {}).items || []).find((x) => x.item === item);
        return item === "torpedo" ? null : r ? r.stock || 0 : 0;
      },
      problem(v, c) {
        const sum = (rows) => rows.reduce((m, [i, n]) => ((m[i] = (m[i] || 0) + n), m), {});
        const who = c.deck.counterparties.find((p) => p.id === v.who) || {};
        for (const [i, n] of Object.entries(sum(v.give))) if (this.held(i, c) < n) return `You have ${this.held(i, c)} ${words(i)}, not ${n}.`;
        if (who.kind === "planet") {
          for (const [i, n] of Object.entries(sum(v.get))) {
            const s = this.stock(i, c);
            if (s != null && s < n) return i === "gold" || i === "silver" ? `${who.name} holds no coins. Sell to it instead.` : `${who.name} has ${s} ${words(i)}, not ${n}.`;
          }
        }
        return null;
      },
      fix(v, c) { if (!c.deck.counterparties.some((p) => p.id === v.who)) v.who = c.deck.counterparties[0].id; },
      goods(c) { return ["food", "water", "torpedo", "gold", "silver", ...c.deck.elements.map((e) => e.name)]; },
      fields(c) {
        return [{ type: "select", key: "who", label: "With", options: c.deck.counterparties.map((p) => [p.id, p.name]) },
                { type: "bundle", key: "give", label: "You give", goods: this.goods(c) },
                { type: "bundle", key: "get", label: "You ask for", goods: this.goods(c) }];
      },
      value(item, c) {                                         // economy.list_unit_value (D-148 (2))
        const v = (c.deck.list_values || {})[item];
        return v == null ? null : v;
      },
      info(v, c) {
        const sum = (rows) => rows.reduce((t, [i, n]) => (t == null || this.value(i, c) == null ? null : t + this.value(i, c) * n), 0);
        const wrong = this.problem(v, c);
        if (wrong) return [["bad", wrong]];
        const a = sum(v.give), b = sum(v.get), who = c.deck.counterparties.find((p) => p.id === v.who) || {};
        const end = ["", "Resolves at the end of the turn. A fair trade earns respect."];
        if (a == null || b == null) return [end];
        const wants = b * (who.factor == null ? 1 : who.factor);            // economy.resolve_barter: accepted when a >= b x factor (TR-06)
        return [[a + EPS >= wants ? "good" : "warn", `At list prices you give about ${Math.round(a)} silver of goods for about ${Math.round(b)}. ` +
                 (a + EPS >= wants ? (who.kind === "captain" ? "They will accept if they hold that much, which only they know." : "They will accept.") : `They will refuse: they want goods worth ${Math.ceil(wants - EPS)}.`)], end];
      },
      valid(v, c) { return v.give.length > 0 && v.get.length > 0 && v.give.concat(v.get).every(([i, n]) => i && n > 0) && !this.problem(v, c); },
      line(v) {
        const b = (rows) => rows.map(([i, n]) => `${i}:${n}`).join(",");
        return `trade ${v.who} give ${b(v.give)} for ${b(v.get)}`;
      },
    },

    upgrade: {
      label: "Upgrade", summary: "Spend one unit of an element to improve part of your ship, up to its cap.",
      room(u) { return u.cap == null || u.current < u.cap - EPS; },
      available(c) {
        if (!c.ship) return "You have no ship.";
        return c.deck.upgrades.some((u) => u.options.some((o) => o.have > 0)) ? null : "You carry no element that upgrades anything. Scan and pick some up, or buy them.";
      },
      defaults(c) {
        const useful = c.deck.upgrades.filter((x) => x.options.some((o) => o.have > 0));
        const u = useful.find((x) => this.room(x)) || useful[0];
        return { comp: u.component, el: u.options.find((o) => o.have > 0).element };
      },
      fields(c) {
        const comps = c.deck.upgrades.filter((u) => u.options.some((o) => o.have > 0)).map((u) =>
          [u.component, `${u.component} · now ${num(u.current)}${u.cap != null ? ` of ${num(u.cap)}` : ""}`]);
        return [{ type: "select", key: "comp", label: "Part", options: comps },
                { type: "select", key: "el", label: "Using", options: (v) => (c.deck.upgrades.find((u) => u.component === v.comp) || { options: [] }).options
                    .filter((o) => o.have > 0).map((o) => [o.element, `${words(o.element)} · +${num(o.amount)} · you have ${o.have}`]) }];
      },
      fix(v, c) {
        const u = c.deck.upgrades.find((x) => x.component === v.comp);
        if (!u || !u.options.some((o) => o.element === v.el && o.have > 0)) v.el = (u.options.find((o) => o.have > 0) || {}).element;
      },
      info(v, c) {
        const u = c.deck.upgrades.find((x) => x.component === v.comp), o = u && u.options.find((x) => x.element === v.el);
        if (!o) return [];
        const after = u.cap != null ? Math.min(u.cap, u.current + o.amount) : u.current + o.amount;
        if (u.cap != null && u.current >= u.cap - EPS) return [["bad", `${v.comp} is already at its cap of ${num(u.cap)}.`]];
        return [["good", `${v.comp}: ${num(u.current)} → ${num(after)}${u.cap != null && after >= u.cap - EPS ? " (the cap)" : ""}, at the end of the turn.`]];
      },
      valid(v, c) { const u = c.deck.upgrades.find((x) => x.component === v.comp); return !!u && !!v.el && this.room(u); },    // at the cap the element would be wasted
      line(v) { return `upgrade ${v.comp} with ${v.el}`; },
    },

    pickup: {
      label: "Pick up", summary: "Take an element stack lying in your cell. Stacks show once you have scanned.",
      available(c) {
        if (!c.deck.here_items.length) return "Nothing scanned in your cell. Stand on a stack and scan first.";
        return c.deck.here_items.every((i) => i.guarded) ? "The Lodestone’s guardians still hold this sector. Defeat them first." : null;
      },
      defaults(c) { const i = c.deck.here_items.find((x) => !x.guarded); return { el: i.ultimate ? "lodestone" : i.element }; },
      fields(c) {
        return [{ type: "select", key: "el", label: "Stack", options: c.deck.here_items.filter((i) => !i.guarded).map((i) => [i.ultimate ? "lodestone" : i.element,
                  `${words(i.element)} × ${i.units}${i.special ? " · special" : ""}${i.ultimate ? " · the Lodestone" : ""}`]) }];
      },
      line(v) { return `pickup ${v.el}`; },
    },

    scan: { label: "Scan", now: true, quick: () => "scan" },
    status: { label: "Status", now: true, quick: () => "status" },
    fleet: { label: "Fleet", now: true, quick: () => "fleet" },
    shields: { label: "Shields", now: true, quick: () => "shields" },
    orders: { label: "Orders", now: true, quick: () => "orders" },
    help: { label: "All commands", now: true, quick: () => "help" },
  };

  /* The context every spec reads: the server's view, flattened. */
  function context(view) {
    const d = view.deck || {}, h = view.hud || {}, g = view.grid || {};
    const cells = {}, kinds = {};
    for (const k of g.cells || []) {
      for (const t of [k, ...(k.under || [])]) if (t.id) cells[t.id] = [k.x, k.y];
      kinds[k.x + "," + k.y] = [k, ...(k.under || [])].map((t) => t.kind);
    }
    for (const f of ((view.targets || {}).ships || [])) cells[f.id] = f.cell;                  // known on every chart level, not only the sector's
    const tradesQueued = (view.orders || []).some((o) => /^\d+\.\s+(buy|sell|trade|pickup)\b/.test(o));
    return { view, deck: d, hud: h, ship: h.ship, rules: d.rules || {}, sizes: (d.rules || {}).sizes || {}, fleet: d.fleet || [],
             pull: d.pull || 0, hazard: h.ship ? h.ship.hazard : null, cells, at: (x, y) => kinds[x + "," + y] || [], tradesQueued,
             course: view.course ? view.course.cell : null };
  }

  root.StarbourDeckSpecs = { SPECS, GROUPS, context, cellsPerTurn, warpReach, warpDistance, stepOptions };
})(typeof window !== "undefined" ? window : globalThis);
