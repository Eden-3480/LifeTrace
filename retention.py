"""One calendar-day policy across local writes, import, sync, restore and cleanup."""
from datetime import date
from collection import retention_start
import json

LABELS = {"local":"电脑活动","archive":"导入活动","notes":"笔记与总结","phone":"手机",
          "health":"健康","bill":"账单","audio":"录音记录"}
TABLES = {"local":"activity_intervals", "archive":"archive", "notes":"notes"}


def limits(store, days=None, overrides=None):
    days = store.get("days",30) if days is None else days
    values = store.get("retention",{}) if overrides is None else overrides
    if not isinstance(values,dict) or type(days) is not int or not 0<=days<=3650:
        raise ValueError("保留期配置无效")
    result = {}
    for key in LABELS:
        n = values.get(key,0)
        if type(n) is not int or not 0<=n<=3650:
            raise ValueError("保留期配置无效")
        result[key] = min(days,n) if days and n else (n or days)
    return result


def describe(days):
    return f"{days} 天" if days else "永久"


def cutoffs(policy, today=None):
    today = today or date.today()
    return {key:retention_start(today,n).isoformat() for key,n in policy.items()}


def clauses(first):
    for kind,day in first.items():
        if kind in TABLES:
            yield kind,TABLES[kind],"day<?",(day,)
        else:
            yield kind,"hub_events","day<? AND kind=?",(day,kind)


def impact(store, policy, today):
    return {k:store.db.execute(f"SELECT count(*) FROM {table} WHERE {where}",args).fetchone()[0]
            for k,table,where,args in clauses(cutoffs(policy,today))}


def prune(db,policy,today):
    for _,table,where,args in clauses(cutoffs(policy,today)):
        db.execute(f"DELETE FROM {table} WHERE {where}",args)


def apply(store,overrides,today):
    """Persist the policy and delete expired data in the same SQLite transaction."""
    policy = limits(store,overrides=overrides)
    with store.db as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('retention',?)",(json.dumps(overrides),))
        prune(db,policy,today)
    store.flush()


def retained(store,rows):
    """Only restore child rows when their parent survives the target policy."""
    first = cutoffs(limits(store))
    tables = {table:key for key,table in TABLES.items()}
    allowed = {}
    for key,row in rows.items():
        table = key[0]
        if table in ("media_links","tags"):
            continue
        if table=="hub_events":
            if row[1]<first[row[2]]:
                continue
        elif table in tables and row[2 if table=="archive" else 1]<first[tables[table]]:
            continue
        allowed[key] = row
    for key,row in rows.items():
        parent = {"media_links":"hub_events","tags":"activity_intervals"}.get(key[0])
        if parent and (parent,key[1]) in allowed:
            allowed[key] = row
    return allowed
