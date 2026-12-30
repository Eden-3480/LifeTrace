"""Bounded local search of exact checked recording cues under a live grant.

All times are timezone-aware and half-open. Results carry in-process references,
not shareable tokens. No model, persistent index, or writes are involved.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import math

import audio_segments as segments
from audio_evidence import original_stamp, read_original
import project_relations as projects

MAX_DAYS = 1096
MAX_SOURCES = 4096
MAX_CUES = 50_000
MAX_HITS = 10_000
MAX_ORIGINAL_BYTES = 256 * 1024 * 1024
PAGE_SIZE = 40
_EXCERPT = 160


@dataclass(frozen=True)
class Scope:
    since: datetime
    until: datetime
    project: str | None = None
    text_allowed: bool = False

    def __post_init__(self):
        since, until = segments._utc(self.since), segments._utc(self.until)
        if not timedelta(0) < until - since <= timedelta(days=MAX_DAYS, hours=2):
            raise ValueError("请选择有效的搜索日期（最长 1096 天）。")
        if self.project is not None and (
                not isinstance(self.project, str) or not projects._ID.fullmatch(self.project)):
            raise ValueError("请选择已确认的项目身份。")
        if type(self.text_allowed) is not bool:
            raise ValueError("需要明确的文字授权。")
        object.__setattr__(self, "since", since)
        object.__setattr__(self, "until", until)


@dataclass(frozen=True)
class Hit:
    ref: segments.SegmentRef
    source: segments.Source
    start: datetime
    end: datetime
    text: str
    stamp: tuple
    relation: tuple | None
    # For an unfiltered hit, withdrawal of an association already present at
    # search time still invalidates its old result; adding one doesn't.
    links: tuple


@dataclass(frozen=True)
class Result:
    hits: tuple = ()
    truncated: bool = False
    cancelled: bool = False
    unavailable: bool = False

    def page(self, offset=0, limit=PAGE_SIZE):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("无效分页。")
        return self.hits[offset:offset + limit]


def _authorized(scope, active):
    return isinstance(scope, Scope) and scope.text_allowed is True and active() is True


def _range(src, start, end):
    return (src.start + timedelta(milliseconds=start), src.start + timedelta(milliseconds=end))


def _relations(db, src, version, names, project):
    if not names or not projects._exists(db):
        return {}
    sql = f"""SELECT * FROM {projects.TABLE}
              WHERE uid=? AND source_revision=? AND transcript_revision=?"""
    args = (*src.key, src.revision, version)
    if project is not None:
        sql += " AND project=?"
        args += (project,)
    if projects._retired_exists(db):
        sql += f" AND id NOT IN (SELECT id FROM {projects.RETIRED})"
    out = {}
    for i, row in enumerate(db.execute(sql + " ORDER BY id LIMIT ?", (*args, projects.LIMIT + 1))):
        if i == projects.LIMIT:
            raise ValueError("项目关联超过本次核对上限，请缩小范围。")
        if row[-1] in names:
            out.setdefault((row[4], row[5]), []).append(tuple(row))
    return {k: tuple(v) for k, v in out.items()}


def _excerpt(body, at=0, width=0):
    """Make a small, plain excerpt of the one checked sentence, not another cue."""
    body = " ".join(body.split())
    if len(body) <= _EXCERPT:
        return body
    if at:
        # Case folding can expand a code point. Retain original text offsets.
        original = folded = 0
        while original < len(body) and folded < at:
            folded += len(body[original].casefold())
            original += 1
        at = original
    left = max(0, at - (_EXCERPT - width) // 2)
    right = min(len(body), left + _EXCERPT)
    return ("…" if left else "") + body[left:right] + ("…" if right < len(body) else "")


def _hit(scope, src, doc, cue, stamp, links, at=0, width=0):
    a, b = _range(src, cue.start_ms, cue.end_ms)
    ref = segments.SegmentRef(src.key, src.revision, doc.revision, cue.start_ms, cue.end_ms)
    return Hit(ref, src, a, b, _excerpt(cue.text, at, width), stamp,
               links[0] if scope.project is not None else None, links)


def search_steps(db, media, scope, keyword, *, active=lambda: True):
    """Cooperative iterator; completion returns a Result, yields carry no text.

    Check before each source and every 32 examined cues. Do not return partial
    hits after cancellation/revocation. Qt advances this on its owning thread
    so the vault connection never leaves that thread.
    """
    if not _authorized(scope, active):
        return Result(cancelled=True)
    if not isinstance(keyword, str) or "\0" in keyword:
        raise ValueError("请输入搜索词。")
    term = " ".join(keyword.split()).casefold()
    if not 1 <= len(term) <= 128:
        raise ValueError("请输入 1 至 128 字搜索词。")
    if not segments._exists(db):
        return Result()
    names = dict(projects.choices(db))
    if scope.project is not None and (scope.project not in names or not projects._exists(db)):
        return Result()
    # Hub times are rounded to seconds. The final, exact test below uses the
    # original aware start plus the cue's milliseconds.
    sql = f"""SELECT e.uid FROM hub_events e JOIN {segments.TABLE} s USING(uid)
              JOIN media_links m USING(uid)
              WHERE e.kind='audio' AND e.start<? AND e.end>=?"""
    args = (math.ceil(scope.until.timestamp()), math.floor(scope.since.timestamp()))
    if scope.project is not None:
        sql += f""" AND EXISTS(SELECT 1 FROM {projects.TABLE} p
            WHERE p.uid=e.uid AND p.project=? AND p.source_revision=s.source_revision
            AND p.transcript_revision=s.revision)"""
        args += (scope.project,)
    # Freeze only IDs (no SQL cursor remains open across UI ticks). Every result
    # and action is independently version-checked. Do not restart on an unrelated write.
    ids = db.execute(sql + " ORDER BY e.start DESC,e.uid LIMIT ?", (*args, MAX_SOURCES + 1)).fetchall()
    hits, examined, unavailable, capped = [], 0, False, len(ids) > MAX_SOURCES
    verified, verified_bytes, revision = {}, 0, db.total_changes
    def finish(truncated=capped):
        # A revision/stamp might change between Qt's cooperative ticks. Never
        # publish a stale partial snapshot even on the truncation return path.
        if not _authorized(scope, active):
            return Result(cancelled=True)
        for i,(digest,stamp) in enumerate(verified.items()):
            if i%32==0:
                yield
                if not _authorized(scope, active):
                    return Result(cancelled=True)
            if original_stamp(media,digest)!=stamp:
                return Result(cancelled=True)
        if db.total_changes!=revision and not data_current(db,hits):
            return Result(cancelled=True)
        return Result(tuple(hits), truncated, unavailable=unavailable)
    for uid, in ids[:MAX_SOURCES]:
        yield
        if not _authorized(scope, active):
            return Result(cancelled=True)
        src = segments.source(db, (uid,))
        if src is None or src.end <= scope.since or src.start >= scope.until:
            continue
        try:
            doc = segments.get(db, src)
        except ValueError:
            unavailable = True
            continue
        if doc is None:
            continue
        links_by_range = _relations(db, src, doc.revision, names, scope.project)
        verified_stamp = None
        for cue in doc.segments:
            if examined % 32 == 0:
                yield
                if not _authorized(scope, active):
                    return Result(cancelled=True)
            if examined >= MAX_CUES:
                return (yield from finish(True))
            examined += 1
            if not cue.checked:
                continue
            a, b = _range(src, cue.start_ms, cue.end_ms)
            if not scope.since <= a < b <= scope.until:
                continue
            links = links_by_range.get((cue.start_ms, cue.end_ms), ())
            if scope.project is not None and not links:
                continue
            at = " ".join(cue.text.split()).casefold().find(term)
            if at < 0:
                continue
            if verified_stamp is None:
                stamp=original_stamp(media,src.digest)
                if stamp is None:
                    unavailable=True
                    break
                if src.digest in verified:
                    if stamp!=verified[src.digest]:
                        return Result(cancelled=True)
                else:
                    # The actual media is read once per digest, not once per
                    # cue or repeated device identity. Bound total decrypted I/O.
                    if verified_bytes+stamp[2]>MAX_ORIGINAL_BYTES:
                        return (yield from finish(True))
                    try:
                        _, stamp = read_original(media,src.digest,stamp)
                        del _
                    except (OSError,ValueError):
                        unavailable=True
                        break
                    verified[src.digest]=stamp
                    verified_bytes+=stamp[2]
                verified_stamp=stamp
                if not _authorized(scope,active):
                    return Result(cancelled=True)
            if len(hits) >= MAX_HITS:
                return (yield from finish(True))
            hits.append(_hit(scope, src, doc, cue, verified_stamp, links, at, len(term)))
    return (yield from finish())


def search(db, media, scope, keyword, *, active=lambda: True):
    runner = search_steps(db, media, scope, keyword, active=active)
    while True:
        try:
            next(runner)
        except StopIteration as end:
            return end.value


def _relation_is_current(db, relation, ref, names):
    if (not projects._exists(db) or relation[-1] not in names or
            relation[1:6] != (*ref.key, ref.source_revision, ref.transcript_revision,
                              ref.start_ms, ref.end_ms) or projects._stored(db, relation[0])):
        return False
    row = db.execute(f"SELECT * FROM {projects.TABLE} WHERE id=?", (relation[0],)).fetchone()
    return row is not None and tuple(row) == relation


def locate(db, media, scope, ref, *, relation=None, active=lambda: True):
    """Read exactly one currently checked cue with optional exact native relation.

    Selection and lookup never play audio. Unknown scopes, stale identifiers,
    missing originals, ordinary whole-record relations, and changed versions
    return no plausible fallback. No body is returned before all checks.
    """
    if not _authorized(scope, active) or not isinstance(ref, segments.SegmentRef):
        return None
    if not (type(ref.start_ms) is type(ref.end_ms) is int and 0 <= ref.start_ms < ref.end_ms <= segments.MAX_MS):
        return None
    if relation is not None:
        try:
            relation = projects.validate_row(relation)
        except ValueError:
            return None
        if scope.project is not None and relation[-1] != scope.project:
            return None
    elif scope.project is not None:
        return None
    src = segments.source(db, ref.key)
    if src is None or src.revision != ref.source_revision or ref.end_ms > src.duration_ms:
        return None
    a, b = _range(src, ref.start_ms, ref.end_ms)
    if not scope.since <= a < b <= scope.until:
        return None
    names = dict(projects.choices(db))
    if relation is not None and not _relation_is_current(db, relation, ref, names):
        return None
    try:
        doc = segments.get(db, src)
        if doc is None or doc.revision != ref.transcript_revision:
            return None
        cue = next((c for c in doc.segments if c.checked and
                    (c.start_ms, c.end_ms) == (ref.start_ms, ref.end_ms)), None)
        if cue is None:
            return None
        _, stamp = read_original(media, src.digest)
        del _
    except (ValueError, OSError):
        return None
    links = ((relation,) if relation is not None else
             _relations(db, src, doc.revision, names, None).get((ref.start_ms, ref.end_ms), ()))
    hit = _hit(scope, src, doc, cue, stamp, links)
    return hit if still_current(db, media, scope, hit, active=active) else None


def still_current(db, media, scope, hit, *, active=lambda: True, data=True,
                  versions=None, stamps=None, names=None):
    """Re-check live authority and metadata without decrypting again on poll."""
    if (not _authorized(scope, active) or not isinstance(hit, Hit) or
            not scope.since <= hit.start < hit.end <= scope.until or
            scope.project is not None and (hit.relation is None or hit.relation[-1] != scope.project)):
        return False
    src = hit.source
    if stamps is None:
        stamp = original_stamp(media, src.digest)
    else:
        if src.digest not in stamps:
            stamps[src.digest] = original_stamp(media, src.digest)
        stamp = stamps[src.digest]
    if stamp != hit.stamp:
        return False
    if data:
        if versions is None:
            version = segments.version(db, src)
        else:
            if src not in versions:
                versions[src] = segments.version(db, src)
            version = versions[src]
        if version != hit.ref.transcript_revision:
            return False
        if hit.links:
            names = dict(projects.choices(db)) if names is None else names
            if not all(_relation_is_current(db, row, hit.ref, names) for row in hit.links):
                return False
    return True



def data_current(db, hits):
    """Batch check cached results on writes; ignore unrelated database changes."""
    sources = {h.ref.key[0]: (h.ref.source_revision, h.ref.transcript_revision, h.source.digest)
               for h in hits}
    relations = {r[0]: r for h in hits for r in h.links}
    if not sources:
        return True
    if not segments._exists(db):
        return False
    for keys in _batches(sources):
        args = ",".join("?" for _ in keys)
        rows = db.execute(f"""SELECT s.uid,s.source_revision,s.revision,m.digest
            FROM {segments.TABLE} s JOIN media_links m USING(uid)
            JOIN hub_events e USING(uid) WHERE e.kind='audio' AND s.uid IN ({args})""", keys)
        if {uid:(sr,tr,digest) for uid,sr,tr,digest in rows} != {k:sources[k] for k in keys}:
            return False
    if relations:
        names = dict(projects.choices(db))
        if not projects._exists(db) or any(r[-1] not in names for r in relations.values()):
            return False
        for keys in _batches(relations):
            args = ",".join("?" for _ in keys)
            sql = f"SELECT * FROM {projects.TABLE} WHERE id IN ({args})"
            if projects._retired_exists(db):
                sql += f" AND id NOT IN (SELECT id FROM {projects.RETIRED})"
            if {r[0]:tuple(r) for r in db.execute(sql,keys)} != {k:relations[k] for k in keys}:
                return False
    return True


def _batches(items):
    keys = tuple(items)
    for i in range(0,len(keys),200):
        yield keys[i:i+200]
