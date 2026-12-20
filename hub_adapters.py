"""Local, read-only adapters for the v1 hub format."""
import csv
import hashlib
import io
import json
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

UNITS = dict(steps="count", heart_rate="bpm", sleep="min", exercise="min",
             calories="kcal", spo2="%")
APPLE = {
    "HKQuantityTypeIdentifierStepCount": ("steps", "count"),
    "HKQuantityTypeIdentifierHeartRate": ("heart_rate", "count/min"),
    "HKQuantityTypeIdentifierAppleExerciseTime": ("exercise", "min"),
    "HKQuantityTypeIdentifierActiveEnergyBurned": ("calories", "kcal"),
    "HKQuantityTypeIdentifierOxygenSaturation": ("spo2", "%"),
    "HKCategoryTypeIdentifierSleepAnalysis": ("sleep", None),
}


def _date(value):
    dt = datetime.fromisoformat(value.replace("/", "-"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt.replace(microsecond=0)


def _event(kind, source, device, start, end, data, key=None):
    if not device or end < start:
        raise ValueError("缺少设备或结束时间早于开始时间")
    row = dict(v=1, kind=kind, source=source, device=device,
               start=start.isoformat(), end=end.isoformat(), data=data)
    basis = [source, key] if key else row
    row["id"] = hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
    return row


def _health(source, device, start, end, metric, value, unit, origin):
    value = float(value)
    if (metric not in UNITS or unit != UNITS[metric] or not origin
            or not math.isfinite(value) or value < 0 or metric == "spo2" and value > 100):
        raise ValueError("健康指标、单位、来源或数值无效")
    return _event("health", source, device, start, end,
                  dict(metric=metric, value=value, unit=unit, origin=origin))


def _apple(path):
    from defusedxml.ElementTree import iterparse

    with path.open("rb") as stream:
        parser = iterparse(stream, events=("start", "end"))
        _, root = next(parser)
        if root.tag != "HealthData":
            raise ValueError("需要 Apple 健康 export.xml")
        for action, elem in parser:
            if action != "end":
                continue
            a = elem.attrib
            elem.clear()
            root.clear()
            if elem.tag == "Record" and a.get("type") in APPLE:
                metric, unit = APPLE[a["type"]]
                start, end = _date(a["startDate"]), _date(a["endDate"])
                value = a["value"]
                if metric == "sleep":
                    if not value.startswith("HKCategoryValueSleepAnalysisAsleep"):
                        continue
                    value = (end - start).total_seconds() / 60
                elif a.get("unit") != unit:
                    continue
                origin = a.get("sourceName") or "apple_health"
                yield _health("apple_health", "apple", start, end, metric,
                              value, UNITS[metric], origin)


def _bill(r, source):
    status = r.get("交易状态") or r.get("当前状态", "")
    if any(s in status for s in ("失败", "关闭", "取消", "撤销", "处理中", "待支付", "待付款")):
        return
    category = r.get("交易分类") or r.get("交易类型", "")
    flow = r["收/支"]
    direction = {"收入": "income", "支出": "expense"}.get(flow, "other")
    if flow != "支出" and ("退款" in category or "退款成功" in status or "退回" in status):
        direction = "refund"
    amount = r.get("金额(元)") or r.get("金额", "")
    fen = abs(Decimal(amount.replace(",", "").lstrip("¥￥ "))) * 100
    if not fen.is_finite() or fen != fen.to_integral_value():
        raise ValueError("金额无效")
    start = _date(r["交易时间"])
    number = r.get("交易单号") or r.get("交易订单号") or r.get("交易号")
    key = [number, direction] if number and number not in ("/", "-") else None
    return _event("bill", source, source, start, start,
                  dict(amount_fen=int(fen), direction=direction, merchant=r["交易对方"],
                       category=category, currency="CNY"), key)


def _table(rows):
    header = None
    for line, cells in enumerate(rows, 1):
        cells = [str(c).strip().lstrip("\ufeff") if c is not None else "" for c in cells]
        if not any(cells):
            continue
        if header is None:
            fields = {c.replace("（", "(").replace("）", ")") for c in cells}
            if {"交易时间", "交易对方", "收/支"} <= fields and fields & {"金额(元)", "金额"}:
                source = "wechat" if fields & {"当前状态", "交易单号"} else "alipay"
            elif {"start", "end", "device", "app"} <= fields:
                source = "phone_csv"
            elif {"start", "end", "device", "metric", "value", "unit", "origin"} <= fields:
                source = "health_csv"
            else:
                continue
            header = [c.replace("（", "(").replace("）", ")") for c in cells]
            continue
        r = dict(zip(header, cells))
        try:
            if source in ("wechat", "alipay"):
                event = _bill(r, source)
                if event:
                    yield event
            else:
                start = _date(r["start"])
                end = _date(r["end"]) if r["end"] else start
                if source == "phone_csv":
                    if not r["app"]:
                        raise ValueError
                    yield _event("phone", source, r["device"], start, end, {"app": r["app"]})
                else:
                    yield _health(source, r["device"], start, end, r["metric"],
                                  r["value"], r["unit"], r["origin"])
        except (ValueError, ArithmeticError, KeyError):
            raise ValueError(f"表格第 {line} 行格式错误") from None
    if header is None:
        raise ValueError("未找到支持的表头")


def _read(path):
    ext = path.suffix.lower()
    if ext == ".xml":
        yield from _apple(path)
    elif ext == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            yield from _table(book.worksheets[0].values)
        finally:
            book.close()
    elif ext == ".csv":
        raw = path.read_bytes()
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = raw.decode("gb18030")
        yield from _table(csv.reader(io.StringIO(content, newline="")))
    else:
        raise ValueError("仅支持 CSV、XLSX 和 Apple 健康 XML")


def convert(path: Path) -> list[dict]:
    items={}
    for row in _read(path):
        if row["id"] in items and items[row["id"]]!=row:
            raise ValueError("文件内交易编号相同而明细不同，请核对退款或重复行")
        items[row["id"]]=row
    return list(items.values())
