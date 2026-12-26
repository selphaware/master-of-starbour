/* The command deck on the page: group tabs, command buttons, suggestion chips and the composer that builds a command.
   The rules of each command are in deck.js (pure); this file only draws them and handles taps, keys and chart picks. */
"use strict";

(function () {
  const { SPECS, GROUPS, context } = window.StarbourDeckSpecs;

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids) if (k != null) e.append(k);
    return e;
  }
  const words = (s) => String(s).replace(/_/g, " ");
  const resolve = (x, v) => (typeof x === "function" ? x(v) : x);

  class DeckUI {
    constructor(opts) {
      this.o = opts;                 // { run(line) -> Promise<{ok, text}>, fill(text), view(level), getView(), console }
      this.group = "about";
      this.cur = null;               // { name, v }
      this.box = document.getElementById("composer");
      this.deckEl = document.getElementById("deck");
      this.sugEl = document.getElementById("suggestions");
      window.addEventListener("resize", () => { if (!this.box.hidden) this.place(); });
    }

    ctx() { return context(this.o.getView()); }

    // ---------------------------------------------------------------- deck row and suggestions
    render() {
      const c = this.ctx();
      this.renderSuggestions(c);
      this.renderDeck(c);
      if (this.cur) {
        const spec = SPECS[this.cur.name];
        const why = spec.available ? spec.available(c) : null;
        if (why) this.close();
        else { if (spec.fix) spec.fix(this.cur.v, c); this.draw(); }
      }
    }

    renderSuggestions(c) {
      const box = this.sugEl;
      box.textContent = "";
      const list = (c.view && c.view.suggestions) || [];
      if (!list.length) { box.hidden = true; return; }
      box.hidden = false;
      box.append(el("span", { class: "sug-label", text: "Suggested" }));
      for (const s of list) {
        box.append(el("button", { type: "button", class: "chip " + (s.tone || ""), title: s.line || `Open ${s.compose}`,
          onclick: () => (s.line ? this.o.run(s.line) : this.open(s.compose)) }, s.label));
      }
    }

    renderDeck(c) {
      const box = this.deckEl;
      box.textContent = "";
      const tabs = el("div", { class: "deck-groups", role: "tablist", "aria-label": "Command groups" });
      for (const [key, title] of GROUPS) {
        tabs.append(el("button", { type: "button", role: "tab", class: "deck-group", "aria-selected": String(key === this.group),
          onclick: () => { this.group = key; this.renderDeck(this.ctx()); } }, title));
      }
      const cmds = el("div", { class: "deck-cmds", role: "toolbar", "aria-label": "Commands" });
      const [, , names] = GROUPS.find(([k]) => k === this.group);
      for (const name of names) {
        const spec = SPECS[name];
        const why = spec.available ? spec.available(c) : null;
        const b = el("button", { type: "button", class: "deck-cmd" + (why ? " off" : "") + (spec.now ? " now" : ""),
          title: why || spec.summary || "", "aria-disabled": why ? "true" : false,
          onclick: () => this.open(name) }, spec.label);
        cmds.append(b);
      }
      box.append(tabs, cmds);
    }

    // ---------------------------------------------------------------- the composer
    open(name, preset) {
      const spec = SPECS[name];
      if (!spec) return;
      const c = this.ctx();
      const why = spec.available ? spec.available(c) : null;
      if (why) { this.explain(spec, why); return; }
      const quick = spec.quick ? spec.quick(c) : null;
      if (quick && !preset) { this.o.run(quick); return; }
      this.group = (GROUPS.find(([, , n]) => n.includes(name)) || [this.group])[0];
      this.renderDeck(c);
      const v = Object.assign(spec.defaults ? spec.defaults(c) : {}, preset || {});
      if (spec.fix) spec.fix(v, c);
      this.cur = { name, v, status: null };
      this.o.console.classList.add("composing");
      this.box.hidden = false;
      this.draw();
      // on a touch screen, focusing a field would pop the keyboard over the chart; keyboards users get the first field
      const touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
      const first = touch ? null : this.box.querySelector("select, input, .seg button[aria-pressed='true'], button.primary");
      if (first) first.focus({ preventScroll: true });
    }

    /* Open the warp picker for another galaxy, at the sector of it nearest to the ship. */
    openWarpTo(gx, gy) { const c = this.ctx(); this.open("warp", c.ship ? SPECS.warp.nearest(gx, gy, c) : null); }

    /* Why the engine would refuse this jump at full power, or null. */
    warpProblem(to) {
      const c = this.ctx(), why = SPECS.warp.available(c);
      if (why) return why;
      const v = Object.assign(SPECS.warp.defaults(c), to);
      return SPECS.warp.valid(v, c) ? null : (SPECS.warp.info(v, c)[0] || [])[1] || null;
    }

    explain(spec, why) {
      this.cur = null;
      this.o.console.classList.add("composing");
      this.box.hidden = false;
      this.box.textContent = "";
      this.box.append(el("div", { class: "cmp-head" }, el("h3", { text: spec.label }), this.closeBtn()),
                      el("p", { class: "cmp-why", text: why }),
                      el("div", { class: "cmp-foot" }, el("button", { type: "button", class: "btn btn-ghost", onclick: () => this.close() }, "OK")));
      this.place();
      this.box.querySelector(".cmp-foot button").focus({ preventScroll: true });
    }

    /* On a wide screen the composer covers the side column, so the whole chart stays free to tap; on a phone it is a bottom sheet. */
    place() {
      const wide = window.innerWidth > 960;
      if (!wide) { this.box.style.cssText = ""; return; }
      const side = document.querySelector(".side").getBoundingClientRect();
      Object.assign(this.box.style, { left: side.left + "px", width: side.width + "px", top: side.top + "px",
                                      bottom: Math.max(0, window.innerHeight - side.bottom) + "px", maxHeight: "none" });
    }

    /* Where the command being built would take the ship, for the chart to draw. */
    previewCell() {
      if (!this.cur) return null;
      const c = this.ctx(), v = this.cur.v, n = this.cur.name, g = c.view.grid;
      if (!c.ship) return null;
      if (n === "move") return { level: "sector", cell: [v.x, v.y] };
      if (n === "escape") {
        const [w, h] = c.sizes.sector;
        return { level: "sector", cell: [Math.max(0, Math.min(w - 1, c.ship.cell[0] + v.dx * v.dist)), Math.max(0, Math.min(h - 1, c.ship.cell[1] + v.dy * v.dist))] };
      }
      if (n === "warp") {
        if (g.level === "universe") return { level: "universe", cell: [v.gx, v.gy] };
        if (v.gx === c.ship.galaxy[0] && v.gy === c.ship.galaxy[1]) return { level: "galaxy", cell: [v.sx, v.sy] };
      }
      return null;
    }

    close() {
      this.cur = null;
      if (this.o.preview) this.o.preview(null);
      this.box.hidden = true;
      this.box.textContent = "";
      this.o.console.classList.remove("composing");
    }

    closeBtn() {
      return el("button", { type: "button", class: "iconbtn cmp-x", "aria-label": "Close", onclick: () => this.close() }, "×");
    }

    wantsPick(level) {
      if (!this.cur) return false;
      const spec = SPECS[this.cur.name];
      return spec.fields(this.ctx()).some((f) => f.pickLevel === level || (f.type === "compass" && level === "sector") || (f.type === "cell" && level === "sector"));
    }

    pick(level, x, y) {
      const c = this.ctx(), v = this.cur.v, name = this.cur.name;
      if (name === "move" && level === "sector") { v.x = x; v.y = y; }
      else if (name === "escape" && level === "sector") {
        const dx = x - c.ship.cell[0], dy = y - c.ship.cell[1];
        if (!dx && !dy) return;
        v.dx = Math.sign(dx); v.dy = Math.sign(dy); v.dist = Math.max(Math.abs(dx), Math.abs(dy));
      } else if (name === "warp" && level === "galaxy") { v.sx = x; v.sy = y; }          // the galaxy field keeps what was chosen for it
      else if (name === "warp" && level === "universe") Object.assign(v, SPECS.warp.nearest(x, y, c));
      else return;
      this.draw();
    }

    draw() {
      const c = this.ctx(), spec = SPECS[this.cur.name], v = this.cur.v;
      if (spec.fix) spec.fix(v, c);
      const focusKey = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.k : null;
      const box = this.box;
      box.textContent = "";
      const when = spec.now ? "acts now" : "happens when you end the turn";
      box.append(el("div", { class: "cmp-head" }, el("h3", { text: spec.label }), el("span", { class: "cmp-when", text: when }), this.closeBtn()));
      if (spec.summary) box.append(el("p", { class: "cmp-sum", text: spec.summary }));
      const form = el("div", { class: "cmp-fields" });
      for (const f of spec.fields(c)) {
        if (f.showIf && !f.showIf(v)) continue;
        form.append(this.field(f, v, c));
      }
      box.append(form);
      const info = el("ul", { class: "cmp-info" });
      for (const [tone, text] of spec.info ? spec.info(v, c) : []) info.append(el("li", { class: tone, text }));
      box.append(info);
      if (this.cur.status) box.append(el("p", { class: "cmp-status " + this.cur.status.tone, text: this.cur.status.text }));
      const valid = spec.valid ? spec.valid(v, c) : true;
      const line = spec.line(v, c);
      const send = el("button", { type: "button", class: "btn btn-lantern primary", disabled: !valid || this.busy,
        onclick: () => this.submit() }, spec.now ? "Do it now" : "Queue order");
      box.append(el("div", { class: "cmp-foot" },
        el("code", { class: "cmp-line", title: "The command this sends. You can also type it below." }, line),
        el("button", { type: "button", class: "btn btn-ghost", onclick: () => this.close() }, "Cancel"), send));
      if (focusKey) {
        const again = box.querySelector(`[data-k="${focusKey}"]`);
        if (again) again.focus({ preventScroll: true });
      }
      this.place();
      if (this.o.preview) this.o.preview(this.previewCell());
    }

    async submit() {
      const c = this.ctx(), spec = SPECS[this.cur.name], v = this.cur.v;
      if (spec.valid && !spec.valid(v, c)) return;
      this.busy = true;
      this.draw();
      const out = await this.o.run(spec.line(v, c));
      this.busy = false;
      if (!this.cur) return;
      if (out && out.ok) this.close();
      else { this.cur.status = { tone: "bad", text: (out && out.text) || "That did not go through." }; this.draw(); }
    }

    // ---------------------------------------------------------------- field widgets
    field(f, v, c) {
      const set = (k, val, redraw = true) => { v[k] = val; if (this.cur) this.cur.status = null; if (redraw) this.draw(); };
      const wrap = el("div", { class: "cmp-field" }, el("span", { class: "cmp-label", text: f.label }));
      if (f.type === "select") {
        const opts = resolve(f.options, v);
        const s = el("select", { "data-k": f.key, onchange: (e) => set(f.key, e.target.value) });
        for (const [val, label] of opts) s.append(el("option", { value: val, selected: String(val) === String(v[f.key]) }, label));
        wrap.append(s);
      } else if (f.type === "seg") {
        const g = el("div", { class: "seg", role: "group", "aria-label": f.label });
        for (const [val, label] of resolve(f.options, v)) {
          g.append(el("button", { type: "button", "data-k": `${f.key}:${val}`, "aria-pressed": String(v[f.key] === val), onclick: () => set(f.key, val) }, label));
        }
        wrap.append(g);
      } else if (f.type === "stepper") {
        wrap.append(this.stepper(f.key, v, f.min, resolve(f.max, v), set));
      } else if (f.type === "slider") {
        const out = el("output", { text: String(v[f.key]) });
        const r = el("input", { type: "range", "data-k": f.key, min: f.min, max: f.max, step: f.step, value: v[f.key],
          oninput: (e) => { v[f.key] = Number(e.target.value); out.textContent = e.target.value; this.refresh(); } });
        if (f.min >= f.max) r.disabled = true;
        wrap.append(el("div", { class: "slider" }, r, out));
      } else if (f.type === "cell" || f.type === "pair") {
        const row = el("div", { class: "pair" },
          el("span", { class: "axis", text: "x" }), this.stepper(f.key, v, 0, f.max[0], set),
          el("span", { class: "axis", text: "y" }), this.stepper(f.key2, v, 0, f.max[1], set));
        if (f.pickLevel) {
          const lv = this.o.getView().grid.level;
          const here = lv === f.pickLevel;
          row.append(el("button", { type: "button", class: "mini pick" + (here ? " on" : ""),
            onclick: () => { if (!here) this.o.view(f.pickLevel); } },
            here ? "Or tap the chart" : `Pick on the ${f.pickLevel} chart`));
        }
        wrap.append(row);
      } else if (f.type === "compass") {
        const g = el("div", { class: "compass", role: "group", "aria-label": "Direction" });
        const arrows = { "-1,-1": "↖", "0,-1": "↑", "1,-1": "↗", "-1,0": "←", "0,0": "·", "1,0": "→", "-1,1": "↙", "0,1": "↓", "1,1": "↘" };
        for (const dy of [-1, 0, 1]) for (const dx of [-1, 0, 1]) {
          const centre = !dx && !dy;
          g.append(el("button", { type: "button", disabled: centre, "data-k": `dir:${dx},${dy}`,
            "aria-pressed": String(v[f.key] === dx && v[f.key2] === dy), "aria-label": centre ? "your ship" : `direction ${arrows[dx + "," + dy]}`,
            onclick: () => { v[f.key] = dx; v[f.key2] = dy; if (this.cur) this.cur.status = null; this.draw(); } }, arrows[dx + "," + dy]));
        }
        wrap.append(el("div", { class: "pair" }, g, el("span", { class: "hint", text: "or tap a cell on the chart" })));
      } else if (f.type === "bundle") {
        const rows = v[f.key];
        const list = el("div", { class: "bundle" });
        rows.forEach((r, i) => {
          const s = el("select", { "data-k": `${f.key}:${i}`, onchange: (e) => { r[0] = e.target.value; this.draw(); } });
          for (const g of f.goods) s.append(el("option", { value: g, selected: g === r[0] }, words(g)));
          const holder = { n: r[1] };
          list.append(el("div", { class: "bundle-row" }, s,
            this.stepper("n", holder, 1, 999, (k, val) => { r[1] = val; this.draw(); }, `${f.key}:${i}:n`),
            el("button", { type: "button", class: "mini", "aria-label": "Remove", onclick: () => { rows.splice(i, 1); this.draw(); } }, "Remove")));
        });
        list.append(el("button", { type: "button", class: "mini", onclick: () => { rows.push([f.goods[0], 1]); this.draw(); } }, "Add an item"));
        wrap.append(list);
      }
      return wrap;
    }

    stepper(key, v, min, max, set, dataKey) {
      const k = dataKey || key;
      const clampv = (n) => Math.max(min, Math.min(max, Math.round(Number(n) || 0)));
      const input = el("input", { type: "number", inputmode: "numeric", "data-k": k, min, max, value: v[key],
        onchange: (e) => set(key, clampv(e.target.value)),
        oninput: (e) => { const n = Number(e.target.value); if (Number.isFinite(n) && n >= min && n <= max) { v[key] = Math.round(n); this.refresh(); } } });
      return el("span", { class: "stepper" },
        el("button", { type: "button", "aria-label": "less", "data-k": `${k}:-`, disabled: v[key] <= min, onclick: () => set(key, clampv(v[key] - 1)) }, "−"),
        input,
        el("button", { type: "button", "aria-label": "more", "data-k": `${k}:+`, disabled: v[key] >= max, onclick: () => set(key, clampv(v[key] + 1)) }, "+"));
    }

    /* Typing or sliding: update the explanation, the line and the button without rebuilding the fields. */
    refresh() {
      if (!this.cur) return;
      const c = this.ctx(), spec = SPECS[this.cur.name], v = this.cur.v;
      const info = this.box.querySelector(".cmp-info");
      if (info) {
        info.textContent = "";
        for (const [tone, text] of spec.info ? spec.info(v, c) : []) info.append(el("li", { class: tone, text }));
      }
      const line = this.box.querySelector(".cmp-line");
      if (line) line.textContent = spec.line(v, c);
      const send = this.box.querySelector("button.primary");
      if (send) send.disabled = !(spec.valid ? spec.valid(v, c) : true) || this.busy;
      if (this.o.preview) this.o.preview(this.previewCell());
    }
  }

  window.StarbourDeckUI = DeckUI;
})();
