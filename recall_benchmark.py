"""Reproducible local lexical retrieval evaluation, entirely synthetic.

Run this same file with each release's Python modules. No model request or profile.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
import gc
import json
import math
from time import perf_counter
import tracemalloc

import entities
import hub
import knowledge as kb
from activity import Store


TODAY=date(2026,1,15)


@dataclass(frozen=True)
class Case:
    group: str
    question: str
    source: str
    expected: str = ""
    quote: str = ""
    context: tuple = ()


def corpus(db):
    """The answer key is the stored source identifier plus a required literal span."""
    cases=[]

    def note(uid,day,body):
        db.execute("INSERT INTO notes VALUES (?,?,?,?,?)",
                   (uid,day.isoformat(),"09:30","工作手记",body))

    # Same text pattern across days. Include a year boundary and an explicit control.
    for i in range(24):
        day=TODAY-timedelta(days=i)
        quote=f"排期编号{i+101}完成归档"
        uid=f"d{i}"
        note(uid,day,quote)
        when=(f"{day.month}月{day.day}日",f"{day.year}年{day.month}月{day.day}号",
              day.isoformat())[i%3]
        cases.append(Case("calendar",when+" 排期编号","notes",uid,quote))

    # Aliases refer to different confirmed names, with overlapping surnames.
    for i in range(24):
        person="小"+"陈王李唐周吴"[i%6]
        full=person+"·"+("会务","研发","宣传","法务")[i//6]
        uid=f"p{i}"
        quote=f"已分配工位{i+301}"
        note(uid,TODAY,person+" "+quote)
        item=next(kb.records(db,"notes",(TODAY.isoformat(),)*2,(uid,)))
        entities.save(db,item,"人物",person,full)
        cases.append(Case("names","今天 @"+full+" 工位","notes",uid,quote))

    # Opposite status shares the same lexical substring, often in a newer note.
    for i in range(24):
        tag=f"#批次{i+1}"
        state=("通过","完成","未通过","未完成")[i%4]
        opposite=("未通过","未完成","通过","完成")[i%4]
        for j in range(7):
            quote=f"检查结果{state if j==6 else opposite}"
            uid=f"s{i}-{j}"
            note(uid,TODAY-timedelta(days=j),tag+" "+quote)
        cases.append(Case("states",tag+" "+state,"notes",uid,quote))

    for i in range(24):
        term=("海盐","绿洲","赤道","飞羽")[i%4]+("测绘","制图","气象","雷达","勘察","培训")[i//4]
        quote=term+"采用独立存储"
        record=dict(hub.demo(TODAY)[6],id=f"clip-{i}")
        record["data"]["transcript"]="请核对议程。"*400+"\n[00:01:05] "+quote
        row=hub.validate(record)
        hub.commit(db,[row])
        cases.append(Case("audio",term,"audio",row[0],quote))
        missing=(f"“{term}延期”" if i%2 else f"#未建立{i} 计划")
        cases.append(Case("absent",missing,"audio" if i%2 else "notes"))
    # 38 independent historical records over two years. Two cohorts of dates
    # intentionally share months and source type so the key/phrase is necessary.
    for i in range(38):
        day=date(2024,2,29)+timedelta(days=i*17)
        uid=f"history-{i}"
        tag=f"#远期档案{i+1}"
        quote=f"远期核验单{i+700}已签收"
        note(uid,day,tag+" "+quote)
        year=f"{day.year}年"
        month=f"{day.year}年{day.month}月"
        month_iso=day.strftime("%Y-%m")
        region_a=(day-timedelta(days=65)).isoformat()
        region_b=(day+timedelta(days=65)).isoformat()
        previous=(day.replace(day=1)-timedelta(days=1)).strftime("%Y-%m")
        tests=[
            ("year",year+" "+tag+" 核验",()),
            ("month",month+" "+tag+" 核验",()),
            ("month_iso",month_iso+" "+tag+" 核验",()),
            ("full_day",day.isoformat()+" "+tag+" 核验",()),
            ("cross_month",region_a+" 至 "+region_b+" "+tag+" 核验",()),
            ("cross_year","2024年 至 2026年 "+tag+" 核验",()),
            ("context","核验",(month+" "+tag+" 的记录",)),
            ("literal",year+" “"+quote+"”",()),
        ]
        for group,question,context in tests:
            cases.append(Case(group,question,"notes",uid,quote,context))
        cases.append(Case("absent",previous+" "+tag+" 核验","notes"))
        cases.append(Case("absent",year+" "+tag+" 核验","audio"))
    db.commit()
    return cases


def run(db,cases):
    times=[]
    counts=Counter()
    groups=Counter()
    for case in cases:
        start=perf_counter()
        result=kb.search(db,case.question,[case.source],TODAY,context=case.context)
        times.append(1000*(perf_counter()-start))
        groups[case.group]+=1
        hits=result.hits[:5]
        if not case.expected:
            counts["unsupported"]+=bool(hits)
            continue
        for i,h in enumerate(hits,1):
            if h.uid!=(case.expected,):
                continue
            counts[case.group]+=1
            counts["top5"]+=1
            try:
                # Validate the gold citation against the returned excerpt, not a
                # generated response. Also reject an unrelated invented quotation.
                kb.verify(f"{case.quote} [{i}]「{case.quote}」",hits)
                counts["accepted"]+=1
            except ValueError:
                pass
            try:
                kb.verify(f"未提及的说法 [{i}]「不在记录里的数字99999」",hits)
                counts["forged"]+=1
            except ValueError:
                pass
            break
    return {
        "questions":len(cases),"positive":len(cases)-groups["absent"],
        "top5":counts["top5"],"verified_gold":counts["accepted"],
        "accepted_fabrication":counts["forged"],"no_evidence":groups["absent"],
        "unsupported_hits":counts["unsupported"],
        "group_top5":{k:counts[k] for k in groups if k!="absent"},
        "p95_ms":round(sorted(times)[math.ceil(len(times)*.95)-1],3)
    }


def benchmark():
    store=Store(":memory:")
    try:
        cases=corpus(store.db)
        kb.search(store.db,"今天",["notes"],TODAY)
        stats=run(store.db,cases)
        gc.collect()
        tracemalloc.start()
        try:
            run(store.db,cases)
            stats["python_peak_kib"]=round(tracemalloc.get_traced_memory()[1]/1024)
        finally:
            tracemalloc.stop()
        return stats
    finally:
        store.db.close()


if __name__=="__main__":
    print(json.dumps(benchmark(),ensure_ascii=False,sort_keys=True))
