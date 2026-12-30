"""Read-only day reconciliation of device-selected mobile v1 records.

Only the current pairing's receipt rows can prove a result. Missing means
missing from that evidenced pairing, not absent from the entire vault.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import struct
import time

import hub
import sync_diagnostics as diagnostics

ROUTE = "/api/v1/sync/day-check"
PAGE = 100
PAGES = 100
MAX_BYTES = 16 * 1024
MAX_AGE = 300
RUN_AGE = 120
DAYS = 7
SOURCES = {k: v for k, v in diagnostics.SOURCES.items() if k != "recording"}
STATUSES = ("verified", "missing", "conflict", "expired", "unknown")
_FIELDS = {"v", "day", "offset", "source", "run", "page", "last", "state", "items"}
_HEX = re.compile(r"[0-9a-f]{64}")
_RUN = re.compile(r"[0-9a-f]{32}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def today(offset):
    return datetime.now(timezone(timedelta(minutes=offset))).date()


def _micros(stamp):
    delta = hub.instant(stamp) - _EPOCH
    return str((delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds)


def fingerprint(event):
    """Return the existing stable UID and the exact mobile content's normalized version."""
    uid = hub.validate(event)[0]
    mobile = ("phone", "android_usage") if event["kind"] == "phone" else ("health", "health_connect")
    if (event["kind"], event["source"]) != mobile:
        raise ValueError("not a mobile record")
    d = event["data"]
    fields = [uid, _micros(event["start"]), _micros(event["end"])]
    if event["kind"] == "phone":
        fields.append(d["app"])
    else:
        fields.extend((d["metric"], d["origin"], d["unit"], struct.pack(">d", d["value"]).hex()))
    return [uid, hashlib.sha256("\0".join(fields).encode()).hexdigest()]


def _valid(data):
    if (set(data) != _FIELDS or type(data["v"]) is not int or data["v"] != 1
            or type(data["offset"]) is not int or abs(data["offset"]) > 840
            or not isinstance(data["day"], str) or not _DATE.fullmatch(data["day"])
            or not isinstance(data["run"], str) or not _RUN.fullmatch(data["run"])
            or type(data["page"]) is not int or not 0 <= data["page"] < PAGES
            or type(data["last"]) is not bool
            or not isinstance(data["source"], str) or data["source"] not in SOURCES
            or data["state"] not in ("ready", "unknown")
            or not isinstance(data["items"], list) or len(data["items"]) > PAGE):
        raise ValueError("invalid day check")
    day = date.fromisoformat(data["day"])
    if not 0 <= (today(data["offset"]) - day).days < DAYS:
        raise ValueError("date outside the selectable window")
    if data["state"] == "unknown":
        if data["items"] or data["page"] or not data["last"]:
            raise ValueError("unknown scope cannot report data")
    elif ((not data["last"] and (not data["items"] or data["page"] == PAGES-1))
          or (not data["items"] and data["page"])):
        raise ValueError("invalid day check page")
    items = {}
    for pair in data["items"]:
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(isinstance(x, str) and _HEX.fullmatch(x) for x in pair)
                or pair[0] in items):
            raise ValueError("invalid event fingerprint")
        items[pair[0]] = pair[1]
    return day, items


def _scope(db, owner, day, offset, source):
    """A readable receipt with this owner, day and source is required for absence claims."""
    kind, origin = ("phone", "android_usage") if source == "usage" else ("health", "health_connect")
    axis = "end" if source == "sleep" else "start"
    begin = int(datetime.combine(day, datetime.min.time(),
                                tzinfo=timezone(timedelta(minutes=offset))).timestamp())
    # Day index narrows the candidate set despite original stored ISO offsets remaining untouched.
    params = (owner, kind, (day-timedelta(days=2)).isoformat(),
              (day+timedelta(days=2)).isoformat(), begin, begin+86400, origin)
    where = (f"r.owner=? AND e.kind=? AND e.day BETWEEN ? AND ? "
             f"AND e.{axis}>=? AND e.{axis}<? AND json_extract(e.payload, '$.source')=?")
    if kind == "health":
        where += " AND json_extract(e.payload, '$.data.metric')=?"
        params += (source,)
    return bool(db.execute("SELECT 1 FROM hub_events e JOIN sync_receipts r USING(uid) WHERE "
                           + where + " LIMIT 1", params).fetchone())


