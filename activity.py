"""Local storage and interval accounting. Times are Unix seconds."""
import json
import sqlite3
import uuid
import memory
import hub
from collection import ALL, EXCLUDE, SELECTED, retention_start
from datetime import datetime, timezone, timedelta


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def local(t, offset):
    return datetime.fromtimestamp(t, timezone(timedelta(minutes=offset)))


class Store:
    def flush(self):
        """Disk-backed stores commit on each transaction. Vault overrides this."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=2)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS activity_intervals(
                id TEXT PRIMARY KEY, day TEXT NOT NULL, app TEXT NOT NULL,
                start INTEGER NOT NULL, end INTEGER NOT NULL CHECK(end>start),
                offset INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS by_day ON activity_intervals(day,start);
        """)
        memory.initialize(self.db)
        hub.init(self.db)
        self.device = self.get("device", None)
        if not self.device:
            self.device = str(uuid.uuid4())
            self.set(device=self.device)

    def get(self, key, fallback):
        row = self.db.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else fallback

    def set(self, **values):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",
                                [(k, json.dumps(v)) for k, v in values.items()])

    def save(self, key, app, start, end, offset):
        if end <= start:
            return
        day = local(start, offset).date().isoformat()
        with self.db:
            self.db.execute("""INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET end=excluded.end""",
                (key, day, app, start, end, offset))

    def rows(self, day):
        return list(self.db.execute("SELECT a.*,category,project FROM activity_intervals a LEFT JOIN tags USING(id) WHERE day=? ORDER BY start", (day,)))

    def delete(self, day=None):
        with self.db:
            for table in ("archive","notes","hub_events"):
                if day:
                    self.db.execute(f"DELETE FROM {table} WHERE day=?", (day,))
                else:
                    self.db.execute(f"DELETE FROM {table}")
            if day:
                self.db.execute("DELETE FROM activity_intervals WHERE day=?", (day,))
            else:
                self.db.execute("DELETE FROM activity_intervals")

    def prune(self, today, days):
        if days == 0:
            return
        cutoff = retention_start(today, days)
        with self.db:
            self.db.execute("DELETE FROM activity_intervals WHERE day<?", (cutoff.isoformat(),))
            self.db.execute("DELETE FROM archive WHERE day<?", (cutoff.isoformat(),))
            self.db.execute("DELETE FROM notes WHERE day<?", (cutoff.isoformat(),))
            self.db.execute("DELETE FROM hub_events WHERE day<?", (cutoff.isoformat(),))

    def events(self, day):
        return [dict(schema_version=1, source="windows.foreground", device_id=self.device,
                     event_id=r["id"], start_utc=utc(r["start"]), end_utc=utc(r["end"]),
                     utc_offset_min=r["offset"], app_id=r["app"]) for r in self.rows(day)]


class Tracker:
    def __init__(self, store):
        self.store = store
        self.last = None
        self.app = None
        self.limit = 300
        self.allowed = set()
        self.excluded = set()
        self.mode = SELECTED
        self.floor = store.db.execute("SELECT COALESCE(MAX(end),0) FROM activity_intervals").fetchone()[0]

    def _open(self, app, t, off):
        self.key = str(uuid.uuid4())
        self.app, self.start, self.offset = app, t, off

    def _extend(self, end):
        # Midnight in the offset that applied to this interval.
        midnight = ((self.start + self.offset * 60) // 86400 + 1) * 86400 - self.offset * 60
        if midnight <= end:
            self.store.save(self.key, self.app, self.start, midnight, self.offset)
            self._open(self.app, midnight, self.offset)
        self.store.save(self.key, self.app, self.start, end, self.offset)
        self.floor = max(self.floor, end)

    def accepts(self, app):
        if not app:
            return False
        if self.mode == ALL:
            return True
        if self.mode == EXCLUDE:
            return app not in self.excluded
        return app in self.allowed

    def sample(self, now, tick, offset, app, idle=0):
        if now < self.floor:
            self.discard()
            raise ValueError("系统时间回退，请校准后再开始")
        if self.last is not None:
            gap = tick - self.tick
            if not 0 <= gap <= 10 or abs(now - self.last - gap) > 1.5 or now < self.last:
                self.discard()
        if not self.accepts(app):
            app = None
        end = now
        if idle >= self.limit:
            end = now - (idle - self.limit)
            app = None
        if self.app:
            self._extend(max(self.last, end))
        if app != self.app or (app and offset != self.offset):
            self._open(app, now, offset)
        self.last, self.tick = now, tick

    def discard(self):
        self.last = self.app = None
