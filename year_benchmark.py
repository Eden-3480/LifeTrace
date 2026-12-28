"""One year of synthetic activity, cross-device records and notes; no user profile."""
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from time import perf_counter

from archive_page import backup, preview, snapshot
from vault import Vault
import hub
import knowledge


def populate(store, today, intervals, notes):
    events = []
    with store.db as db:
        for n in range(365):
            day = today - timedelta(days=n)
            stamp = int(datetime.combine(day, time(8), tzinfo=timezone.utc).timestamp())
            db.executemany("INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)", (
                (f"win-{n}-{i}", day.isoformat(), f"sample-{i % 8}.exe",
                 stamp + 300*i, stamp + 300*i + 240, 0) for i in range(intervals)))
            db.executemany("INSERT INTO notes VALUES(?,?,?,?,?)", (
                (f"note-{n}-{i}", day.isoformat(), f"{9+i:02}:30", "合成计划",
                 f"#样本库 核验单{10000+n*20+i}已归档 " + "计划评估与存储演练。" * 12)
                for i in range(notes)))
            demo = hub.demo(day)
            events.extend(hub.validate(demo[i]) for i in (1, 6, 7, 9))
    hub.commit(store.db, events)
    store.flush()


def exercise(intervals=96, notes=12):
    today = date.today()
    started = perf_counter()
    count = 365 * (intervals + notes + 4)
    with TemporaryDirectory() as first, TemporaryDirectory() as portable, TemporaryDirectory() as second:
        store = Vault(Path(first))
        with closing(store.db):
            store.set(days=0)
            populate(store, today, intervals, notes)
        store = Vault(Path(first))
        with closing(store.db):
            original = snapshot(store.db)
            if len(original) != count:
                raise ValueError("Unexpected source size")
            for n in (0, 182, 364):
                day = today - timedelta(days=n)
                quote = f"核验单{10000+n*20}已归档"
                result = knowledge.search(store.db, f"{day.isoformat()} “{quote}”", ["notes"], today)
                if [hit.uid for hit in result.hits] != [(f"note-{n}-0",)]:
                    raise ValueError("Historical citation mismatch")
                knowledge.verify(f"{quote} [1]「{quote}」", result.hits)
            saved = perf_counter()
            password = token_urlsafe()
            archive = Path(portable)
            backup(store, archive, password)
        target = Vault(Path(second))
        with closing(target.db):
            target.set(days=0)
            plan = preview(target, archive, password)
            if not plan.ready or snapshot(target.db):
                raise ValueError("Preview modified data or failed")
            added, _ = backup(target, archive, password, restore=True, confirmed=plan)
            duplicate, _ = backup(target, archive, password, restore=True)
            if added != count or duplicate != 0:
                raise ValueError("Unexpected restore count")
        opened = Vault(Path(second))
        with closing(opened.db):
            if snapshot(opened.db) != original:
                raise ValueError("Archive round trip lost data")
            opened.prune(today, 30)
            opened.flush()
        reopened = Vault(Path(second))
        with closing(reopened.db):
            retained = len(snapshot(reopened.db))
            if retained != 30 * (intervals + notes + 4):
                raise ValueError("Retention boundary mismatch")
        return dict(days=365, records=count, restored=added, duplicates=duplicate,
                    retained_30_days=retained, verified_citations=3,
                    populate_and_query_s=round(saved-started, 2),
                    total_s=round(perf_counter()-started, 2))


if __name__ == "__main__":
    print(json.dumps(exercise(), sort_keys=True))
