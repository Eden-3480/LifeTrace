"""Local, extractive daily review. Excludes prior reviews and unsaved drafts."""
from collections import Counter
import re

import hub
import memory

DAILY = "每日记忆 · "
PERIOD = "阶段记忆 · "
ACTION = re.compile(r"待办|需要|记得|提醒|计划|跟进|安排|请|明[天早]|下周|前完成|\[\s*\]|\btodo\b", re.I)
SPLIT = re.compile(r"待办|需要|记得|提醒|计划|跟进|安排|完成|整理|今天|明天|下周|周[一二三四五六日]前|"
                   r"[的和与了在把将要请，。！？：、；\s]|[^\u4e00-\u9fffa-zA-Z0-9_]")
IGNORE = {"todo", "录音", "笔记", "wav", "m4a", "模拟逐字稿", "已经", "这个", "我们", "然后"}


def digest(db, day):
    rows = hub.timeline(db, day, day)
    notes = db.execute("""SELECT stamp,title,substr(body,1,4000) FROM notes
        WHERE day=? AND title NOT LIKE ? AND title NOT LIKE ? ORDER BY stamp DESC LIMIT 100""",
        (day, DAILY+"%", PERIOD+"%")).fetchall()
    if not rows and not notes:
        return ""
    counts = Counter(hub.NAMES[r["kind"]] for r in rows)
    if notes:
        counts["笔记"] = len(notes)
    lines = [day+"    "+"   ·   ".join(f"{name} {count}" for name,count in counts.items()), ""]
    terms = Counter()
    items, tasks = [], {}

    def extract(stamp, title, body):
        title = re.sub(r"^录音 [a-f0-9]{10} · ", "", title)
        for phrase in SPLIT.split((title+" "+body).casefold()):
            if 2 <= len(phrase) <= 18 and phrase not in IGNORE and not phrase.isnumeric():
                terms[phrase] += 1
        sentences = [s.strip() for s in re.split(r"[\n。！？；]+", body) if s.strip()]
        for sentence in [title, *sentences]:
            if ACTION.search(sentence) and len(tasks) < 12:
                tasks.setdefault(sentence[:160], stamp)
        if len(items) < 12:
            items.append(f'{stamp}   {title[:60]}   {sentences[0][:140] if sentences else ""}')

    for stamp, title, body in notes:
        extract("笔记 "+stamp[:5], title, body)
    clips = [r["event"] for r in rows if r["kind"] == "audio"]
    for clip in clips[:100]:
        extract("录音 "+clip["start"][11:16], clip["data"]["title"], clip["data"]["transcript"][:4000])

    for kind in ("windows", "phone"):
        group = [r for r in rows if r["kind"] == kind]
        if group:
            apps = Counter()
            for r in group:
                apps[r["event"]["data"]["app"]] += r["end"] - r["start"]
            top = [k for k,_ in apps.most_common(3)]
            terms.update(top)
            lines.append(f"{hub.NAMES[kind]}前台（去重）  {memory.fmt(memory.span(group))}    常用   "+"、".join(top))
    if clips:
        lines.append("录音合计   "+memory.fmt(sum(c["data"]["duration_ms"] for c in clips)//1000))
    if counts["账单"] or counts["健康"]:
        _, stats = hub.summary(rows)
        if counts["账单"]:
            lines.extend(stats[3:5])
        lines.extend(stats[5:15])
    if terms:
        lines.extend(["", "关键词    "+"   ·   ".join(word for word,_ in terms.most_common(8))])
    lines.extend(["", "待办候选  /  请核实"])
    lines.extend([f"□  {text}   （{stamp}）" for text,stamp in tasks.items()] or ["未发现明确的待办。"])
    if items:
        lines.extend(["", "笔记与录音摘录", *items])
    return "\n".join(lines)