def _states(db, owner, day, offset, source, items, cutoff, context):
    if context != "proof":
        return [context for _ in items]
    if not items:
        return []
    slots = ",".join("?" for _ in items)
    rows = {uid: (json.loads(raw), stored_day) for uid, raw, stored_day in db.execute(
        "SELECT e.uid,e.payload,e.day FROM hub_events e JOIN sync_receipts r USING(uid) "
        f"WHERE r.owner=? AND e.uid IN ({slots})", (owner, *items))}
    frozen = timezone(timedelta(minutes=offset))
    result = []
    for uid, version in items.items():
        if uid not in rows:
            result.append("missing")
            continue
        event, stored_day = rows[uid]
        wire_source = diagnostics.source(event)
        stamp = hub.instant(event["end" if source == "sleep" else "start"]).astimezone(frozen)
        origin = "android_usage" if source == "usage" else "health_connect"
        if wire_source != source or event["source"] != origin or stamp.date() != day:
            result.append("unknown")
        elif not hmac.compare_digest(fingerprint(event)[1], version):
            result.append("conflict")
        elif stored_day < cutoff:
            result.append("expired")
        else:
            result.append("verified")
    return result


@dataclass
class Run:
    at: float
    key: tuple
    context: tuple
    index: int = -1
    digest: bytes = b""
    response: dict | None = None
    complete: bool = False
    seen: set = field(default_factory=set)
    counts: Counter = field(default_factory=Counter)


class Daily:
    """Ephemeral, one paginated run per pairing; no persistent writes or raw event copies."""
    def __init__(self):
        self.runs = {}
        self.results = {}
        self.version = 0

    def clear(self, key=None):
        if key is None:
            self.runs.clear()
            self.results.clear()
        else:
            self.runs.pop(key, None)
            self.results.pop(key, None)
        self.version += 1

    def expire(self, key=None):
        now = time.monotonic()
        for target in (tuple(self.runs) if key is None else (key,)):
            run = self.runs.get(target)
            if run and not 0 <= now-run.at < RUN_AGE:
                self.runs.pop(target, None)
        for target in (tuple(self.results) if key is None else (key,)):
            rows = self.results.get(target, {})
            for scope, (stamp, row) in tuple(rows.items()):
                if (not 0 <= now-stamp < MAX_AGE
                        or not 0 <= (today(row["offset"])-date.fromisoformat(row["day"])).days < DAYS):
                    rows.pop(scope)
                    self.version += 1
            if not rows:
                self.results.pop(target, None)

    def status(self, key):
        self.expire(key)
        return tuple({**row, "counts": dict(row["counts"]) if row["counts"] is not None else None}
                     for _,row in reversed(tuple(self.results.get(key, {}).values())))

    def _publish(self, key, day, source, offset, state, counts):
        rows = self.results.setdefault(key, {})
        rows.pop((day, source), None)
        # A new foreground consent is one source only. Do not retain the other
        # sources' old counts on this page, including unselected health.
        for scope in tuple(rows):
            if scope[1] != source:
                rows.pop(scope)
        row = dict(day=day, source=source, offset=offset, state=state, counts=counts,
                   at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        rows[(day, source)] = (time.monotonic(), row)
        while len(rows) > DAYS:
            rows.pop(next(iter(rows)))
        self.version += 1

    def check(self, db, device, data, cutoffs, host_today):
        day, items = _valid(data)
        key, owner = device["device"], device["owner"]
        now = time.monotonic()
        self.expire(key)
        source, offset, nonce, page, last = (data[k] for k in ("source", "offset", "run", "page", "last"))
        signature = (nonce, data["day"], source, offset)
        digest = hashlib.sha256(hub.dump(data).encode()).digest()
        run = self.runs.get(key)
        same_run = run is not None and run.key[0] == nonce
        if same_run and run.key != signature or not same_run and page:
            return 409, {"ok": False, "error": "day_check_changed"}
        cutoff = cutoffs["phone" if source == "usage" else "health"]
        context = ("unknown" if data["state"] == "unknown" or day > host_today else
                   "expired" if data["day"] < cutoff else
                   "proof" if _scope(db, owner, day, offset, source) else "unknown")
        policy = (cutoff, context)
        if same_run:
            if run.context != policy:
                self.runs.pop(key, None)
                self._publish(key, data["day"], source, offset, "unknown", None)
                return 409, {"ok": False, "error": "day_check_changed"}
            if run.index == page and hmac.compare_digest(run.digest, digest):
                return 200, dict(run.response, states=list(run.response["states"]))
            if page != run.index+1 or run.complete or not run.seen.isdisjoint(items):
                return 409, {"ok": False, "error": "day_check_changed"}
        else:
            self._publish(key, data["day"], source, offset, "unknown", None)
            run = self.runs[key] = Run(now, signature, policy)
        states = _states(db, owner, day, offset, source, items, cutoff, context)
        run.seen.update(items)
        run.counts.update(states)
        run.index, run.digest, run.complete = page, digest, last
        status = ("partial" if not last else "unknown" if context == "unknown" else "ready")
        run.response = dict(ok=True, state=status, states=states)
        if last:
            counts = None if context == "unknown" else {s: run.counts[s] for s in STATUSES}
            self._publish(key, data["day"], source, offset, status, counts)
            run.seen.clear()
            run.counts.clear()
        return 200, dict(run.response, states=list(states))
