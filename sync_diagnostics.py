"""Bounded, per-source device summaries; no raw payload is retained."""
from dataclasses import dataclass
import json

import hub

CHECK_AGE = 600
MAX_COUNT = 10000
RECEIPT_ROUTE = "/api/v1/media/receipt"
RECEIPT_LIMIT = 20
RECORDING_STATES = {
    "missing": ("缺少分片", "设备继续待传；请保留原件和开始时间"),
    "partial": ("已收到部分分片 / 待最终校验", "设备继续待传；按电脑确认偏移续传"),
    "received": ("已完整接收并校验", "设备继续待传以核对最终确认，不要另改时间"),
    "conflict": ("录音标识或元数据冲突", "保留本机原件；核对大小、开始时间及配对后处理，不强行覆盖"),
    "unknown": ("无法核验", "检查电脑接收、存储、保留期和版本后重新核对"),
}
CHECK_ROUTE = "/api/v1/sync/self-check"
SOURCES = {"usage": "应用使用", "steps": "步数", "calories": "活动热量", "sleep": "睡眠",
           "exercise": "运动", "heart_rate": "心率", "spo2": "血氧", "recording": "录音原件"}
RECEIPT_SOURCES = dict(SOURCES, audio_metadata="录音文字/元数据")
CHECK_STATES = {"unknown": "未知", "not_authorized": "未授权",
                "read_failed": "已授权但读取失败", "empty": "读到零条", "ready": "可读取"}
COUNTS = ("queued", "awaiting")


@dataclass(frozen=True, slots=True)
class Check:
    state: str
    queued: int | None = None
    awaiting: int | None = None


def validate(data, watch):
    """Strict wire validation. Missing counts are unknown, never zero."""
    if set(data) != {"v", "sources"} or type(data["v"]) is not int or data["v"] != 1:
        raise ValueError("invalid self-check version")
    sources = data["sources"]
    if not isinstance(sources, dict) or not sources or not sources.keys() <= SOURCES.keys():
        raise ValueError("invalid sources")
    if watch and sources.keys() != {"recording"}:
        raise PermissionError("recordings only")
    output = {}
    for source, check in sources.items():
        if not isinstance(check, dict) or not {"state"} <= check.keys() <= {"state", *COUNTS}:
            raise ValueError("invalid source summary")
        state = check["state"]
        if not isinstance(state, str) or state not in CHECK_STATES:
            raise ValueError("invalid source state")
        for count in COUNTS:
            if count in check and (type(check[count]) is not int or not 0 <= check[count] <= MAX_COUNT):
                raise ValueError("invalid count")
        if state in ("unknown", "not_authorized") and check.keys() != {"state"}:
            raise ValueError("unavailable source cannot report counts")
        queued, awaiting = check.get("queued"), check.get("awaiting")
        if awaiting is not None and (queued is None or awaiting > queued):
            raise ValueError("awaiting exceeds queue")
        output[source] = Check(state, queued, awaiting)
    return output


def source(event):
    if event["kind"] == "health":
        return event["data"]["metric"]
    return "usage" if event["kind"] == "phone" else "audio_metadata"


def received_batch(db, events, rows, cutoffs):
    """Classify a fully validated batch before commit. One bounded indexed read."""
    checked = {}
    for event in events:
        kind = event["kind"]
        src = source(event)
        stamp = event["end"] if src == "sleep" else event["start"]
        expired = hub.instant(stamp).date().isoformat() < cutoffs[kind]
        result = checked.setdefault(src, dict(inserted=0, duplicates=0, expired=0))
        result["expired" if expired else "duplicates"] += 1
    if rows:
        slots = ",".join("?" for _ in rows)
        known = {r[0] for r in db.execute("SELECT uid FROM hub_events WHERE uid IN ("+slots+")",
                                          tuple(r[0] for r in rows))}
        for row in rows:
            if row[0] not in known:
                result = checked[source(json.loads(row[-1]))]
                result["duplicates"] -= 1
                result["inserted"] += 1
    return checked
