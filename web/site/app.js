/* Master of Starbour on the web: screens, the console, the side panels and the play-time clock.
   Every game rule runs on the server (the real engine); this file shows what it says and sends what the player types. */
"use strict";

(function () {
  const C = window.STARBOUR_CONFIG || {};
  const Auth = window.StarbourAuth;
  const { Chart, legendIcon } = window.StarChart;
  let deckUI = null;
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const PHASES = { "TP-01": "Orders", "TP-02": "Movement", "TP-03": "Hazards", "TP-04": "Combat", "TP-05": "Trade & pickup",
                   "TP-06": "Upkeep", "TP-07": "Reputation", "TP-08": "Publish" };

  const st = {
    me: null, quota: null, view: null, busy: false, commands: [], history: [], hIdx: -1,
    lastInput: Date.now(), pingTimer: null, chart: null, pane: "near", suggest: [], sIdx: -1,
  };

  // ================================================================ small helpers
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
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
  function show(id) {
    for (const s of ["screen-signin", "screen-wait", "screen-start", "screen-game"]) $("#" + s).hidden = s !== id;
    Sky.beam(id === "screen-signin");
  }
  function wait(text) { $("#wait-text").textContent = text; show("screen-wait"); }
  function num(n) { return Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10); }
  function hm(s) {
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m} min`;
  }
  function resetDate(iso) {
    try { return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "long" }); } catch (e) { return "the 1st"; }
  }

  class ApiError extends Error {
    constructor(status, code, message, body) { super(message); this.status = status; this.code = code; this.body = body; }
  }

  async function api(method, path, body) {
    const token = await Auth.idToken();
    if (!token) { signedOut("Your sign-in has expired. Sign in again."); throw new ApiError(401, "signed_out", "signed out"); }
    let res;
    try {
      res = await fetch(path, { method, headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
                                body: body ? JSON.stringify(body) : undefined });
    } catch (e) {
      throw new ApiError(0, "network", "Could not reach the game server. Check your connection and try again.");
    }
    const j = await res.json().catch(() => ({}));
    if (j.quota) setQuota(j.quota);
    if (res.status === 401) { signedOut("Your sign-in has expired. Sign in again."); throw new ApiError(401, "signed_out", "signed out"); }
    if (!res.ok) throw new ApiError(res.status, j.error || "error", j.message || `The server answered ${res.status}.`, j);
    return j;
  }

  function signedOut(msg) {
    localStorage.removeItem("starbour.session.v1");
    stopPings();
    showSignin(msg, "bad");
  }

  // ================================================================ the sky behind everything
  const Sky = (function () {
    const c = $("#sky"), ctx = c.getContext("2d");
    let stars = [], beamOn = false, raf = 0;
    function resize() {
      const d = window.devicePixelRatio || 1;
      c.width = innerWidth * d; c.height = innerHeight * d;
      ctx.setTransform(d, 0, 0, d, 0, 0);
      let seed = 42;
      const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
      stars = Array.from({ length: Math.round((innerWidth * innerHeight) / 2600) }, () => ({ x: rnd() * innerWidth, y: rnd() * innerHeight, r: rnd() * 1.2 + 0.2, a: rnd() * 0.7 + 0.2 }));
      draw(0);
    }
    function draw(t) {
      ctx.clearRect(0, 0, innerWidth, innerHeight);
      for (const s of stars) { ctx.globalAlpha = s.a; ctx.fillStyle = "#e8ecff"; ctx.fillRect(s.x, s.y, s.r, s.r); }
      ctx.globalAlpha = 1;
      if (!beamOn) return;
      // the harbour light: one slow beam turning from the lighthouse star in the corner
      const ox = innerWidth * 0.92, oy = innerHeight * 0.9, a = (t / 9000) % (Math.PI * 2), len = Math.hypot(innerWidth, innerHeight);
      const g = ctx.createRadialGradient(ox, oy, 0, ox, oy, len);
      g.addColorStop(0, "rgba(255,181,71,0.22)"); g.addColorStop(1, "rgba(255,181,71,0)");
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.moveTo(ox, oy); ctx.arc(ox, oy, len, a - 0.07, a + 0.07); ctx.closePath(); ctx.fill();
      ctx.fillStyle = "#ffb547"; ctx.beginPath(); ctx.arc(ox, oy, 3, 0, Math.PI * 2); ctx.fill();
    }
    function loop(t) { draw(t); raf = beamOn && !reduced ? requestAnimationFrame(loop) : 0; }
    addEventListener("resize", resize);
    resize();
    return {
      beam(on) {
        beamOn = on;
        if (on && !raf && !reduced) raf = requestAnimationFrame(loop);
        if (!on) { cancelAnimationFrame(raf); raf = 0; draw(0); }
        if (on && reduced) draw(Math.PI * 7000);
      },
    };
  })();

  // ================================================================ sign in
  let mode = "signin";
  function setMode(m, msg, tone) {
    mode = m;
    $$("#form-auth [data-show]").forEach((e) => { e.hidden = !e.dataset.show.split(" ").includes(m); });
    $$("#form-auth .tab").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.mode === m)));
    $(".tabs").hidden = !["signin", "signup"].includes(m);
    const labels = { signin: "Sign in", signup: "Create account", confirm: "Confirm my email", reset: "Email me a code", newpass: "Set new password" };
    $("#btn-auth").textContent = labels[m];
    $("#in-password").autocomplete = m === "signup" ? "new-password" : "current-password";
    authMsg(msg || "", tone);
  }
  function authMsg(text, tone) {
    const m = $("#auth-msg");
    m.textContent = text;
    m.className = "msg" + (tone ? " " + tone : "");
  }
  function showSignin(msg, tone) {
    show("screen-signin");
    setMode(mode === "confirm" || mode === "newpass" ? mode : "signin", msg, tone);
  }

  async function onAuthSubmit(e) {
    e.preventDefault();
    const email = $("#in-email").value.trim().toLowerCase(), pw = $("#in-password").value, code = $("#in-code").value.trim();
    const btn = $("#btn-auth");
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return authMsg("Enter your email address.", "bad");
    btn.disabled = true;
    try {
      if (mode === "signin") {
        if (!pw) return authMsg("Enter your password.", "bad");
        await Auth.signIn(email, pw);
        return start();
      }
      if (mode === "signup") {
        if (pw.length < 8 || !/[a-z]/.test(pw) || !/\d/.test(pw)) return authMsg("Use at least 8 characters, with a lower-case letter and a number.", "bad");
        await Auth.signUp(email, pw);
        return setMode("confirm", `We have emailed a code to ${email}. Enter it to finish.`, "good");
      }
      if (mode === "confirm") {
        if (!code) return authMsg("Enter the code from the email.", "bad");
        await Auth.confirm(email, code);
        if (pw) { await Auth.signIn(email, pw); return start(); }
        return setMode("signin", "Your email is confirmed. Sign in to play.", "good");
      }
      if (mode === "reset") {
        await Auth.forgot(email);
        return setMode("newpass", `If ${email} has an account, a code is on its way. Enter it with a new password.`, "good");
      }
      if (mode === "newpass") {
        const np = $("#in-newpass").value;
        if (!code || np.length < 8) return authMsg("Enter the code and a new password of at least 8 characters.", "bad");
        await Auth.resetPassword(email, code, np);
        $("#in-password").value = "";
        return setMode("signin", "Password changed. Sign in with the new one.", "good");
      }
    } catch (err) {
      if (err.code === "UserNotConfirmedException") {
        try { await Auth.resend(email); } catch (e2) { /* the message below still applies */ }
        return setMode("confirm", `Confirm your email first: we have sent a new code to ${email}.`, "good");
      }
      authMsg(err.message || "That did not work. Try again.", "bad");
    } finally {
      btn.disabled = false;
    }
  }

  // ================================================================ start-up
  async function start() {
    wait("Opening your game…");
    try {
      const me = await api("GET", "/api/me");
      st.me = me;
      st.commands = me.commands || [];
      $("#menu-who").textContent = me.email + (me.owner ? " (owner: unlimited play)" : "");
      $("#start-who").textContent = "Signed in as " + me.email + ".";
      const r = await api("POST", "/api/game", { action: "load" });
      startPings();
      if (r.game) enterGame(r.game, true);
      else showStart(me.has_game === false && st.endedOnce ? "Your last game has ended. Start a new one whenever you are ready." : null);
    } catch (e) {
      if (e.code === "signed_out") return;
      wait(e.message);
      setTimeout(start, 5000);
    }
  }

  function showStart(text) {
    if (text) $("#start-text").textContent = text;
    show("screen-start");
    if (st.quota && st.quota.exhausted) outOfTime();
  }

  async function newGame() {
    const raw = $("#in-seed").value.trim();
    const body = { action: "new" };
    if (raw) {
      const n = Number(raw);
      if (!Number.isInteger(n) || n < 1 || n > 2147483646) { $("#in-seed").focus(); return; }
      body.seed = n;
    }
    wait("Building a universe…");
    try {
      const r = await api("POST", "/api/game", body);
      $("#log").textContent = "";
      enterGame(r.game, false);
      logReplies(r.result);
      log("info", "Click a cell on the chart to set a course, then press End turn. Type help for every command.");
    } catch (e) {
      if (e.code === "out_of_time") { show("screen-start"); outOfTime(); return; }
      if (e.code !== "signed_out") { showStart(); modal("Could not start a game", `<p>${esc(e.message)}</p>`, [["Close", null]]); }
    }
  }

  function enterGame(view, welcome) {
    show("screen-game");
    if (!st.chart) {
      st.chart = new Chart($("#chart"), { onHover: hoverTip, onPick: pickCell });
      deckUI = new window.StarbourDeckUI({
        run: (line) => run(line), fill, getView: () => st.view, console: $(".console"),
        view: (level) => run(level === "sector" ? "view follow" : `view ${level}`),
        preview: (p) => { st.chart.preview = p; },
      });
    }
    render(view);
    if (welcome) {
      log("info", `Welcome back, Captain ${view.hud.captain}. Your game is as you left it at turn ${view.turn}.`);
    }
    if (!localStorage.getItem("starbour.guided")) { localStorage.setItem("starbour.guided", "1"); guide(); }
    if (st.quota && st.quota.exhausted) outOfTime();
    $("#in-cmd").focus({ preventScroll: true });
  }

  // ================================================================ rendering a view
  function render(v) {
    const prev = st.view;
    st.view = v;
    const h = v.hud, s = h.ship;
    const turnEl = $("#hud-turn");
    turnEl.textContent = v.turn;
    if (prev && prev.turn !== v.turn && !reduced) { turnEl.classList.remove("tick"); void turnEl.offsetWidth; turnEl.classList.add("tick"); }
    $("#hud-shipline").innerHTML = s
      ? `<b>${esc(s.name)}</b> ${esc(s.class)}, Captain ${esc(h.captain)}${h.master ? ", Master of Starbour" : ""}`
      : `Captain ${esc(h.captain)}, no ship`;
    $("#prompt").textContent = v.prompt.trim();
    $$(".level").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.level === v.level)));
    chartTitle(v);
    alerts(v);
    st.chart.set(v.grid, course(v));
    legend(v.grid.level);
    vitals(h);
    nearPane(v);
    ordersPane(v);
    $("#pane-report").innerHTML = v.status_html;
    fitReport();
    $("#btn-end").disabled = v.game_over;
    if (deckUI) deckUI.render();
  }

  /* The report is T4's own 64-column text: size the type so a full line fits the pane (never below 9.5 px; it scrolls after that). */
  function fitReport() {
    const pane = $("#pane-report"), pre = pane.querySelector("pre.rich");
    if (!pre || pane.hidden) return;
    const room = pane.clientWidth - 28;
    pre.style.fontSize = Math.max(9.5, Math.min(13, room / (64 * 0.6))).toFixed(2) + "px";
  }

  function chartTitle(v) {
    const g = v.grid;
    let t = "";
    if (g.level === "sector" && !g.no_ship) {
      t = `${g.deep ? "Deep space" : "Sector"} <b>${g.sector.join(",")}</b> in galaxy <b>${g.galaxy.join(",")}</b>`;
      if (g.docked) t += `, docked at <b>${esc(g.docked)}</b>`;
    } else if (g.level === "galaxy" && !g.no_ship) {
      t = `Galaxy <b>${g.galaxy.join(",")}</b>: ${g.sectors.length} star systems, ${g.visited.length} visited. Click a sector to warp there.`;
    } else if (g.level === "universe") {
      t = `The universe: <b>${g.galaxies.length}</b> galaxies. Yours glows amber.`;
    }
    $("#chart-title").innerHTML = t;
  }

  /* The server reads the queued move with the game's own parser; the chart only draws where it goes. */
  function course(v) {
    return v.grid.level === "sector" && v.grid.ship && v.course ? v.course.cell : null;
  }
  const fireRow = (v, id) => ((v.deck && v.deck.fire) || []).find((f) => f.id === id) || null;

  function alerts(v) {
    const box = $("#alerts");
    box.textContent = "";
    const h = v.hud, s = h.ship;
    const add = (text, tone) => box.append(el("div", { class: "alert " + (tone || ""), text }));
    if (v.game_over) add("Your ship was destroyed. Start a new game from the account menu.", "danger");
    if (s && s.hazard) {
      const z = s.hazard, kind = z.kind.replace(/_/g, " "), n = z.turns_left;
      const how = z.kind === "star" && z.can_move ? "Move off its cell before you end the turn."
        : z.can_warp ? "Warp out of this sector."
        : z.can_move ? "Your warp core is too weak to jump from here: move further away, where the pull is weaker, then warp."
        : z.kind === "wormhole" ? "Your engine and warp core cannot break free. You will come out alive at the other end."
        : "Your engine and warp core cannot break free. Only an upgrade to one of them will help.";
      add(`A ${kind} is pulling you in: ${n} turn${n === 1 ? "" : "s"} to get out. ${how}`, "danger");
    }
    if (v.clash) add(v.clash);
    if (s && s.battle) add(`You are in battle ${s.battle}. Queue a fire order, offer peace, or escape out of range.`, "danger");
    if (h.mutiny != null) add(`Mutiny in ${h.mutiny} turn(s) unless you buy food and water.`, "danger");
    else if (!h.master && Math.min(h.food, h.water) <= h.warn_turns) add(`Supplies are low: ${Math.min(h.food, h.water)} turn(s) left. Dock at a planet and buy food and water.`);
  }

  function legend(level) {
    const ul = $("#legend");
    ul.textContent = "";
    const items = level === "sector"
      ? [["ship_active", "You"], ["ship_owned", "Your fleet"], ["ship_ai", "Other captains"], ["ship_ai_battle", "In battle with you"], ["planet", "Planet (trades)"],
         ["planet", "Planet (refuses)", { hostile: true }], ["star", "Star"], ["black_hole", "Black hole"], ["neutron_star", "Neutron star"],
         ["wormhole", "Wormhole"], ["item", "Item"], ["item_special", "Special item"], ["tint", "Pull range"], ["course", "Your course"]]
      : level === "galaxy"
        ? [["here", "Your sector"], ["sector", "Star system"], ["sector", "Visited", "rgba(56,220,230,0.85)"], ["tint", "Known hazard"]]
        : [["galaxy", "Galaxy"], ["here", "Your galaxy"]];
    for (const [kind, label, extra] of items) ul.append(el("li", {}, legendIcon(kind, extra), label));
  }

  function gauge(id, name, val, max, text, cls) {
    const pct = max > 0 ? Math.max(0, Math.min(100, (val / max) * 100)) : 0;
    const g = $(id);
    g.className = "gauge " + (cls || "");
    g.innerHTML = `<span class="g-name">${esc(name)}</span><span class="g-track"><span class="g-fill" style="width:${pct}%"></span></span><span class="g-val">${esc(text)}</span>`;
  }

  function vitals(h) {
    const s = h.ship;
    if (s) {
      const ratio = s.shield_max ? s.shields / s.shield_max : 0;
      gauge("#g-shields", "Shields", s.shields, s.shield_max, `${num(s.shields)} / ${num(s.shield_max)}`, ratio > 0.5 ? "" : ratio > 0 ? "warn" : "bad");
    } else gauge("#g-shields", "Shields", 0, 1, "no ship", "bad");
    const supply = (v) => (v <= 0 ? "bad" : v <= h.warn_turns ? "warn" : "");
    const cap = Math.max(30, h.food, h.water);
    gauge("#g-food", "Food", h.master ? cap : h.food, cap, h.master ? "never runs out" : `${h.food} turns`, h.master ? "" : supply(h.food));
    gauge("#g-water", "Water", h.master ? cap : h.water, cap, h.master ? "never runs out" : `${h.water} turns`, h.master ? "" : supply(h.water));
    gauge("#g-fear", "Fear", h.fear, 100, `${h.fear} / 100`, "thin fear");
    gauge("#g-respect", "Respect", h.respect, 100, `${h.respect} / 100`, "thin respect");
    $("#s-torp").textContent = s ? s.torpedoes : "–";
    $("#s-phaser").textContent = s ? `${num(s.phasers)} / ${num(s.phaser_max)}` : "–";
    $("#s-engine").textContent = s ? `${num(s.engine)} / ${num(s.engine_max)}` : "–";
    $("#s-warp").textContent = s ? `${num(s.warp)} / ${num(s.warp_max)}` : "–";
    $("#s-gold").textContent = h.infinite ? "∞" : h.gold;
    $("#s-silver").textContent = h.infinite ? "∞" : h.silver;
    $("#s-mastery").textContent = h.mastery;
  }

  function nearPane(v) {
    const p = $("#pane-near");
    p.textContent = "";
    const t = v.targets || { ships: [], planets: [] };
    if (t.docked) {
      const d = t.docked;
      const card = el("div", { class: "docked" + (d.trades ? "" : " refuses") },
        el("div", {}, el("b", { text: `Docked at ${d.name}` }), " ", el("span", { class: "hint", text: d.trades ? "trades with you" : "refuses to trade: your respect is too low" })));
      if (d.trades) {
        const quick = ((v.deck && v.deck.market) || {}).quick || [];
        card.append(el("div", { class: "acts" }, ...quick.map((q) => cmdBtn(q.label, q.line)),
          openBtn("Buy…", "buy"), openBtn("Sell…", "sell"), openBtn("Barter…", "trade")));
        card.append(el("p", { class: "hint", text: "Prices and stock are in the full report. Purchases happen when you end the turn, so stay docked until then." }));
      }
      p.append(card);
    }
    p.append(el("h3", { text: "Ships in this sector" }));
    if (!t.ships.length) p.append(el("p", { class: "empty", text: "No other ships here." }));
    else {
      const ul = el("ul", { class: "rows" });
      for (const s of t.ships) {
        const row = fireRow(v, s.id), inRange = row && row.weapons.length > 0;
        const acts = el("div", { class: "r-acts" }, inRange ? cmdBtn("Fire", `fire ${s.id}`, "danger") : null);
        if (s.fighting) acts.append(cmdBtn("Offer peace", `peace offer ${s.captain_id}`));
        if (s.distance > 0) acts.append(cmdBtn("Go to", `move ${s.cell[0]} ${s.cell[1]}`));
        ul.append(el("li", { class: "row" + (s.fighting ? " foe" : "") },
          el("span", { class: "r-name", text: s.name + (s.guardian ? " (guardian)" : "") }),
          el("span", { class: "r-sub", text: `Captain ${s.captain}, ${s.class}, ${away(s.distance)}${inRange ? "" : ", out of range"}` }), acts));
      }
      p.append(ul);
    }
    p.append(el("h3", { text: "Planets in this sector" }));
    if (!t.planets.length) p.append(el("p", { class: "empty", text: v.grid.explored === false ? "Unknown until you have visited." : "No planets here. The Galaxy chart shows other systems to warp to." }));
    else {
      const ul = el("ul", { class: "rows" });
      for (const pl of t.planets) {
        const docked = t.docked && t.docked.id === pl.id;
        ul.append(el("li", { class: "row" + (pl.fighting ? " foe" : "") },
          el("span", { class: "r-name", text: pl.name }),
          el("span", { class: "r-sub", text: docked ? `you are docked here${pl.hostile ? ", will not trade" : ""}` : `${away(pl.distance)}${pl.hostile ? ", will not trade" : ""}` }),
          el("div", { class: "r-acts" }, docked ? null : cmdBtn("Set course", `move ${pl.cell[0]} ${pl.cell[1]}`))));
      }
      p.append(ul);
    }
  }

  function ordersPane(v) {
    const p = $("#pane-orders");
    p.textContent = "";
    const n = (v.orders || []).length;
    $("#orders-n").textContent = n ? `(${n})` : "";
    if (!n) {
      p.append(el("p", { class: "empty", text: "No orders queued for this ship. Click the chart or type a command, then end the turn." }));
      return;
    }
    const ul = el("ul", { class: "olist" });
    v.orders.forEach((line, i) => ul.append(el("li", {}, el("span", { text: line }), cmdBtn("Cancel", `orders cancel ${i + 1}`))));
    p.append(ul);
    p.append(el("p", { class: "hint", text: "A long course keeps going turn after turn until you arrive or stop." }));
    p.append(el("div", { class: "acts" }, cmdBtn("All stop", "stop")));
  }

  function cmdBtn(label, line, tone) {
    return el("button", { type: "button", class: "mini" + (tone ? " " + tone : ""), title: line, onclick: () => run(line) }, label);
  }
  function openBtn(label, name) {
    return el("button", { type: "button", class: "mini", onclick: () => deckUI.open(name) }, label);
  }
  function away(n) { return n === 0 ? "in your cell" : `${n} cell${n === 1 ? "" : "s"} away`; }
  function fill(text) {
    const i = $("#in-cmd");
    i.value = text;
    i.focus();
    const gap = text.indexOf("  ");
    const at = gap >= 0 ? gap + 1 : text.length;
    i.setSelectionRange(at, at);
    suggest();
  }

  // ================================================================ chart interaction
  function hoverTip(info, x, y) {
    const tip = $("#tip");
    if (!info || !$("#pop").hidden) { tip.hidden = true; return; }
    tip.innerHTML = `${esc(info.title)}<small>${esc(info.sub)}</small>`;
    tip.hidden = false;
    const box = $(".chart-box").getBoundingClientRect(), cv = $("#chart").getBoundingClientRect();
    const left = cv.left - box.left + x + 16, top = cv.top - box.top + y + 16;
    tip.style.left = Math.min(left, box.width - tip.offsetWidth - 4) + "px";
    tip.style.top = Math.min(top, box.height - tip.offsetHeight - 4) + "px";
  }

  function pickCell(level, x, y, info, px, py) {
    const v = st.view;
    if (!v || st.busy) return;
    if (deckUI && deckUI.wantsPick(level)) { deckUI.pick(level, x, y); return; }
    const g = v.grid, acts = [], notes = [];
    const things = info.all || [];
    const fireAct = (id, label) => {
      const row = fireRow(v, id);
      if (row && row.weapons.length) { acts.push([label, `fire ${id}`, "danger"]); return true; }
      if (row) notes.push(`${label}: ${row.why}.`);
      return false;
    };
    if (level === "sector") {
      const isMe = g.ship && g.ship[0] === x && g.ship[1] === y;
      const planet = things.find((c) => c.kind === "planet");
      if (isMe) {
        if (v.targets.docked && v.targets.docked.trades) acts.push([`Trade with ${v.targets.docked.name}…`, null, null, () => deckUI.open("buy")]);
        for (const it of ((v.deck && v.deck.here_items) || []).filter((k) => !k.guarded).slice(0, 3)) {
          acts.push([`Pick up ${it.ultimate ? "the Lodestone" : it.element.replace(/_/g, " ")}`, `pickup ${it.element}`]);
        }
        acts.push(["Scan this cell and sector", "scan"]);
        if (v.course) acts.push(["All stop", "stop"]);
      } else {
        acts.push([planet ? `Set course to dock at ${planet.name}` : "Set course here", `move ${x} ${y}`]);
        acts.push(["Course options…", null, null, () => deckUI.open("move", { x, y })]);
        const star = things.find((c) => c.kind === "star"), hole = things.find((c) => ["black_hole", "neutron_star", "wormhole"].includes(c.kind));
        if (hole) notes.push(`That is the ${hole.kind.replace(/_/g, " ")} itself.${hole.kind === "wormhole" ? "" : " Sailing into it is fatal."}`);
        else if (star) notes.push("That cell is a star. It drains your shields and pulls you in, and a heavy one destroys a ship the turn it arrives.");
      }
      for (const c of things.filter((k) => k.kind === "ship_ai" || k.kind === "ship_ai_battle").slice(0, 3)) {
        const t = (v.targets.ships || []).find((k) => k.id === c.id);
        if (fireAct(c.id, `Fire on the ${c.name}`)) acts.push(["Choose weapons…", null, null, () => deckUI.open("fire", { target: c.id })]);
        if (t && t.fighting) acts.push([`Offer peace to Captain ${t.captain}`, `peace offer ${t.captain_id}`]);
      }
      if (planet && !isMe) fireAct(planet.id, `Fire on ${planet.name}`);
      for (const c of things.filter((k) => k.kind === "ship_owned").slice(0, 3)) acts.push([`Take command of the ${c.name}`, `ship ${c.id}`]);
    } else if (level === "galaxy") {
      const here = g.here && g.here[0] === x && g.here[1] === y;
      if (here) acts.push(["Show this sector", "view follow"]);
      else {
        const why = deckUI ? deckUI.warpProblem({ gx: g.galaxy[0], gy: g.galaxy[1], sx: x, sy: y }) : null;
        if (why) notes.push(why); else acts.push([`Warp to sector ${x},${y}`, `warp ${g.galaxy[0]} ${g.galaxy[1]} ${x} ${y}`]);
        acts.push(["Warp options…", null, null, () => deckUI.open("warp", { gx: g.galaxy[0], gy: g.galaxy[1], sx: x, sy: y })]);
      }
    } else {
      const here = g.here && g.here[0] === x && g.here[1] === y;
      if (here) acts.push(["Show this galaxy", "view galaxy"]);
      else if ((g.galaxies || []).some((k) => k[0] === x && k[1] === y)) acts.push([`Warp to galaxy ${x},${y}…`, null, null, () => deckUI.openWarpTo(x, y)]);
    }
    if (!acts.length) return;
    const pop = $("#pop");
    pop.textContent = "";
    pop.append(el("h3", { text: info.title }), el("p", { text: info.sub }));
    for (const [label, line, tone, fn] of acts) {
      pop.append(el("button", { type: "button", class: tone || "", onclick: () => { closePop(); if (fn) fn(); else run(line); } },
        label, line ? el("code", { text: line }) : null));
    }
    for (const n of notes) pop.append(el("p", { class: "pop-note", text: n }));
    pop.hidden = false;
    $("#tip").hidden = true;
    const box = $(".chart-box").getBoundingClientRect(), cv = $("#chart").getBoundingClientRect();
    const left = cv.left - box.left + px + 10, top = cv.top - box.top + py + 10;
    pop.style.left = Math.max(4, Math.min(left, box.width - pop.offsetWidth - 4)) + "px";
    pop.style.top = Math.max(4, Math.min(top, box.height - pop.offsetHeight - 4)) + "px";
    pop.querySelector("button").focus({ preventScroll: true });
  }
  function closePop() { $("#pop").hidden = true; }

  // ================================================================ the console
  function log(kind, text, sev, type) {
    const l = el("div", { class: `l l-${kind} sev-${sev || (kind === "error" ? "alert" : kind === "ok" ? "good" : "info")}` });
    if (type) l.append(el("span", { class: "l-type", text: type.padEnd(9) + " " }));
    l.append(text);
    const box = $("#log");
    box.append(l);
    while (box.childElementCount > 400) box.firstElementChild.remove();
    box.scrollTop = box.scrollHeight;
  }
  function logHtml(html) {
    const d = el("div", { class: "l-html" });
    d.innerHTML = html;            // produced by the game's own Rich renderers on the server, never from the player's input
    $("#log").append(d);
    $("#log").scrollTop = $("#log").scrollHeight;
  }
  function logReplies(r) {
    if (!r) return;
    for (const x of r.replies || []) {
      if (x.kind === "html") logHtml(x.html);
      else log(x.kind, x.text, x.severity, x.kind === "event" ? x.type : "");
    }
    if (r.turn) {
      log("turn", `──── Turn ${r.turn.turn_no} ────`);
      let phase = null;
      for (const e of r.turn.events) {
        if (e.phase !== phase) { phase = e.phase; log("phase", PHASES[phase] || phase || "Events"); }
        log("event", e.text, e.severity, e.type || "");
      }
      if (!r.turn.events.length) log("event", "(no events)", "muted");
    }
  }

  async function run(line, confirmed) {
    line = String(line || "").trim();
    if (!line || st.busy) return { ok: false, text: "Wait for the last command to finish." };
    if (st.quota && st.quota.exhausted) { outOfTime(); return { ok: false, text: "No play time left this month." }; }
    let outcome = { ok: true, text: "" };
    closePop();
    const isEnd = /^end$/i.test(line);
    st.busy = true;
    document.body.classList.add("busy");
    $("#btn-end").disabled = true;
    if (isEnd) { $("#btn-end").classList.add("busy"); $("#btn-end").textContent = "Resolving…"; }
    if (!confirmed) log("me", line);
    try {
      const r = await api("POST", "/api/game", { action: "command", line, confirm: !!confirmed });
      if (r.game) render(r.game);
      const res = r.result || {};
      logReplies(res);
      if (res.confirm) {
        modal("Are you sure?", `<p>${esc(res.confirm.question)}</p>`, [["Not now", () => log("info", "Not sent.", "muted")],
          ["Yes, go ahead", () => run(res.confirm.line, true), "primary"]]);
      }
      if (res.mastery) mastery(res.mastery);
      if (res.game_over) gameOver(res.game_over);
      const bad = (res.replies || []).find((x) => x.kind === "error");
      if (bad) outcome = { ok: false, text: bad.text };
    } catch (e) {
      outcome = { ok: false, text: e.message };
      if (e.code === "out_of_time") outOfTime();
      else if (e.code === "no_game") { st.endedOnce = true; showStart("There is no game saved. Start a new one."); }
      else if (e.code !== "signed_out") log("error", e.message, "alert");
    } finally {
      st.busy = false;
      document.body.classList.remove("busy");
      $("#btn-end").classList.remove("busy");
      $("#btn-end").textContent = "End turn";
      $("#btn-end").disabled = !!(st.view && st.view.game_over);
    }
    return outcome;
  }

  // ---------------------------------------------------------------- autocomplete and history
  function words() {
    return (st.view && st.view.completions) || [];
  }
  function suggest() {
    const i = $("#in-cmd"), text = i.value.slice(0, i.selectionStart);
    const parts = text.split(/\s+/);
    const cur = parts[parts.length - 1].toLowerCase();
    let list = [];
    if (parts.length === 1) {
      list = st.commands.filter((c) => c.name.startsWith(cur)).map((c) => ({ word: c.name, note: c.syntax }));
    } else if (cur) {
      list = words().filter((w) => w.toLowerCase().startsWith(cur) && w.toLowerCase() !== cur).slice(0, 10).map((w) => ({ word: w, note: "" }));
    } else {
      const cmd = st.commands.find((c) => c.name === parts[0].toLowerCase());
      if (cmd) list = [{ word: null, note: cmd.syntax }];
    }
    st.suggest = list;
    st.sIdx = -1;
    const ul = $("#suggest");
    ul.textContent = "";
    if (!list.length || (list.length === 1 && list[0].word === cur)) { ul.hidden = true; return; }
    list.forEach((s, k) => {
      const li = el("li", { role: "option", "aria-selected": "false", onmousedown: (e) => { e.preventDefault(); take(k); } },
        el("span", { text: s.word || "" }), el("small", { text: s.note }));
      ul.append(li);
    });
    ul.hidden = false;
  }
  function take(k) {
    const s = st.suggest[k];
    if (!s || !s.word) return;
    const i = $("#in-cmd"), pos = i.selectionStart, before = i.value.slice(0, pos), after = i.value.slice(pos);
    const start = before.search(/\S*$/);
    i.value = before.slice(0, start) + s.word + " " + after.trimStart();
    const at = start + s.word.length + 1;
    i.setSelectionRange(at, at);
    suggest();
  }
  function onCmdKey(e) {
    const ul = $("#suggest"), open = !ul.hidden && st.suggest.some((s) => s.word);
    if (open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const n = st.suggest.length;
      st.sIdx = (st.sIdx + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
      Array.from(ul.children).forEach((li, k) => li.setAttribute("aria-selected", String(k === st.sIdx)));
      return;
    }
    if (open && e.key === "Tab") { e.preventDefault(); take(st.sIdx >= 0 ? st.sIdx : 0); return; }
    if (open && e.key === "Enter" && st.sIdx >= 0) { e.preventDefault(); take(st.sIdx); return; }
    if (e.key === "Escape") { ul.hidden = true; return; }
    if (!open && (e.key === "ArrowUp" || e.key === "ArrowDown") && st.history.length) {
      e.preventDefault();
      st.hIdx = Math.max(-1, Math.min(st.history.length - 1, st.hIdx + (e.key === "ArrowUp" ? 1 : -1)));
      e.target.value = st.hIdx >= 0 ? st.history[st.hIdx] : "";
    }
  }
  function onCmdSubmit(e) {
    e.preventDefault();
    const i = $("#in-cmd"), line = i.value.trim();
    if (!line) return;
    st.history.unshift(line);
    st.history = st.history.slice(0, 50);
    st.hIdx = -1;
    i.value = "";
    $("#suggest").hidden = true;
    run(line);
  }

  // ================================================================ play time
  function setQuota(q) {
    st.quota = q;
    paintClock();
  }
  function idle() {
    const q = st.quota || {};
    return document.visibilityState !== "visible" || Date.now() - st.lastInput > (q.idle_after_s || 300) * 1000;
  }
  function paintClock() {
    const q = st.quota, c = $("#clock");
    if (!q) return;
    const paused = idle();
    if (q.unlimited) c.textContent = "Unlimited play";
    else if (q.exhausted) c.textContent = "No play time left";
    else c.textContent = `${hm(q.remaining_s)} left${paused ? " (paused)" : ""}`;
    c.title = q.unlimited ? "The owner’s account has no time limit." :
      `Play time this month: ${hm(q.used_s)} of ${hm(q.limit_s)} used. Time only counts while this tab is open and you are active. Resets ${resetDate(q.resets_at)}.`;
    c.classList.toggle("paused", !q.unlimited && paused);
    c.classList.toggle("low", !q.unlimited && q.remaining_s < 1800);
  }
  function startPings() {
    stopPings();
    const every = ((st.quota && st.quota.ping_interval_s) || 60) * 1000;
    st.pingTimer = setInterval(async () => {
      paintClock();
      if (idle() || st.busy) return;
      try { await api("POST", "/api/ping"); } catch (e) { /* the next one will try again */ }
      if (st.quota && st.quota.exhausted) outOfTime();
    }, every);
  }
  function stopPings() { if (st.pingTimer) clearInterval(st.pingTimer); st.pingTimer = null; }
  function touched() {
    const wasIdle = idle();
    st.lastInput = Date.now();
    if (wasIdle) paintClock();
  }

  function outOfTime() {
    const q = st.quota || {};
    modal("Out of play time",
      `<p>You have played your ${hm(q.limit_s || 18000)} for this month. Your game is saved exactly as you left it.</p>
       <p>Play time starts again on ${esc(resetDate(q.resets_at))}.</p>`,
      [["Sign out", () => Auth.signOut()], ["Close", null, "primary"]]);
  }

  // ================================================================ modals, game over, mastery
  function modal(title, html, actions) {
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = html;
    const box = $("#modal-actions");
    box.textContent = "";
    for (const [label, fn, tone] of actions) {
      box.append(el("button", { type: "button", class: "btn " + (tone === "primary" ? "btn-lantern" : "btn-ghost"),
                                onclick: () => { closeModal(); if (fn) fn(); } }, label));
    }
    $("#modal").hidden = false;
    (box.querySelector(".btn-lantern") || box.querySelector("button")).focus();
  }
  function closeModal() { $("#modal").hidden = true; const i = $("#in-cmd"); if (!$("#screen-game").hidden) i.focus({ preventScroll: true }); }

  function guide() {
    modal("How to play", $("#guide").innerHTML, [["Start playing", null, "primary"]]);
  }

  function gameOver(p) {
    st.endedOnce = true;
    const s = p.summary || {};
    const cells = [["Turns", p.turn_no], ["Sectors visited", s.sectors_visited], ["Mutinies", s.mutinies], ["Fear", s.fear], ["Respect", s.respect],
                   ["Gold / silver", `${s.gold} / ${s.silver}`]].map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("");
    modal("Game over", `<p>${esc(p.cause)}.</p><dl class="summary">${cells}</dl>`,
      [["Look at the chart", null], ["Start a new game", () => { $("#in-seed").value = ""; newGame(); }, "primary"]]);
  }

  function mastery(p) {
    fireworks();
    modal("Master of Starbour", `<p>${esc(p.cause)}.</p><p>Your wealth and supplies no longer run out, and the game goes on: the universe is yours to roam.</p>`,
      [["Carry on", null, "primary"]]);
  }

  function fireworks() {
    if (reduced) return;
    const c = $("#fireworks"), ctx = c.getContext("2d");
    c.hidden = false;
    c.width = innerWidth; c.height = innerHeight;
    const parts = [], cols = ["#ffb547", "#38dce6", "#e86eff", "#5be49b", "#fff2b0"];
    for (let b = 0; b < 7; b++) {
      const x = innerWidth * (0.15 + Math.random() * 0.7), y = innerHeight * (0.15 + Math.random() * 0.4), col = cols[b % cols.length], t0 = b * 380;
      for (let i = 0; i < 70; i++) { const a = Math.random() * 6.283, v = 1 + Math.random() * 4; parts.push({ x, y, vx: Math.cos(a) * v, vy: Math.sin(a) * v, col, t0 }); }
    }
    const start = performance.now();
    (function step(t) {
      const age = t - start;
      ctx.clearRect(0, 0, c.width, c.height);
      for (const p of parts) {
        const k = (age - p.t0) / 16;
        if (k < 0 || k > 110) continue;
        ctx.globalAlpha = Math.max(0, 1 - k / 110);
        ctx.fillStyle = p.col;
        ctx.fillRect(p.x + p.vx * k, p.y + p.vy * k + 0.02 * k * k, 2.5, 2.5);
      }
      if (age < 5200) requestAnimationFrame(step); else c.hidden = true;
    })(start);
  }

  // ================================================================ wiring
  function wire() {
    $("#form-auth").addEventListener("submit", onAuthSubmit);
    $$("#form-auth .tab").forEach((t) => t.addEventListener("click", () => setMode(t.dataset.mode)));
    $$("#form-auth [data-goto]").forEach((b) => b.addEventListener("click", async () => {
      const go = b.dataset.goto;
      if (go === "resend") {
        const email = $("#in-email").value.trim().toLowerCase();
        try { await Auth.resend(email); authMsg(`A new code is on its way to ${email}.`, "good"); } catch (e) { authMsg(e.message, "bad"); }
        return;
      }
      setMode(go);
    }));
    $("#btn-google").addEventListener("click", () => {
      if (C.devAuth) { authMsg("Google sign-in is not available on this test copy.", "bad"); return; }
      Auth.googleStart();
    });
    $("#btn-new").addEventListener("click", newGame);
    $$(".js-signout").forEach((b) => b.addEventListener("click", () => Auth.signOut()));
    $("#btn-menu").addEventListener("click", (e) => {
      const m = $("#menu"), open = m.hidden;
      m.hidden = !open;
      e.currentTarget.setAttribute("aria-expanded", String(open));
      if (open) m.querySelector("button").focus();
    });
    document.addEventListener("click", (e) => {
      if (!e.target.closest(".bar-right")) { $("#menu").hidden = true; $("#btn-menu").setAttribute("aria-expanded", "false"); }
      if (!e.target.closest("#pop") && !e.target.closest("#chart")) closePop();
    });
    $("#btn-guide").addEventListener("click", () => { $("#menu").hidden = true; guide(); });
    $("#btn-newgame").addEventListener("click", () => {
      $("#menu").hidden = true;
      modal("Start a new game?", "<p>Your current game will be deleted and a new universe built from a random seed.</p>",
        [["Keep playing", null], ["Start a new game", () => { $("#in-seed").value = ""; newGame(); }, "primary"]]);
    });
    $$(".level").forEach((b) => b.addEventListener("click", () => {
      if (st.view && st.view.level !== b.dataset.level) run(b.dataset.level === "sector" ? "view follow" : `view ${b.dataset.level}`);
    }));
    $$(".panetab").forEach((b) => b.addEventListener("click", () => {
      st.pane = b.dataset.pane;
      $$(".panetab").forEach((t) => t.setAttribute("aria-selected", String(t === b)));
      $$(".pane").forEach((p) => { p.hidden = p.id !== "pane-" + st.pane; });
      fitReport();
    }));
    addEventListener("resize", fitReport);
    $(".panetab[data-pane=near]").setAttribute("aria-selected", "true");
    $("#btn-end").addEventListener("click", () => run("end"));
    $("#form-cmd").addEventListener("submit", onCmdSubmit);
    $("#in-cmd").addEventListener("input", suggest);
    $("#in-cmd").addEventListener("keydown", onCmdKey);
    $("#in-cmd").addEventListener("blur", () => setTimeout(() => { $("#suggest").hidden = true; }, 120));
    $("#modal").addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { closePop(); if (deckUI && $("#modal").hidden) deckUI.close(); }
    });
    for (const ev of ["keydown", "pointerdown", "pointermove", "wheel", "touchstart"]) addEventListener(ev, touched, { passive: true });
    document.addEventListener("visibilitychange", paintClock);
  }

  async function boot() {
    wire();
    try {
      await Auth.handleRedirect();
    } catch (e) {
      return showSignin(e.message, "bad");
    }
    if (!Auth.session()) return showSignin();
    start();
  }

  boot();
})();
