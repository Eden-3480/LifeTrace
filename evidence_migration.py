"""Portable event/review reference metadata, never a source-data restore path."""
from dataclasses import replace
import json

import cross_review
import event_memory
import event_sources
import hub
import review_sources

TABLES = {event_sources.TABLE: 1, review_sources.TABLE: 1}
MAX_PAYLOAD = 12_000_000


def _module(table):
    return {event_sources.TABLE: event_sources, review_sources.TABLE: review_sources}[table]


def decode(table, payload):
    if not isinstance(payload, str) or len(payload) > MAX_PAYLOAD:
        raise ValueError("证据引用索引超限")
    return (event_sources._unpack(payload) if table == event_sources.TABLE else review_sources._decode(payload))


def marked(table, payload, blocked):
    refs = decode(table, payload)
    data = json.loads(payload)
    field = "refs" if table == event_sources.TABLE else "items"
    out = hub.dump({"version": 2, field: data[field],
                    "blocked": sorted({i for i, r in enumerate(refs) if r.blocked} | set(blocked))})
    decode(table, out)
    return out


def source_key(ref):
    return {"local": "activity_intervals", "archive": "archive", "notes": "notes"}.get(
        ref.kind, "hub_events"), *ref.key


def _source(rows, ref):
    row = rows.get(source_key(ref))
    if not row:
        return None
    if ref.kind == "local":
        uid, _, app, start, end, offset = row
        tag = rows.get(("tags", uid))
        category, project = tag[1:] if tag else (None, None)
        return uid, "", app, start, end, offset, category, project
    if ref.kind == "archive":
        device, uid, _, app, start, end, offset = row
        return uid, device, app, start, end, offset, None, None
    if ref.kind == "notes":
        return row
    if row[2] != ref.kind:
        return None
    return row[0], row[-1]


def valid(table, rows, ref):
    """Validate using exact exported or projected rows, never title matching."""
    row = _source(rows, ref)
    if row is None:
        return False
    try:
        if table == event_sources.TABLE:
            if ref.kind == "notes" and row[3].startswith((event_memory.DAILY, event_memory.PERIOD)):
                return False
            current, _ = event_memory._convert(ref.kind, row, None)
            return current.revision == ref.revision and (
                ref.kind == "notes" or current.start == ref.start and
                (current.end >= ref.end if ref.kind == "local" else current.end == ref.end))
        current = (cross_review.from_pc(ref.kind, row) if ref.kind in cross_review.PC else
                   cross_review.from_note(row) if ref.kind == "notes" else cross_review.from_hub(row))
        return current.revision.hex() == ref.revision and (
            current.end >= ref.end if ref.kind == "local" else ref.kind == "notes" or current.end == ref.end)
    except (ValueError, TypeError, OverflowError, KeyError, OSError):
        return False


def parent_ok(table, row, ordinary):
    note = ordinary.get(("notes", row[0]))
    prefix = event_memory.SAVED if table == event_sources.TABLE else review_sources.PREFIX
    return bool(note and note[3].startswith(prefix) and event_memory._digest(tuple(note)) == row[1])


def export(db, ordinary, *, freeze):
    """Return only indexes attached to a valid exact saved note."""
    for table in TABLES:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        for row in db.execute(f"SELECT note_id,note_revision,payload FROM {table}"):
            row = tuple(row)
            if not parent_ok(table, row, ordinary):
                continue
            refs = decode(table, row[2])
            payload = marked(table, row[2], [i for i, r in enumerate(refs) if not valid(table, ordinary, r)]) if freeze else row[2]
            yield (table, row[0]), (row[0], row[1], payload)


def _projected(current, incoming):
    # Match archive_page.merge's existing keep-longer policy without database writes.
    final = dict(current)
    for key, row in incoming.items():
        old = current.get(key)
        if old and key[0] in ("activity_intervals", "archive") and old[-2] > row[-2]:
            continue
        final[key] = row
    return final


def stage(current, previous, retained):
    """Prepare portable indexes after retention, pinning any unverified reference."""
    final = _projected(current, retained)
    output = dict(retained)
    for key, row in previous.items():
        table = key[0]
        if table not in TABLES:
            continue
        if not parent_ok(table, row, previous):
            raise ValueError("引用索引的笔记版本不匹配")
        refs = decode(table, row[2])
        if ("notes", row[0]) not in retained:
            continue
        # A target same-ID different note is a conflict; leave it to preview
        # to block the restore rather than silently attach an archive index.
        blocked = {i for i, ref in enumerate(refs)
                   if (not valid(table, previous, ref) or not valid(table, retained, ref)
                       or not valid(table, final, ref)
                       or source_key(ref) in current and not valid(table, current, ref))}
        old = current.get(key)
        if old and compatible(table, old, row):
            blocked |= {i for i, ref in enumerate(decode(table, old[2])) if ref.blocked}
        output[key] = (row[0], row[1], marked(table, row[2], blocked))
    return output


def compatible(table, a, b):
    return (a[:2] == b[:2] and
            tuple(replace(r, blocked=False) for r in decode(table, a[2])) ==
            tuple(replace(r, blocked=False) for r in decode(table, b[2])))


def conflict(table, key, row, current, incoming):
    note_key = ("notes", row[0])
    old_note = current.get(note_key)
    return ((old_note is not None and old_note != incoming.get(note_key))
            or (key in current and not compatible(table, current[key], row)))


def install(db, table, row):
    """Install only after ordinary rows are merged; verify final on-disk identities."""
    module = _module(table)
    if table == event_sources.TABLE:
        module._ensure(db)
    else:
        module._ensure_index(db)
    note = db.execute("SELECT * FROM notes WHERE id=?", (row[0],)).fetchone()
    if not note or not parent_ok(table, row, {("notes", row[0]): tuple(note)}):
        raise ValueError("保存笔记在恢复期间发生变化")
    for ref in decode(table, row[2]):
        if ref.blocked:
            continue
        result = module.resolve(db, ref)
        if (not result.original if table == event_sources.TABLE else result.item is None):
            raise ValueError("来源在恢复期间发生变化")
    db.execute(f"INSERT OR REPLACE INTO {table}(note_id,note_revision,payload) VALUES(?,?,?)", row)


def summary(rows):
    indexes = total = blocked = 0
    for key, row in rows.items():
        if key[0] in TABLES:
            refs = decode(key[0], row[2])
            indexes += 1
            total += len(refs)
            blocked += sum(r.blocked for r in refs)
    return indexes, total, blocked
