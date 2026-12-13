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
        if (!cells) return [["bad", `Gravity holds you: speed ${num(v.speed)} minus pull ${num(c.pull)} moves no cells. Warp out instead.`]];
        return [["", `${d} cell${d === 1 ? "" : "s"} away, ${cells} cell${cells === 1 ? "" : "s"} a turn: ${Math.ceil(d / cells)} turn${Math.ceil(d / cells) === 1 ? "" : "s"} to arrive.`]];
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
        return k.ok ? [["good", `${k.d} sector${k.d === 1 ? "" : "s"} away; reach at this factor: ${reach}.`]]
                    : [["bad", `${k.d} sectors away is beyond the reach at this factor (${reach}). Raise the factor or pick nearer.`]];
      },
      valid(v, c) { return this.check(v, c).ok; },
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
      label: "Fire", summary: "Attack a ship or planet in this sector after everyone has moved.",
      available(c) {
        if (!c.ship) return "You have no ship.";
        if (!c.deck.fire.length) return "Nothing to fire at in this sector.";
        if (c.ship.torpedoes <= 0 && c.ship.phasers <= 0) return "You have no torpedoes or phasers.";
        return null;
      },
      defaults(c) {
        const t = c.deck.fire.find((f) => f.fighting) || c.deck.fire.find((f) => f.kind === "ship") || c.deck.fire[0];
        return { target: t.id, weapon: "both", n: 1 };
      },
      fields(c) {
        const opts = c.deck.fire.map((f) => [f.id, `${f.name}${f.kind === "planet" ? " (planet)" : `, Captain ${f.captain}`} · ${f.distance} away${f.fighting ? " · in battle" : ""}`]);
        const weapons = [["both", "Torpedo + phasers"], ["torpedo", "Torpedoes"], ["phaser", "Phasers"]].filter(([k]) =>
          k === "both" ? c.ship.torpedoes > 0 && c.ship.phasers > 0 : k === "torpedo" ? c.ship.torpedoes > 0 : c.ship.phasers > 0);
        const f = [{ type: "select", key: "target", label: "Target", options: opts },
                   { type: "seg", key: "weapon", label: "Weapons", options: weapons }];
        f.push({ type: "stepper", key: "n", label: "Torpedoes", min: 1, max: Math.max(1, c.ship.torpedoes), showIf: (v) => v.weapon === "torpedo" });
        return f;
      },
      fix(v, c) {
        const allowed = [c.ship.torpedoes > 0 && c.ship.phasers > 0 && "both", c.ship.torpedoes > 0 && "torpedo", c.ship.phasers > 0 && "phaser"].filter(Boolean);
        if (!allowed.includes(v.weapon)) v.weapon = allowed[0];
        if (!c.deck.fire.some((f) => f.id === v.target)) v.target = c.deck.fire[0].id;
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
        out.push(["", "Ranges are checked after movement, so closing in this turn counts."]);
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
      available(c) { return c.ship ? null : "You have no ship."; },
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
        if (t[0] < 0 || t[1] < 0 || t[0] >= w || t[1] >= h) out.push(["warn", "That runs off the chart edge; you stop at the edge."]);
        return out;
      },
      valid(v) { return v.dx !== 0 || v.dy !== 0; },
      line(v) { return `escape ${signed(v.dx * v.dist)} ${signed(v.dy * v.dist)}`; },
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
          return s ? [["", `${s.gold} gold. The ship joins your fleet here.`]] : [];
        }
        const r = m.items.find((x) => x.item === v.item);
        if (!r) return [];
        const cost = Math.floor(r.buy * v.n + EPS);
        return [[cost > m.wealth && !m.infinite ? "bad" : "", `About ${cost} silver; you have ${m.infinite ? "unlimited" : m.wealth + " silver counting gold"}.`],
                ["", "Paid when the turn ends."]];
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
      available(c) { return c.deck.counterparties.length ? null : "Nobody to barter with: dock on a planet or share a cell with a captain."; },
      defaults(c) {
        const give = Object.keys(c.deck.cargo)[0] || "silver";
        return { who: c.deck.counterparties[0].id, give: [[give, 1]], get: [["food", 10]] };
      },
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
        const a = sum(v.give), b = sum(v.get);
        if (a == null || b == null) return [["", "Resolves at the end of the turn. A fair trade earns respect."]];
        return [[a >= b ? "good" : "warn", `At list prices you give about ${Math.round(a)} silver of goods for about ${Math.round(b)}.` +
                 (a >= b ? "" : " They are likely to refuse unless they like you.")],
                ["", "Resolves at the end of the turn. A fair trade earns respect."]];
      },
      valid(v) { return v.give.length > 0 && v.get.length > 0 && v.give.concat(v.get).every(([i, n]) => i && n > 0); },
      line(v) {
        const b = (rows) => rows.map(([i, n]) => `${i}:${n}`).join(",");
        return `trade ${v.who} give ${b(v.give)} for ${b(v.get)}`;
      },
    },

    upgrade: {
      label: "Upgrade", summary: "Spend one unit of an element to improve part of your ship, up to its cap.",
      available(c) {
        if (!c.ship) return "You have no ship.";
        return c.deck.upgrades.some((u) => u.options.some((o) => o.have > 0)) ? null : "You carry no element that upgrades anything. Scan and pick some up, or buy them.";
      },
      defaults(c) {
        const u = c.deck.upgrades.find((x) => x.options.some((o) => o.have > 0));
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
      line(v) { return `upgrade ${v.comp} with ${v.el}`; },
    },

    pickup: {
      label: "Pick up", summary: "Take an element stack lying in your cell. Stacks show once you have scanned.",
      available(c) { return c.deck.here_items.length ? null : "Nothing scanned in your cell. Stand on a stack and scan first."; },
      defaults(c) { const i = c.deck.here_items[0]; return { el: i.ultimate ? "lodestone" : i.element }; },
      fields(c) {
        return [{ type: "select", key: "el", label: "Stack", options: c.deck.here_items.map((i) => [i.ultimate ? "lodestone" : i.element,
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
    const cells = {};
    for (const k of g.cells || []) if (k.id) cells[k.id] = [k.x, k.y];
    let course = null;
    for (const line of view.orders || []) {
      const m = line.match(/^\d+\.\s+move\s+(\S+)\s+(\S+)/);
      if (m && h.ship) {
        const rel = /^[+-]/.test(m[1]) && /^[+-]/.test(m[2]);
        course = rel ? [h.ship.cell[0] + parseInt(m[1], 10), h.ship.cell[1] + parseInt(m[2], 10)] : [parseInt(m[1], 10), parseInt(m[2], 10)];
      }
    }
    return { view, deck: d, hud: h, ship: h.ship, rules: d.rules || {}, sizes: (d.rules || {}).sizes || {}, fleet: d.fleet || [],
             pull: d.pull || 0, cells, course };
  }

  root.StarbourDeckSpecs = { SPECS, GROUPS, context, cellsPerTurn, warpReach, warpDistance, stepOptions };
})(typeof window !== "undefined" ? window : globalThis);
