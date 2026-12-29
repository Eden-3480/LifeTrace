"""Portable confirmed links and read-only restore planning."""
from dataclasses import dataclass, field
from datetime import date
import shutil

import entities
import knowledge as kb
import evidence_migration as evidence

LINKS = "reviewed_links"


def confirmed_rows(db):
    if entities.exists(db):
        for source, device, uid, revision, kind, alias, name in db.execute("SELECT * FROM entity_links"):
            # Five fields form the natural key. No candidate text, question history or vectors.
            yield source, device, uid, kind, alias, name, revision.hex()


def parent(row):
    source, device, uid = row[:3]
    if source == "archive":
        return "archive", device, uid
    if device:
        raise ValueError("invalid device")
    return {"notes":"notes", "local":"activity_intervals"}.get(source,"hub_events"), uid


def install_link(db, row):
    source, device, uid, kind, alias, name, revision = row
    if source not in kb.SOURCES or kind not in entities.KINDS:
        raise ValueError("invalid relation type")
    ids = (device,uid) if source == "archive" else (uid,)
    item = next(kb.records(db,source,("0001-01-01","9999-12-31"),ids),None)
    if item is None or kb.revision(item).hex() != revision:
        # Longer local intervals or changed tags must not inherit an old confirmation.
        return False
    entities.save(db,item,kind,alias,name)
    return True


@dataclass(frozen=True)
class Preview:
    added: int
    identical: int
    kept: int
    overwrites: int
    conflicts: int
    expired: int
    links: int
    without_audio: int
    needed: int
    free: int | None = field(compare=False)
    stamp: tuple = field(repr=False)
    evidence_indexes: int = 0
    evidence_refs: int = 0
    evidence_unavailable: int = 0
    include_refs: bool = False
    memory_unavailable: int = 0
    memory_counts: tuple = ()
    protected_notes: int = 0

    @property
    def ready(self):
        return not self.conflicts and (self.free is None or self.free >= self.needed)

    def summary(self):
        space = "" if self.free is None else (
            f"\n预计至少预留 {self.needed/1048576:.1f} MiB，当前可用 {self.free/1048576:.1f} MiB。")
        references = (f"\n证据笔记索引 {self.evidence_indexes} 份，共 {self.evidence_refs} 条引用；其中 {self.evidence_unavailable} 条不可核验。"
                      if self.include_refs else "")
        memory = ("\n完整记忆分项："+"、".join(f"{title} {n} 项" for title,n in self.memory_counts)+
                  f"；不可核验的来源或缺件 {self.memory_unavailable} 项。") if self.memory_counts else ""
        protected = (f"\n本机任务、决定或报告已有索引，涉及 {self.protected_notes} 份不同版本的笔记；即使未勾选其历史/引用，也不允许覆盖。"
                     if self.protected_notes else "")
        return (f"新增 {self.added} 行，已有相同 {self.identical} 行，保留较长 {self.kept} 行，更新或覆盖 {self.overwrites} 行。"
                f"\n按本机期限跳过 {self.expired} 行，无法合并的冲突 {self.conflicts} 行。"
                f"\n有效期内含确认关联 {self.links} 条，未随包携带原件的录音记录 {self.without_audio} 条。"
                +references+memory+protected+space+
                "\n普通同编号笔记、标签及同原称的关联按归档更新，活动取较长时段。"
                "原文版本不符的关联跳过，替换原文会清除对应本机关联和向量。")


def retained(store, previous):
    import retention
    ordinary = {k:v for k,v in previous.items() if k[0]!=LINKS and k[0] not in evidence.TABLES}
    rows = retention.retained(store,ordinary)
    for key,row in previous.items():
        if key[0]==LINKS:
            pk=parent(row)
            if pk not in ordinary:
                raise ValueError("orphaned relationship")
            if pk in rows:
                rows[key]=row
    return rows


def plan(store, current, previous, rows, proof, disk, clips, *, include_refs=False,memory_detail=(0,0,0,())):
    import memory_migration
    protected=memory_migration.protected_notes(store.db,rows)
    added = identical = kept = overwrites = conflicts = links = without_audio = 0
    for key,row in rows.items():
        table=key[0]
        old=current.get(key)
        if table==LINKS:
            links+=1
        if table=="hub_events" and row[2]=="audio" and ("media_links",key[1]) not in rows:
            without_audio+=1
        if table in evidence.TABLES and evidence.conflict(table,key,row,current,rows):
            conflicts+=1
        elif key in protected:
            conflicts+=1
        elif old is None:
            added+=1
        elif old==row:
            identical+=1
        elif table in ("media_links","hub_events"):
            conflicts+=1
        elif table in ("activity_intervals","archive") and (old[:-2]!=row[:-2] or old[-1]!=row[-1]):
            conflicts+=1
        elif table in ("activity_intervals","archive") and old[-2]>row[-2]:
            kept+=1
        else:
            overwrites+=1
    # Reserve a full rewritten encrypted snapshot and staging space for all retained clips.
    free=None
    needed=0
    if hasattr(store,"path"):
        wanted={row[1] for k,row in rows.items() if k[0]=="media_links"}
        media=sum(disk.execute("SELECT length(data) FROM clips WHERE i=?", (clips[d],)).fetchone()[0]+65536
                  for d in wanted)
        pages=store.db.execute("PRAGMA page_count").fetchone()[0]
        size=store.db.execute("PRAGMA page_size").fetchone()[0]
        blocks=disk.execute("SELECT coalesce(sum(length(data)),0) FROM blocks").fetchone()[0]
        needed=pages*size+2*blocks+media+8*1048576
        free=shutil.disk_usage(store.path.parent).free
    memory_conflicts,memory_expired,memory_unavailable,memory_counts=memory_detail
    ordinary_days=sum(k[0] not in memory_migration.TABLES for k in rows)
    return Preview(added,identical,kept,overwrites,conflicts+memory_conflicts,
                   len(previous)-ordinary_days+memory_expired,links,without_audio,
                   needed,free,(proof,store.db.total_changes,date.today()),*evidence.summary(rows),
                   include_refs,memory_unavailable,memory_counts,len(protected))
