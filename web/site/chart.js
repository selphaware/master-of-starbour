/* The star chart: T2 Grid drawn on a canvas. The server sends each cell's kind (web/api/starbour_web/viewmodel.py);
   this file only decides how a kind looks. Three levels: sector (24 x 24 cells), galaxy (sectors), universe (galaxies).
   A cell's "under" list holds what its top glyph would hide (D-171): planets and stars are always drawn, and a ship
   that shares their cell stands beside them in orbit, so a planet never vanishes under a ship. */
"use strict";

(function () {
  const COL = {
    bg0: "#071030", bg1: "#040818", line: "rgba(56,220,230,0.10)", lineStrong: "rgba(56,220,230,0.22)", label: "rgba(141,154,194,0.75)",
    lantern: "#ffb547", teal: "#38dce6", star: "#e8ecff", mist: "#8d9ac2", signal: "#ff4d6a", nebula: "#9b7bff", kelp: "#5be49b",
    ai: "#ff9b4a", item: "#ffd84a", itemSpecial: "#fff4a8", refuse: "#ff6a3d",
  };
  const STAR_COLOURS = { red: "#ff6b5a", orange: "#ffa14a", yellow: "#ffe066", "yellow-white": "#fff2b0", white: "#ffffff",
                         "blue-white": "#cfe3ff", blue: "#7fb2ff" };
  const TINTS = { black_hole: "rgba(255,60,60,0.16)", wormhole: "rgba(155,123,255,0.18)", neutron_star: "rgba(232,110,255,0.15)", star: "rgba(255,190,60,0.20)" };
  const NAMES = { star: "Star", planet: "Planet", black_hole: "Black hole", neutron_star: "Neutron star", wormhole: "Wormhole", item: "Item (scanned)",
                  item_special: "Special item", ship_active: "Your ship", ship_owned: "Your fleet", ship_ai: "Captain’s ship", ship_ai_battle: "Enemy in battle" };
  const BODIES = new Set(["planet", "star", "black_hole", "neutron_star", "wormhole"]);
  const ORBIT = 0.32, ORBIT_SCALE = 0.8;      // a ship on a body's cell: how far up and right of centre (in cells), and how large
  const GLIDE_MS = 750;                       // the ship sails to its new cell when a turn resolves
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---------------------------------------------------------------- glyph painters (cx, cy = centre; r = half a cell)
  function glow(ctx, x, y, r, colour, alpha) {
    const g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, colour);
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.globalAlpha = alpha;
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill();
    ctx.globalAlpha = 1;
  }

  function chevron(ctx, x, y, r, up, fill, stroke) {
    const h = r * 0.95, w = r * 0.78, dir = up ? -1 : 1;
    ctx.beginPath();
    ctx.moveTo(x, y + dir * h);
    ctx.lineTo(x + w, y - dir * h * 0.75);
    ctx.lineTo(x, y - dir * h * 0.3);
    ctx.lineTo(x - w, y - dir * h * 0.75);
    ctx.closePath();
    ctx.fillStyle = fill; ctx.fill();
    if (stroke) { ctx.lineWidth = Math.max(1, r * 0.12); ctx.strokeStyle = stroke; ctx.stroke(); }
  }

  const paint = {
    star(ctx, x, y, r, c) {
      const col = STAR_COLOURS[c.colour] || "#ffe066";
      glow(ctx, x, y, r * 1.6, col, 0.55);
      ctx.strokeStyle = col; ctx.lineWidth = Math.max(1, r * 0.1);
      ctx.beginPath(); ctx.moveTo(x - r, y); ctx.lineTo(x + r, y); ctx.moveTo(x, y - r); ctx.lineTo(x, y + r); ctx.stroke();
      ctx.fillStyle = "#fff"; ctx.beginPath(); ctx.arc(x, y, r * 0.32, 0, Math.PI * 2); ctx.fill();
    },
    planet(ctx, x, y, r, c) {
      const col = c.hostile ? COL.refuse : COL.kelp;
      const g = ctx.createRadialGradient(x - r * 0.25, y - r * 0.25, r * 0.05, x, y, r * 0.6);
      g.addColorStop(0, "#ffffff"); g.addColorStop(0.25, col); g.addColorStop(1, "rgba(5,8,22,0.9)");
      ctx.fillStyle = g; ctx.beginPath(); ctx.arc(x, y, r * 0.55, 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = col; ctx.lineWidth = Math.max(1, r * 0.09);
      ctx.beginPath(); ctx.ellipse(x, y, r * 0.95, r * 0.32, -0.35, 0, Math.PI * 2); ctx.stroke();
    },
    black_hole(ctx, x, y, r) {
      glow(ctx, x, y, r * 1.5, "#ff3c3c", 0.5);
      ctx.strokeStyle = "#ff7a59"; ctx.lineWidth = Math.max(1.5, r * 0.18);
      ctx.beginPath(); ctx.ellipse(x, y, r * 0.85, r * 0.42, 0.4, 0, Math.PI * 2); ctx.stroke();
      ctx.fillStyle = "#000"; ctx.beginPath(); ctx.arc(x, y, r * 0.42, 0, Math.PI * 2); ctx.fill();
    },
    neutron_star(ctx, x, y, r) {
      glow(ctx, x, y, r * 1.4, "#e86eff", 0.6);
      ctx.fillStyle = "#fff"; ctx.beginPath();
      for (let i = 0; i < 8; i++) {
        const a = i * Math.PI / 4, rr = i % 2 ? r * 0.22 : r * 0.9;
        ctx.lineTo(x + Math.cos(a) * rr, y + Math.sin(a) * rr);
      }
      ctx.closePath(); ctx.fill();
    },
    wormhole(ctx, x, y, r) {
      glow(ctx, x, y, r * 1.4, COL.nebula, 0.55);
      ctx.strokeStyle = "#c9b8ff"; ctx.lineWidth = Math.max(1, r * 0.1);
      ctx.beginPath();
      for (let t = 0; t < 14; t += 0.2) {
        const rr = r * 0.9 * (1 - t / 14);
        ctx.lineTo(x + Math.cos(t) * rr, y + Math.sin(t) * rr);
      }
      ctx.stroke();
    },
    item(ctx, x, y, r) {
      ctx.fillStyle = COL.item; ctx.beginPath();
      ctx.moveTo(x, y - r * 0.55); ctx.lineTo(x + r * 0.4, y); ctx.lineTo(x, y + r * 0.55); ctx.lineTo(x - r * 0.4, y); ctx.closePath(); ctx.fill();
    },
    item_special(ctx, x, y, r) {
      glow(ctx, x, y, r * 1.3, COL.itemSpecial, 0.6);
      paint.item(ctx, x, y, r * 1.2);
      ctx.fillStyle = "#fff"; ctx.beginPath(); ctx.arc(x, y, r * 0.12, 0, Math.PI * 2); ctx.fill();
    },
    ship_active(ctx, x, y, r) { glow(ctx, x, y, r * 1.5, COL.lantern, 0.45); chevron(ctx, x, y, r * 0.85, true, COL.lantern, "#fff3d6"); },
    ship_owned(ctx, x, y, r) { chevron(ctx, x, y, r * 0.75, true, "rgba(56,220,230,0.25)", COL.teal); },
    ship_ai(ctx, x, y, r) { chevron(ctx, x, y, r * 0.75, false, COL.ai, null); },
    ship_ai_battle(ctx, x, y, r) { glow(ctx, x, y, r * 1.4, COL.signal, 0.45); chevron(ctx, x, y, r * 0.8, false, COL.signal, "#ffd0d8"); },
  };

  function legendIcon(kind, extra) {
    const c = document.createElement("canvas");
    const d = window.devicePixelRatio || 1;
    c.width = c.height = 16 * d;
    const ctx = c.getContext("2d");
    ctx.scale(d, d);
    if (kind === "tint") { ctx.fillStyle = TINTS.black_hole; ctx.fillRect(1, 1, 14, 14); ctx.strokeStyle = COL.signal; ctx.strokeRect(1.5, 1.5, 13, 13); }
    else if (kind === "course") { ctx.strokeStyle = COL.lantern; ctx.setLineDash([2, 2]); ctx.beginPath(); ctx.moveTo(1, 14); ctx.lineTo(15, 2); ctx.stroke(); }
    else if (kind === "sector") { ctx.fillStyle = extra || "rgba(141,154,194,0.5)"; ctx.fillRect(4, 4, 8, 8); }
    else if (kind === "here") { ctx.fillStyle = COL.lantern; ctx.beginPath(); ctx.moveTo(8, 1); ctx.lineTo(15, 8); ctx.lineTo(8, 15); ctx.lineTo(1, 8); ctx.fill(); }
    else if (kind === "galaxy") { drawGalaxy(ctx, 8, 8, 7, false); }
    else if (paint[kind]) paint[kind](ctx, 8, 8, 7, extra || {});
    return c;
  }

  function drawGalaxy(ctx, x, y, r, here) {
    const col = here ? COL.lantern : "rgba(200,210,255,0.85)";
    glow(ctx, x, y, r * 1.2, col, here ? 0.5 : 0.25);
    ctx.strokeStyle = col; ctx.lineWidth = Math.max(1, r * 0.12);
    for (let arm = 0; arm < 2; arm++) {
      ctx.beginPath();
      for (let t = 0; t < 5; t += 0.15) {
        const rr = r * 0.95 * (t / 5), a = t * 1.25 + arm * Math.PI;
        ctx.lineTo(x + Math.cos(a) * rr, y + Math.sin(a) * rr * 0.6);
      }
      ctx.stroke();
    }
    ctx.fillStyle = "#fff"; ctx.beginPath(); ctx.arc(x, y, r * 0.16, 0, Math.PI * 2); ctx.fill();
  }

  // ---------------------------------------------------------------- the chart
  class Chart {
    constructor(canvas, opts) {
      this.canvas = canvas;
      this.opts = opts || {};
      this.grid = null;
      this.course = null;
      this.focus = null;
      this.hover = null;
      this.ping = 0;
      this.preview = null;           // { level, cell } - where the command being built will take the ship
      this.layer = document.createElement("canvas");
      canvas.addEventListener("mousemove", (e) => this.onMove(e));
      canvas.addEventListener("mouseleave", () => { this.hover = null; this.opts.onHover && this.opts.onHover(null); });
      canvas.addEventListener("click", (e) => { const c = this.cellAt(e); if (c) this.pick(c, e); });
      canvas.addEventListener("keydown", (e) => this.onKey(e));
      new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
      const loop = (t) => { this.frame(t); requestAnimationFrame(loop); };
      requestAnimationFrame(loop);
    }

    set(grid, course) {
      const was = this.grid, moved = was && grid && was.turn !== grid.turn;
      this.grid = grid;
      this.course = course || null;
      this.glide = null;
      if (moved && !reduced) {
        const same = (a, b) => a && b && a[0] === b[0] && a[1] === b[1];
        const sailed = was.level === "sector" && grid.level === "sector" && was.ship && grid.ship && grid.turn === was.turn + 1 &&
                       same(was.galaxy, grid.galaxy) && same(was.sector, grid.sector) && !same(was.ship, grid.ship);
        if (sailed) this.glide = { from: this.berth(was), t0: performance.now() };
        this.ping = performance.now() + (sailed ? GLIDE_MS : 0);
      }
      this.focus = null;
      this.resize(true);
    }

    dims() {
      const g = this.grid;
      return g ? g.size : [24, 24];
    }

    resize(force) {
      const box = this.canvas.parentElement.getBoundingClientRect();
      const narrow = window.innerWidth <= 960;
      const side = Math.max(240, Math.floor(narrow ? box.width : Math.min(box.width, box.height)));
      const d = window.devicePixelRatio || 1;
      if (!force && this.side === side && this.dpr === d) return;
      this.side = side; this.dpr = d;
      for (const c of [this.canvas, this.layer]) { c.width = side * d; c.height = side * d; }
      this.canvas.style.width = side + "px"; this.canvas.style.height = side + "px";
      this.drawLayer();
    }

    geometry() {
      const [w, h] = this.dims();
      const pad = Math.round(this.side * 0.055);
      const cell = (this.side - pad - 6) / Math.max(w, h);
      return { w, h, pad, cell, x0: pad, y0: pad };
    }

    cellAt(e) {
      if (!this.grid) return null;
      const rect = this.canvas.getBoundingClientRect();
      const g = this.geometry();
      const x = Math.floor((e.clientX - rect.left - g.x0) / g.cell), y = Math.floor((e.clientY - rect.top - g.y0) / g.cell);
      if (x < 0 || y < 0 || x >= g.w || y >= g.h) return null;
      return [x, y];
    }

    centre(x, y) {
      const g = this.geometry();
      return [g.x0 + (x + 0.5) * g.cell, g.y0 + (y + 0.5) * g.cell];
    }

    /* Where the player's ship is drawn, in cells: the middle of its cell, or to its upper right when it shares the cell with a
       planet, a star or another ship (which then stands to the upper left). */
    berth(g) {
      const c = (g.cells || []).find((k) => k.kind === "ship_active");
      const orbit = !!(c && (c.under || []).some((u) => BODIES.has(u.kind) || u.kind.startsWith("ship_")));
      return { x: g.ship[0] + (orbit ? ORBIT : 0), y: g.ship[1] - (orbit ? ORBIT : 0), scale: orbit ? ORBIT_SCALE : 1 };
    }

    /* Everything in a cell, top first. */
    static things(cell) { return cell ? [cell, ...(cell.under || []).slice().reverse()] : []; }

    static nameOf(c) {
      if (c.kind === "planet") return `Planet ${c.name}${c.hostile ? " (will not trade)" : ""}`;
      if (c.kind === "ship_active") return `Your ship, the ${c.name}`;
      if (c.kind.startsWith("ship_")) return `${c.name}, ${c.class}${c.captain ? ", Captain " + c.captain : ""}`;
      if (c.kind === "star") return `${(c.colour || "").replace("-", " ")} star`.trim().replace(/^./, (m) => m.toUpperCase());
      if (c.kind.startsWith("item") && c.name) return `${NAMES[c.kind]}: ${c.name}`;
      return NAMES[c.kind] || c.kind;
    }

    describe(x, y) {
      const g = this.grid;
      if (!g) return null;
      if (g.level === "sector") {
        const c = (g.cells || []).find((k) => k.x === x && k.y === y);
        const all = Chart.things(c);
        const also = all.slice(1).map((k) => Chart.nameOf(k));
        return { title: c ? Chart.nameOf(c) : "Empty space", sub: `cell ${x}, ${y}${also.length ? `. Also here: ${also.join("; ")}` : ""}`, cell: c || null, all };
      }
      if (g.level === "galaxy") {
        const has = (lst) => (lst || []).some((v) => v[0] === x && v[1] === y);
        const here = g.here && g.here[0] === x && g.here[1] === y;
        let what = has(g.sectors) ? "Star system" : "Deep space";
        if (here) what = "Your sector";
        const notes = [has(g.visited) ? "visited" : "not visited", has(g.hazards) ? "hazard known" : ""].filter(Boolean).join(", ");
        return { title: what, sub: `sector ${x}, ${y} · ${notes}` };
      }
      const here = g.here && g.here[0] === x && g.here[1] === y;
      const gal = (g.galaxies || []).some((v) => v[0] === x && v[1] === y);
      return { title: here ? "Your galaxy" : gal ? "Galaxy" : "Empty", sub: `galaxy ${x}, ${y}` };
    }

    onMove(e) {
      const c = this.cellAt(e);
      if (!c) { this.hover = null; this.opts.onHover && this.opts.onHover(null); return; }
      this.hover = c;
      const rect = this.canvas.getBoundingClientRect();
      this.opts.onHover && this.opts.onHover(this.describe(c[0], c[1]), e.clientX - rect.left, e.clientY - rect.top);
    }

    onKey(e) {
      if (!this.grid) return;
      const [w, h] = this.dims();
      const start = this.focus || (this.grid.ship || this.grid.here || [0, 0]);
      const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (d) {
        e.preventDefault();
        this.focus = [Math.min(w - 1, Math.max(0, start[0] + d[0])), Math.min(h - 1, Math.max(0, start[1] + d[1]))];
        const [px, py] = this.centre(this.focus[0], this.focus[1]);
        this.opts.onHover && this.opts.onHover(this.describe(this.focus[0], this.focus[1]), px, py);
      } else if ((e.key === "Enter" || e.key === " ") && this.focus) {
        e.preventDefault();
        const [px, py] = this.centre(this.focus[0], this.focus[1]);
        this.pick(this.focus, null, px, py);
      }
    }

    pick(c, e, px, py) {
      const rect = this.canvas.getBoundingClientRect();
      const x = e ? e.clientX - rect.left : px, y = e ? e.clientY - rect.top : py;
      this.opts.onPick && this.opts.onPick(this.grid.level, c[0], c[1], this.describe(c[0], c[1]), x, y);
    }

    // ------------------------------------------------------------ static layer (redrawn when the data changes)
    drawLayer() {
      const ctx = this.layer.getContext("2d");
      const d = this.dpr || 1;
      ctx.setTransform(d, 0, 0, d, 0, 0);
      const S = this.side;
      ctx.clearRect(0, 0, S, S);
      const bg = ctx.createRadialGradient(S * 0.5, S * 0.45, S * 0.05, S * 0.5, S * 0.5, S * 0.75);
      bg.addColorStop(0, COL.bg0); bg.addColorStop(1, COL.bg1);
      ctx.fillStyle = bg; ctx.fillRect(0, 0, S, S);
      const g = this.grid;
      if (!g) return;
      const G = this.geometry();
      this.drawFrame(ctx, G);
      if (g.level === "sector") this.drawSector(ctx, G);
      else if (g.level === "galaxy") this.drawGalaxyLevel(ctx, G);
      else this.drawUniverse(ctx, G);
    }

    drawFrame(ctx, G) {
      const { w, h, cell, x0, y0 } = G;
      // faint chart dust so empty space never looks broken
      let seed = (this.grid.turn || 1) * 7919 + w * 31;
      const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
      ctx.fillStyle = "rgba(232,236,255,0.5)";
      for (let i = 0; i < w * h * 0.35; i++) ctx.fillRect(x0 + rnd() * w * cell, y0 + rnd() * h * cell, 1, 1);
      ctx.lineWidth = 1;
      for (let i = 0; i <= w; i++) {
        ctx.strokeStyle = i % 6 === 0 ? COL.lineStrong : COL.line;
        ctx.beginPath(); ctx.moveTo(Math.round(x0 + i * cell) + 0.5, y0); ctx.lineTo(Math.round(x0 + i * cell) + 0.5, y0 + h * cell); ctx.stroke();
      }
      for (let j = 0; j <= h; j++) {
        ctx.strokeStyle = j % 6 === 0 ? COL.lineStrong : COL.line;
        ctx.beginPath(); ctx.moveTo(x0, Math.round(y0 + j * cell) + 0.5); ctx.lineTo(x0 + w * cell, Math.round(y0 + j * cell) + 0.5); ctx.stroke();
      }
      const fs = Math.max(8, Math.min(12, cell * 0.42));
      ctx.font = `400 ${fs}px "Starbour Mono", monospace`;
      ctx.fillStyle = COL.label; ctx.textAlign = "center"; ctx.textBaseline = "middle";
      const step = cell < 16 ? 2 : 1;
      for (let i = 0; i < w; i += step) ctx.fillText(String(i), x0 + (i + 0.5) * cell, y0 * 0.5);
      ctx.textAlign = "right";
      for (let j = 0; j < h; j += step) ctx.fillText(String(j), x0 - 5, y0 + (j + 0.5) * cell);
    }

    drawSector(ctx, G) {
      const g = this.grid, { w, h, cell, x0, y0 } = G, r = cell * 0.45;
      if (g.no_ship) return;
      if (g.tint) {
        const src = (g.cells || []).find((k) => k.kind === g.tint);
        const [cx, cy] = src ? this.centre(src.x, src.y) : this.centre(w / 2, h / 2);
        const grad = ctx.createRadialGradient(cx, cy, cell, cx, cy, w * cell);
        grad.addColorStop(0, TINTS[g.tint].replace(/[\d.]+\)$/, "0.32)")); grad.addColorStop(1, TINTS[g.tint]);
        ctx.fillStyle = grad; ctx.fillRect(x0, y0, w * cell, h * cell);
      }
      ctx.fillStyle = TINTS.star;
      for (const [x, y] of g.star_tints || []) ctx.fillRect(x0 + x * cell + 1, y0 + y * cell + 1, cell - 1, cell - 1);
      if (g.deep) {
        ctx.fillStyle = "rgba(141,154,194,0.35)";
        for (let x = 0; x < w; x += 3) for (let y = 0; y < h; y += 3) ctx.fillRect(x0 + (x + 0.5) * cell, y0 + (y + 0.5) * cell, 1.5, 1.5);
      }
      if (this.course) this.drawCourse(ctx, G);
      for (const c of g.cells || []) {
        const [px, py] = this.centre(c.x, c.y);
        const all = [...(c.under || []), c];
        const body = all.find((k) => BODIES.has(k.kind)), loose = all.filter((k) => k !== body && !k.kind.startsWith("ship_"));
        const ships = all.filter((k) => k.kind.startsWith("ship_") && k.kind !== "ship_active");
        if (body) paint[body.kind](ctx, px, py, r, body);
        // an item sharing its cell sits low and left, so neither hides the other
        if (loose.length) { const tuck = all.length > 1 ? cell * 0.26 : 0; const top = loose[loose.length - 1]; (paint[top.kind] || paint.item)(ctx, px - tuck, py + tuck, tuck ? r * 0.75 : r, top); }
        if (ships.length) {
          const top = ships[ships.length - 1], mine = c.kind === "ship_active", o = body || mine ? cell * ORBIT : 0;
          paint[top.kind](ctx, px + (mine ? -o : o), py - o, o ? r * ORBIT_SCALE : r, top);
          if (ships.length > 1) {
            ctx.font = `700 ${Math.max(9, cell * 0.42)}px "Starbour Mono", monospace`;
            ctx.fillStyle = COL.star; ctx.textAlign = "left"; ctx.textBaseline = "middle";
            ctx.fillText("×" + ships.length, px + cell * 0.4, py + cell * 0.36);
          }
        }
      }
      if (g.target) {
        const [tx, ty] = [x0 + g.target[0] * cell, y0 + g.target[1] * cell];
        ctx.strokeStyle = COL.item; ctx.lineWidth = 1.5;
        const k = cell * 0.28;
        for (const [ax, ay, sx, sy] of [[tx, ty, 1, 1], [tx + cell, ty, -1, 1], [tx, ty + cell, 1, -1], [tx + cell, ty + cell, -1, -1]]) {
          ctx.beginPath(); ctx.moveTo(ax + sx * k, ay + 1 * sy); ctx.lineTo(ax + 1 * sx, ay + 1 * sy); ctx.lineTo(ax + 1 * sx, ay + sy * k); ctx.stroke();
        }
      }
      if (!g.explored) {
        ctx.fillStyle = "rgba(5,8,22,0.55)"; ctx.fillRect(x0, y0, w * cell, h * cell);
        ctx.fillStyle = COL.mist; ctx.textAlign = "center"; ctx.font = `500 ${Math.max(13, cell * 0.6)}px "Chakra Petch", sans-serif`;
        ctx.fillText("Unexplored: terrain shows once you have visited", x0 + (w * cell) / 2, y0 + cell * 1.5);
      }
    }

    drawCourse(ctx, G) {
      const g = this.grid;
      if (!g.ship) return;
      const [ax, ay] = this.centre(g.ship[0], g.ship[1]);
      const [bx, by] = this.centre(this.course[0], this.course[1]);
      ctx.save();
      ctx.strokeStyle = COL.lantern; ctx.globalAlpha = 0.85; ctx.lineWidth = 1.5; ctx.setLineDash([4, 5]);
      ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
      ctx.setLineDash([]);
      const k = G.cell * 0.3;
      ctx.beginPath(); ctx.arc(bx, by, k, 0, Math.PI * 2); ctx.moveTo(bx - k * 1.6, by); ctx.lineTo(bx + k * 1.6, by); ctx.moveTo(bx, by - k * 1.6); ctx.lineTo(bx, by + k * 1.6); ctx.stroke();
      ctx.restore();
    }

    drawGalaxyLevel(ctx, G) {
      const g = this.grid, { w, h, cell } = G;
      const set = (lst) => new Set((lst || []).map((v) => v[0] + "," + v[1]));
      const sectors = set(g.sectors), visited = set(g.visited), hazards = set(g.hazards);
      for (let x = 0; x < w; x++) for (let y = 0; y < h; y++) {
        const k = x + "," + y, [px, py] = this.centre(x, y), s = cell * 0.36;
        if (g.here && g.here[0] === x && g.here[1] === y) continue;
        if (sectors.has(k)) {
          ctx.fillStyle = visited.has(k) ? "rgba(56,220,230,0.85)" : "rgba(141,154,194,0.45)";
          ctx.fillRect(px - s / 2, py - s / 2, s, s);
          if (hazards.has(k)) { ctx.strokeStyle = COL.signal; ctx.lineWidth = 1.5; ctx.strokeRect(px - s * 0.8, py - s * 0.8, s * 1.6, s * 1.6); }
        } else if (visited.has(k)) {
          ctx.fillStyle = "rgba(56,220,230,0.7)"; ctx.beginPath(); ctx.arc(px, py, 2, 0, Math.PI * 2); ctx.fill();
        } else {
          ctx.fillStyle = "rgba(141,154,194,0.25)"; ctx.fillRect(px - 0.75, py - 0.75, 1.5, 1.5);
        }
      }
    }

    drawUniverse(ctx, G) {
      const g = this.grid, { cell } = G;
      for (const [x, y] of g.galaxies || []) {
        if (g.here && g.here[0] === x && g.here[1] === y) continue;
        const [px, py] = this.centre(x, y);
        drawGalaxy(ctx, px, py, cell * 0.38, false);
      }
    }

    // ------------------------------------------------------------ every frame: the layer, then what moves
    frame(t) {
      if (!this.side) return;
      const ctx = this.canvas.getContext("2d");
      const d = this.dpr || 1;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(this.layer, 0, 0);
      ctx.setTransform(d, 0, 0, d, 0, 0);
      const g = this.grid;
      if (!g || g.no_ship) return;
      const G = this.geometry();
      const pulse = reduced ? 0.5 : 0.5 + 0.5 * Math.sin(t / 420);
      const mark = g.level === "sector" ? g.ship : g.here;
      if (mark) {
        let [px, py] = this.centre(mark[0], mark[1]);
        if (g.level === "sector") {
          const to = this.berth(g);
          let at = to;
          if (this.glide) {
            const k = Math.max(0, Math.min(1, (t - this.glide.t0) / GLIDE_MS)), e = k * k * (3 - 2 * k), f = this.glide.from;
            at = { x: f.x + (to.x - f.x) * e, y: f.y + (to.y - f.y) * e, scale: f.scale + (to.scale - f.scale) * e };
            const [fx, fy] = this.centre(f.x, f.y), [nx, ny] = this.centre(at.x, at.y);
            const wake = ctx.createLinearGradient(fx, fy, nx + 0.01, ny + 0.01);
            wake.addColorStop(0, "rgba(255,181,71,0)"); wake.addColorStop(1, `rgba(255,181,71,${0.75 * (1 - k * 0.4)})`);
            ctx.strokeStyle = wake; ctx.lineWidth = Math.max(2, G.cell * 0.16); ctx.lineCap = "round";
            ctx.beginPath(); ctx.moveTo(fx, fy); ctx.lineTo(nx, ny); ctx.stroke();
            ctx.lineCap = "butt";
            if (k >= 1) this.glide = null;
          }
          [px, py] = this.centre(at.x, at.y);
          this.drawn = { x: at.x, y: at.y };          // read by the browser check (web/api/tests)
          for (const c of g.cells || []) {
            if (c.kind !== "ship_ai_battle") continue;
            const [bx, by] = this.centre(c.x, c.y);
            ctx.strokeStyle = `rgba(255,77,106,${0.25 + 0.5 * pulse})`; ctx.lineWidth = 1.5;
            ctx.beginPath(); ctx.arc(bx, by, G.cell * (0.55 + 0.15 * pulse), 0, Math.PI * 2); ctx.stroke();
          }
          if (to.scale !== 1 && !this.glide) {         // beside a planet or star: outline the cell the ship is really in
            ctx.strokeStyle = "rgba(255,181,71,0.75)"; ctx.lineWidth = 1.25;
            ctx.strokeRect(G.x0 + mark[0] * G.cell + 0.5, G.y0 + mark[1] * G.cell + 0.5, G.cell - 1, G.cell - 1);
          }
          paint.ship_active(ctx, px, py, G.cell * 0.45 * at.scale);
          if (g.countdown != null) {
            ctx.font = `700 ${Math.max(11, G.cell * 0.55)}px "Starbour Mono", monospace`;
            ctx.fillStyle = "#ffe066"; ctx.textAlign = "left"; ctx.textBaseline = "middle";
            ctx.fillText(String(g.countdown), px + G.cell * 0.55, py - G.cell * 0.35);
          }
        } else if (g.level === "galaxy") {
          const s = G.cell * (0.32 + 0.06 * pulse);
          ctx.fillStyle = COL.lantern; ctx.beginPath(); ctx.moveTo(px, py - s); ctx.lineTo(px + s, py); ctx.lineTo(px, py + s); ctx.lineTo(px - s, py); ctx.fill();
        } else {
          drawGalaxy(ctx, px, py, G.cell * (0.4 + 0.04 * pulse), true);
        }
        if (this.ping && t >= this.ping) {
          const age = (t - this.ping) / 900;
          if (age >= 1) this.ping = 0;
          else {
            ctx.strokeStyle = `rgba(255,181,71,${1 - age})`; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(px, py, G.cell * (0.6 + age * 8), 0, Math.PI * 2); ctx.stroke();
          }
        }
      }
      if (this.preview && this.preview.level === g.level && mark) {
        const [ax, ay] = this.centre(mark[0], mark[1]), [bx, by] = this.centre(this.preview.cell[0], this.preview.cell[1]);
        ctx.save();
        ctx.strokeStyle = `rgba(255,181,71,${0.55 + 0.4 * pulse})`; ctx.lineWidth = 2; ctx.setLineDash([3, 4]);
        ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
        ctx.setLineDash([]);
        ctx.beginPath(); ctx.arc(bx, by, G.cell * 0.42, 0, Math.PI * 2); ctx.stroke();
        ctx.restore();
      }
      const f = this.focus || this.hover;
      if (f) {
        ctx.strokeStyle = this.focus ? COL.lantern : "rgba(232,236,255,0.55)"; ctx.lineWidth = 1.5;
        ctx.strokeRect(G.x0 + f[0] * G.cell + 1, G.y0 + f[1] * G.cell + 1, G.cell - 2, G.cell - 2);
      }
    }
  }

  window.StarChart = { Chart, legendIcon, NAMES };
})();
