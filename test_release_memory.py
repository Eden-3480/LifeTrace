"""Release acceptance against synthetic local evidence only."""
from datetime import date
import unittest

from activity import Store
import knowledge
from year_benchmark import exercise


class ReleaseMemory(unittest.TestCase):
    def test_calendar_year_and_portable_restore(self):
        # CI smoke corpus; year_benchmark.py uses the full 40,880-row workload.
        report = exercise(intervals=2, notes=1)
        self.assertEqual(report["records"], 365 * 7)
        self.assertEqual(report["duplicates"], 0)
        self.assertEqual(report["retained_30_days"], 210)

    def test_citations_across_years_and_invalidated_source(self):
        db = Store(":memory:").db
        self.addCleanup(db.close)
        with db:
            db.executemany("INSERT INTO notes VALUES(?,?,?,?,?)", [
                ("old", "2025-12-31", "09:00", "归档", "#冬青 项目尚未完成，样本数为31"),
                ("new", "2026-01-01", "09:00", "归档", "#冬青 项目完成验收，样本数为42"),
            ])
        hits = knowledge.search(db, "最近7天 #冬青 项目", ["notes"], date(2026, 1, 2)).hits
        by_id = {h.uid[0]: h for h in hits}
        old, new = by_id["old"], by_id["new"]
        refs = [old, new]
        self.assertEqual(len(knowledge.verify(
            "项目未完成 [1]「项目尚未完成」\n项目完成验收 [2]「项目完成验收」", refs)), 2)
        for answer in ("项目完成验收 [1]「项目完成验收」",
                       "样本数为31 [2]「样本数为42」",
                       "项目已完成 [1]「项目尚未完成」",
                       "项目未完成 [2]「项目完成验收」",
                       "已验收 [3]「项目完成验收」"):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                knowledge.verify(answer, refs)
        self.assertEqual(knowledge.verify("证据不足", []), {})
        with db:
            db.execute("UPDATE notes SET body='修订后记录' WHERE id='new'")
            db.execute("DELETE FROM notes WHERE id='old'")
        self.assertIsNone(old.read(db))
        self.assertIsNone(new.read(db))
