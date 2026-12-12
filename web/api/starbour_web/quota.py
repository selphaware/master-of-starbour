"""Play time: unlimited for the owner, a monthly allowance for everyone else.

How time is counted (the page and the server together):

* The page sends a ping every PING_INTERVAL_S while the tab is visible and the player has
  touched the keyboard, mouse or screen in the last IDLE_AFTER_S.  Every game request is a
  ping too.
* Each ping is credited with the time since the previous one, but never more than
  CREDIT_CAP_S.  The first ping after a break is credited with nothing.  So a hidden tab,
  an idle player or a closed browser stops the clock, and a page that stops pinging cannot
  play for free: its next request still costs up to CREDIT_CAP_S.
* The allowance is per calendar month in UTC and starts again at 00:00 UTC on the 1st.
* Once the allowance is used up, game requests are refused (the page shows when it
  resets); the player's game stays saved.

The rules are pure functions; ``DynamoQuota`` is the only part that talks to AWS.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass

MONTHLY_LIMIT_S = 5 * 3600     # five hours a month for everyone but the owner
CREDIT_CAP_S = 90              # the most one ping can add
PING_INTERVAL_S = 60           # the page's ping cadence (also in site/app.js)
IDLE_AFTER_S = 300             # the page stops pinging after this long without input (also in site/app.js)


def month_of(now: float) -> str:
    return dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m")


def resets_at(now: float) -> str:
    """00:00 UTC on the first day of next month, ISO 8601."""
    d = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    nxt = dt.datetime(d.year + (d.month == 12), d.month % 12 + 1, 1, tzinfo=dt.timezone.utc)
    return nxt.isoformat().replace("+00:00", "Z")


def credit(last_ping: float | None, now: float) -> int:
    """Seconds to add for a ping at ``now`` after one at ``last_ping``."""
    if last_ping is None:
        return 0
    gap = now - float(last_ping)
    if gap <= 0:
        return 0
    return int(min(gap, CREDIT_CAP_S))


@dataclass
class Usage:
    month: str
    used_s: int
    unlimited: bool
    now: float

    @property
    def limit_s(self) -> int | None:
        return None if self.unlimited else MONTHLY_LIMIT_S

    @property
    def remaining_s(self) -> int | None:
        return None if self.unlimited else max(0, MONTHLY_LIMIT_S - self.used_s)

    @property
    def exhausted(self) -> bool:
        return not self.unlimited and self.used_s >= MONTHLY_LIMIT_S

    def to_dict(self) -> dict:
        return {"month": self.month, "used_s": self.used_s, "limit_s": self.limit_s, "remaining_s": self.remaining_s,
                "unlimited": self.unlimited, "exhausted": self.exhausted, "resets_at": resets_at(self.now),
                "ping_interval_s": PING_INTERVAL_S, "idle_after_s": IDLE_AFTER_S}


class MemoryQuota:
    """The store for tests: {(uid, month): (used_s, last_ping)}."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[int, float | None]] = {}

    def ping(self, uid: str, unlimited: bool, now: float | None = None) -> Usage:
        now = time.time() if now is None else now
        month = month_of(now)
        used, last = self.rows.get((uid, month), (0, None))
        used += credit(last, now)
        self.rows[(uid, month)] = (used, now)
        return Usage(month, used, unlimited, now)


class DynamoQuota:
    """One item per player per month: pk "user#<uid>", sk "month#YYYY-MM", used_s, last_ping."""

    def __init__(self, table_name: str, client=None) -> None:
        if client is None:
            import boto3
            client = boto3.client("dynamodb")
        self.ddb = client
        self.table = table_name

    def ping(self, uid: str, unlimited: bool, now: float | None = None) -> Usage:
        from botocore.exceptions import ClientError
        now = time.time() if now is None else now
        month = month_of(now)
        key = {"pk": {"S": f"user#{uid}"}, "sk": {"S": f"month#{month}"}}
        for _ in range(3):   # optimistic: two pings racing must not both be credited for the same gap
            item = self.ddb.get_item(TableName=self.table, Key=key, ConsistentRead=True).get("Item") or {}
            last = float(item["last_ping"]["N"]) if "last_ping" in item else None
            add = credit(last, now)
            cond = "attribute_not_exists(last_ping)" if last is None else "last_ping = :prev"
            values = {":now": {"N": repr(now)}, ":add": {"N": str(add)}, ":zero": {"N": "0"},
                      ":exp": {"N": str(int(now) + 400 * 86400)}}
            if last is not None:
                values[":prev"] = item["last_ping"]
            try:
                out = self.ddb.update_item(
                    TableName=self.table, Key=key,
                    UpdateExpression="SET last_ping = :now, used_s = if_not_exists(used_s, :zero) + :add, expires_at = :exp",
                    ConditionExpression=cond, ExpressionAttributeValues=values, ReturnValues="ALL_NEW")
                return Usage(month, int(out["Attributes"]["used_s"]["N"]), unlimited, now)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
        item = self.ddb.get_item(TableName=self.table, Key=key, ConsistentRead=True).get("Item") or {}
        return Usage(month, int(item.get("used_s", {}).get("N", 0)), unlimited, now)
