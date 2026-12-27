from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest

from review_stats import summary


BASE = datetime.fromisoformat("2026-12-18T23:59:55+08:00")


def event(kind, start, end=None, app=""):
    def instant(value):
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return BASE + timedelta(seconds=value)

    return SimpleNamespace(
        kind=kind,
        start=instant(start),
        end=instant(start if end is None else end),
        app=app,
        title="内部标题",
        key=("设备标识",),
        excerpt="内部正文",
    )


def match(item, relation="重叠", seconds=0):
    return SimpleNamespace(item=item, relation=relation, seconds=seconds)


class ReviewStatsTests(unittest.TestCase):
    def test_recording_clips_and_unions_devices_and_each_app(self):
        anchor = event("audio", 0, 20)
        items = [
            match(event("local", -10, 4, "编辑 · 工具")),
            match(event("archive", 2, 10, "编辑 · 工具")),
            match(event("archive", 3, 6, "编辑 · 工具")),
            match(event("local", 5, 14, "浏览器")),
            match(event("phone", 8, 12, "聊天")),
            match(event("phone", 10, 30, "聊天")),
            match(event("phone", 11, 18, "日历")),
            match(event("phone", 4, app="瞬时应用"), "同时"),
            match(event("health", 0, 20, app="健康应用")),
            match(event("archive", -5, 0, "录音前应用"), "之前"),
            match(event("phone", 20, 30, "录音后应用"), "之后"),
        ]
        result = summary(anchor, items)
        self.assertEqual(
            result,
            "\n".join(
                [
                    "已选依据 11 条（参照前 1 条 · 参照内 9 条 · 参照后 1 条）",
                    "录音内前台（去重）  电脑 00:00:14 · 手机 00:00:12",
                    "同时前台 00:00:06 · 任一前台 00:00:20",
                    "主要应用（电脑）  编辑 · 工具 00:00:10、浏览器 00:00:09",
                    "主要应用（手机）  聊天 00:00:12、日历 00:00:07",
                ]
            ),
        )
        self.assertEqual(summary(anchor, reversed(items)), result)

    def test_cross_midnight_and_offsets_with_fractional_overlap(self):
        anchor = event("audio", 0, 10)
        items = [
            match(event("local", "2026-12-18T15:59:54Z", "2026-12-18T16:00:00.250000Z", "浏览器")),
            match(
                event("phone", "2026-12-18T10:59:59.750000-05:00", "2026-12-18T11:00:10-05:00", "通话")
            ),
        ]
        result = summary(anchor, items)
        self.assertIn("电脑 00:00:05.25 · 手机 00:00:05.25", result)
        self.assertIn("同时前台 00:00:00.5 · 任一前台 00:00:10", result)

    def test_gaps_and_touching_are_not_double_counted(self):
        result = summary(
            event("audio", 0, 12),
            [
                match(event("local", 0, 3, "浏览器")),
                match(event("archive", 3, 5, "浏览器")),
                match(event("phone", 5, 8)),
                match(event("archive", 10, 11, "浏览器")),
            ],
        )
        self.assertIn("电脑 00:00:06 · 手机 00:00:03", result)
        self.assertIn("同时前台 00:00:00 · 任一前台 00:00:09", result)
        self.assertIn("主要应用（电脑）  浏览器 00:00:06", result)
        self.assertNotIn("主要应用（手机）", result)

    def test_app_ranking_and_display_limits(self):
        result = summary(
            event("audio", 0, 15),
            [
                match(event("local", 0, 5, "编辑\n工具")),
                match(event("archive", 0, 4, "文档" * 30)),
                match(event("local", 0, 3, "日历")),
                match(event("local", 0, 2, "播放")),
            ],
        )
        self.assertIn(f"编辑 工具 00:00:05、{('文档' * 18)[:35]}… 00:00:04、日历 00:00:03", result)
        self.assertNotIn("播放", result)

    def test_note_counts_current_evidence_and_nearest_clues(self):
        result = summary(
            event("notes", 5),
            [
                match(event("local", 4, 5, "编辑器"), "之前"),
                match(event("health", 4, 4), "之前", 1),
                match(event("phone", 3, 6, "地图"), "同时"),
                match(event("local", 5, 8, "浏览器"), "同时"),
                match(event("archive", 4, 8, "浏览器"), "同时"),
                match(event("audio", 5, 5), "同时"),
                match(event("bill", 5.25, 5.25), "之后", 0.25),
                match(event("phone", 6, 9, "通话"), "之后", 1),
            ],
        )
        self.assertEqual(
            result,
            "\n".join(
                [
                    "已选依据 8 条",
                    "当刻记录 4 条 · 电脑（浏览器）、手机（地图）、录音",
                    "之前线索 2 条 · 紧邻 · 电脑（编辑器）",
                    "之后线索 2 条 · 最近相隔 00:00:00.25 · 账单",
                ]
            ),
        )
        for private in ("内部标题", "设备标识", "内部正文", "通话"):
            self.assertNotIn(private, result)

    def test_zero_length_recording_shows_instant_evidence(self):
        result = summary(event("audio", 5), [match(event("phone", 5, app="地图"), "同时")])
        self.assertIn("当刻记录 1 条 · 手机（地图）", result)
        self.assertNotIn("前台（去重）", result)

    def test_empty_evidence(self):
        result = summary(event("notes", 0), [])
        self.assertEqual(result, "已选依据 0 条\n当刻记录 0 条\n之前线索 0 条\n之后线索 0 条")
        result = summary(event("audio", 0, 6), [])
        self.assertIn("已选依据 0 条", result)
        self.assertIn("同时前台 00:00:00 · 任一前台 00:00:00", result)
        self.assertNotIn("主要应用", result)


if __name__ == "__main__":
    unittest.main()
