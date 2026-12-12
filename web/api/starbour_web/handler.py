"""The site's API: one Lambda behind an HTTP API whose JWT authoriser has already checked the sign-in token.

    GET  /api/me     who is signed in, their play time this month, whether a game is saved
    POST /api/ping   count play time (the page sends one a minute while the player is active)
    POST /api/game   {"action": "load"}                          the saved game, or none
                     {"action": "new", "seed": n?}               start a new game
                     {"action": "command", "line": "...", "confirm": bool}   one command line, as typed in T1

Every request counts as a ping (quota.py).  ``new`` and ``command`` are refused once a
player's monthly allowance is used up; ``me``, ``ping`` and ``load`` still answer, so the
page can say why and when it resets.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import logging
import os
import time

from starbour import paths
from starbour.commands.catalogue import COMMANDS
from starbour.config import GameConfig, load_config

from starbour_web.game import WebGame
from starbour_web.quota import DynamoQuota, MemoryQuota
from starbour_web.store import MemoryStore, S3Store

log = logging.getLogger("starbour_web")
log.setLevel(logging.INFO)
MAX_LINE = 300
OWNERS_TTL_S = 300


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: dict | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra or {}


def user_key(email: str) -> str:
    """The same key ML Professor uses: signing in by Google or by password reaches the same game and the same allowance."""
    return "u" + hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:24]


def identity(claims: dict, owners: set[str]) -> dict:
    email = str(claims.get("email") or "").strip().lower()
    verified = str(claims.get("email_verified", "")).lower() == "true"
    if not email or not verified:
        raise ApiError(403, "email_not_confirmed", "Confirm your email address before playing.")
    return {"email": email, "uid": user_key(email), "owner": email in owners}


class App:
    def __init__(self, cfg: GameConfig, store, quota, owners) -> None:
        self.cfg, self.store, self.quota, self._owners = cfg, store, quota, owners

    def owners(self) -> set[str]:
        return self._owners() if callable(self._owners) else set(self._owners)

    def handle(self, method: str, path: str, claims: dict, body: dict) -> dict:
        who = identity(claims, self.owners())
        usage = self.quota.ping(who["uid"], who["owner"])
        out: dict = {"quota": usage.to_dict()}
        route = (method.upper(), path.rstrip("/"))
        if route == ("GET", "/api/me"):
            out.update({"email": who["email"], "owner": who["owner"], "has_game": self.store.load(who["uid"]) is not None,
                        "commands": [{"name": c.name, "syntax": c.syntax, "when": c.when} for c in COMMANDS.values() if c.available]})
            return out
        if route == ("POST", "/api/ping"):
            return out
        if route != ("POST", "/api/game"):
            raise ApiError(404, "not_found", f"no route {method} {path}")
        action = str(body.get("action") or "")
        if action == "load":
            doc = self.store.load(who["uid"])
            if doc is None:
                out["game"] = None
                return out
            with WebGame(self.cfg, doc) as g:
                out["game"] = g.view()
            return out
        if action not in ("new", "command"):
            raise ApiError(400, "bad_action", "action must be load, new or command")
        if usage.exhausted:
            raise ApiError(403, "out_of_time", "You have used this month's play time.", {"quota": usage.to_dict()})
        if action == "new":
            seed = body.get("seed")
            if seed is not None and (not isinstance(seed, int) or not 1 <= seed < 2**31):
                raise ApiError(400, "bad_seed", "seed must be a whole number from 1 to 2147483647")
            with WebGame(self.cfg, None, seed=seed) as g:
                self._persist(who["uid"], g)
                out["game"] = g.view()
                out["result"] = {"replies": [{"kind": "ok", "severity": "highlight", "type": "system",
                                              "text": f"New game: seed {g.engine.state.seed}; {len(g.engine.state.captains) - 1} AI captains"}]}
            return out
        line = str(body.get("line") or "").strip()
        if not line or len(line) > MAX_LINE:
            raise ApiError(400, "bad_line", f"type a command of 1 to {MAX_LINE} characters")
        doc = self.store.load(who["uid"])
        if doc is None:
            raise ApiError(409, "no_game", "There is no game saved - start a new one.")
        with WebGame(self.cfg, doc) as g:
            result = g.command(line, bool(body.get("confirm")))
            self._persist(who["uid"], g)
            out["result"] = result.to_dict()
            out["game"] = g.view()
        return out

    def _persist(self, uid: str, g: WebGame) -> None:
        doc = g.dump()
        if doc is None:
            self.store.delete(uid)       # OV-09c: game over deletes the save
        else:
            self.store.save(uid, doc)


# ---------------------------------------------------------------------- Lambda glue
_app: App | None = None
_owners_cache: tuple[float, set[str]] = (0.0, set())


def _owners_from_ssm() -> set[str]:
    global _owners_cache
    now = time.time()
    if now - _owners_cache[0] < OWNERS_TTL_S:
        return _owners_cache[1]
    import boto3
    value = boto3.client("ssm").get_parameter(Name=os.environ["OWNER_PARAM"])["Parameter"]["Value"]
    _owners_cache = (now, {v.strip().lower() for v in value.split(",") if "@" in v})
    return _owners_cache[1]


def app() -> App:
    global _app
    if _app is None:
        cfg = load_config(os.environ.get("STARBOUR_CONFIG") or paths.config_path())
        if os.environ.get("SAVES_BUCKET"):
            _app = App(cfg, S3Store(os.environ["SAVES_BUCKET"]), DynamoQuota(os.environ["QUOTA_TABLE"]), _owners_from_ssm)
        else:   # local runs and tests
            _app = App(cfg, MemoryStore(), MemoryQuota(), {e for e in os.environ.get("OWNER_EMAILS", "").split(",") if e})
    return _app


def _respond(status: int, payload: dict, accept_gzip: bool) -> dict:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"}
    if accept_gzip and len(raw) > 1024:
        headers["content-encoding"] = "gzip"
        return {"statusCode": status, "headers": headers, "isBase64Encoded": True,
                "body": base64.b64encode(gzip.compress(raw, compresslevel=5)).decode("ascii")}
    return {"statusCode": status, "headers": headers, "body": raw.decode("utf-8")}


def handler(event: dict, context=None) -> dict:
    http = (event.get("requestContext") or {}).get("http") or {}
    method, path = str(http.get("method", "GET")), str(event.get("rawPath", "/"))
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    accept_gzip = "gzip" in str(headers.get("accept-encoding", ""))
    claims = (((event.get("requestContext") or {}).get("authorizer") or {}).get("jwt") or {}).get("claims") or {}
    t0 = time.perf_counter()
    try:
        raw = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw).decode("utf-8")
        if len(raw) > 4096:
            raise ApiError(413, "too_large", "request too large")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            raise ApiError(400, "bad_json", "the request body is not JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "bad_json", "the request body must be a JSON object")
        payload = app().handle(method, path, claims, body)
        status = 200
    except ApiError as e:
        status, payload = e.status, {"error": e.code, "message": e.message, **e.extra}
    except Exception:   # noqa: BLE001 - logged with its traceback; the page gets a plain 500
        log.exception("unhandled error on %s %s", method, path)
        status, payload = 500, {"error": "server_error", "message": "Something went wrong on the server. Try again."}
    log.info(json.dumps({"method": method, "path": path, "status": status, "ms": round((time.perf_counter() - t0) * 1000, 1)}))
    return _respond(status, payload, accept_gzip)
