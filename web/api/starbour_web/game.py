"""One player's game, driven one request at a time - the web stand-in for T1 + the engine (BUS-04, D-57).

The desktop game keeps the engine running in its own process and talks to it over
ZeroMQ.  On the web there is no long-lived process: each request loads the player's
save, builds the real ``starbour.engine.server.Engine`` around it with the bus switched
off (``bus=False``, the same mode the headless sim uses, D-55), feeds it what T1 would
have sent, and saves again.  Nothing in ``starbour/`` is changed or copied:

* order parsing is ``starbour.commands.parse``,
* immediate orders, queued orders, ``new`` and turn resolution are ``Engine.handle`` and
  ``Engine.handle_order`` exactly as the bus engine runs them,
* the save document is the one ``starbour.engine.save`` writes and reads (C6),
* the lines T1 answers itself (help, status, fleet, shields) and the confirmations it asks
  (end with a hazard countdown or a battle and no fire order, a fire order that starts a
  fight, new) follow ``starbour/terminals/command.py`` ``handle_line`` step for step.

What the engine would have published is caught by overriding ``Engine._publish`` and is
handed back to the page as ``replies``.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from starbour.bus import messages as M
from starbour.commands.parse import WEAPON_WORDS, CommandError, parse, parse_help, parse_view
from starbour.config import GameConfig
from starbour.engine import save as S
from starbour.engine.server import Engine
from starbour.terminals import render_command as RC

from starbour_web import viewmodel as V

QUIT_TEXT = "Nothing to quit on the web: your game is saved after every command. Close the tab whenever you like."


@dataclass
class Result:
    """What one request produced: lines for the console, a question to confirm, the resolved turn, the end of a game."""

    replies: list[dict] = field(default_factory=list)
    confirm: dict | None = None
    turn: dict | None = None
    game_over: dict | None = None
    mastery: dict | None = None

    def say(self, kind: str, text: str = "", severity: str = "info", html: str | None = None, type_: str = "") -> None:
        reply = {"kind": kind, "severity": severity, "text": text}
        if html is not None:
            reply["html"] = html
        if type_:
            reply["type"] = type_
        self.replies.append(reply)

    def to_dict(self) -> dict:
        return {"replies": self.replies, "confirm": self.confirm, "turn": self.turn, "game_over": self.game_over,
                "mastery": self.mastery}


class _WebEngine(Engine):
    """The real engine with its publisher swapped for a list (no sockets, no hello timer)."""

    def __init__(self, *args, **kwargs) -> None:
        self.outbox: list[tuple[str, dict]] = []
        super().__init__(*args, **kwargs)

    def _publish(self, topic: str, payload: dict) -> int:
        self.outbox.append((topic, payload))
        return 0

    def publish_hello(self) -> None:   # the page asks for the state; there is no 2 s hello on the web
        return None


class WebGame:
    """Load -> act -> dump.  ``doc`` is the save document (``starbour.engine.save`` C6) or None for a new game."""

    def __init__(self, cfg: GameConfig, doc: dict | None, seed: int | None = None) -> None:
        self.cfg = cfg
        self._dir = Path(tempfile.mkdtemp(prefix="starbour-"))
        self._path = self._dir / "game.json"
        if doc is not None:
            self._path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        self.engine = _WebEngine(cfg, seed=seed, save_path=self._path, bus=False, resume=doc is not None)
        self.new = not self.engine.resumed
        if self.new:
            self.engine.autosave()

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)

    def __enter__(self) -> "WebGame":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def dump(self) -> dict | None:
        """The save document after this request, or None once the game is over (OV-09c: the save is deleted)."""
        self.engine.autosave()     # also saves queued orders, which the desktop engine keeps in memory between turns
        if not self._path.is_file():
            return None
        return S.load_document(self._path)

    # ------------------------------------------------------------------ helpers
    @property
    def snapshot(self) -> dict:
        return self.engine.state.snapshot()

    def view(self) -> dict:
        return V.build_view(self.snapshot, self.cfg)

    def _ship_id(self) -> str:
        return str(self.engine.state.player.active_ship or "")

    def _send(self, topic: str, payload: dict, result: Result) -> None:
        """Hand one message to the engine and turn what it publishes into replies."""
        self.engine.outbox.clear()
        self.engine.handle(topic, payload)
        self._collect(result)

    def _collect(self, result: Result) -> None:
        for topic, payload in self.engine.outbox:
            if topic == M.ORDER_ACCEPTED:
                text = str(payload.get("text") or f"queued as order {payload.get('queue_position')} for this turn")
                result.say("ok", f"ok: {text}", "good")
            elif topic == M.ORDER_REJECTED:
                result.say("error", f"rejected: {payload.get('reason', '')}", "alert")
            elif topic == M.EVENT_LOG:
                if payload.get("severity") == "muted" and str(payload.get("text", "")).startswith("autosaved"):
                    continue
                if any(r["kind"] == "ok" and r["text"] == f"ok: {payload.get('text', '')}" for r in result.replies):
                    continue   # an immediate order's reply and its log line say the same thing (scan, orders): show it once
                result.say("event", str(payload.get("text", "")), str(payload.get("severity", "info")), type_=str(payload.get("type", "")))
            elif topic == M.TURN_RESOLVED:
                events = [{k: e.get(k) for k in ("phase", "type", "severity", "text")} for e in payload.get("events") or []]
                result.turn = {"turn_no": int(payload.get("turn_no", 0)), "events": events}
            elif topic == M.GAME_OVER:
                result.game_over = payload
            elif topic == M.GAME_MASTERY:
                result.mastery = payload
        self.engine.outbox.clear()

    # ------------------------------------------------------------------ one command line
    def command(self, line: str, confirmed: bool = False) -> Result:
        """T1 ``handle_line`` for the web (UX-01...09, CMD-01...21).  ``confirmed`` answers a question this method asked."""
        result = Result()
        line = (line or "").strip()
        if not line:
            return result
        snap = self.snapshot
        try:
            order = parse(line, self._ship_id())
        except CommandError as e:
            result.say("error", str(e), "alert")
            return result
        cmd, args = order.command, list(order.args)
        if cmd == "help":
            topic = parse_help(args)
            result.say("html", f"help {topic or ''}".strip(), html=V.rich_html(RC.render_help(topic, 96, self.cfg, snap), 96))
        elif cmd == "status":
            result.say("html", "status", html=V.rich_html_lines(RC.status_lines(snap, self.cfg), 110))
        elif cmd == "fleet":
            result.say("html", "fleet", html=V.rich_html(RC.fleet_table(snap), 110))
        elif cmd == "shields":
            result.say("html", "shields", html=V.rich_html_lines(RC.shields_lines(snap), 110))
        elif cmd == "view":
            level = parse_view(args)
            self._send(M.VIEW_CHANGED, M.ViewChanged(level).to_dict(), result)
            result.say("ok", f"grid view: {level}", "good")
        elif cmd == "end":
            self._end(snap, confirmed, result)
        elif cmd == "fire":
            target_text = args[1] if args and args[0].lower() in WEAPON_WORDS and len(args) > 1 else (args[0] if args else "")
            target, tcap, fighting = RC.battle_with(snap, target_text) if target_text else (None, None, False)
            if target is not None and tcap is not None and not fighting and not confirmed:
                result.confirm = {"question": f"Start a fight with {tcap.get('name', tcap.get('id'))}? "
                                              f"Respect −{self.cfg.respect_start_fight_delta}", "line": line}
                return result
            self._order(cmd, args, result)
        elif cmd == "quit":
            result.say("info", QUIT_TEXT, "info")
        elif cmd == "new":
            if not snap.get("game_over") and not confirmed:
                result.confirm = {"question": "Start a new game? The current game is deleted.", "line": line}
                return result
            self._order(cmd, args, result)
        else:
            self._order(cmd, args, result)
        return result

    def _order(self, cmd: str, args: list[str], result: Result) -> None:
        payload = M.OrderSubmitted(cmd, list(args), self._ship_id(), self.engine.state.turn_no, "web").to_dict()
        self._send(M.ORDER_SUBMITTED, payload, result)

    def _end(self, snap: dict, confirmed: bool, result: Result) -> None:
        """CMD-17 / UX-04 / UX-06: the same two questions T1 asks before ending a turn."""
        if snap.get("game_over"):
            result.say("error", "game over - start a new game (CMD-19)", "alert")
            return
        cap = (snap.get("captains") or {}).get(snap.get("player_id")) or {}
        ship = (snap.get("ships") or {}).get(cap.get("active_ship")) or {}
        if not confirmed:
            hz = ship.get("hazard") if isinstance(ship.get("hazard"), dict) else None
            if hz is not None and not any(o.get("command") in ("move", "escape", "warp") for o in ship.get("orders") or []):
                kind = str(hz.get("kind", "hazard")).replace("_", " ")
                result.confirm = {"question": f"A {kind} is pulling you in ({hz.get('turns_left')} turn(s) left) and no move or warp "
                                              f"is queued. End the turn anyway?", "line": "end"}
                return
            if ship.get("in_battle") and not any(o.get("command") == "fire" for o in ship.get("orders") or []):
                result.confirm = {"question": f"No fire order for {ship.get('name', 'your ship')} this turn — end anyway?", "line": "end"}
                return
        self._send(M.TURN_END, M.TurnEnd(self.engine.state.turn_no).to_dict(), result)
        if result.turn is not None:
            result.say("ok", f"turn {result.turn['turn_no']} resolved", "good")
