"""Synthetic activity, simulated day and unclean shutdown. Never sample the desktop."""
from datetime import date,datetime,timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from activity import Store,Tracker
from collection import EXCLUDE
from capture_health import daily, Session
from vault import Vault


class Health(unittest.TestCase):
    def test_simulated_full_day_exclusion_idle_sleep(self):
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        tr=Tracker(s)
        tr.mode=EXCLUDE
        tr.excluded={"private.exe"}
        start=1767225600
        for t in range(0,86401,2):
            if 36000<=t<39600:
                continue
            idle=t-18000 if 18000<=t<21600 else 0
            app="private.exe" if 7200<=t<10800 else "synthetic.exe"
            tr.sample(start+t,t,0,app,idle)
        report=daily(s.db,date(2026,1,1),datetime(2026,1,2))
        self.assertEqual(report.recorded,86400-3600-3300-3602)
        self.assertEqual(report.gaps,((7200,10800),(18300,21600),(35998,39600)))
        self.assertEqual([n for n,_ in report.apps],["synthetic.exe"])

    def test_local_day_clipped_union_and_volatile_reasons(self):
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        now=datetime(2026,1,1,9)
        for i in range(2):
            s.save(str(i),"a.exe",1767225600,1767227400,480)
        r=daily(s.db,now.date(),now)
        self.assertEqual((r.recorded,r.last,r.gaps),(1800,30600,((0,28800),(30600,32400))))
        session=Session(s)
        session.changes.clear()
        for seconds in range(0,601,2):
            session.mark("空闲中",now-timedelta(minutes=10)+timedelta(seconds=seconds))
        self.assertIn("00:10:00",session.hint(now.date(),30600,32400,now))
        self.assertNotIn("空闲中",str(s.get("capture_open",None)))

    def test_seven_days_sleep_idle_restart_and_midnight(self):
        """302,401 two-second ticks, including seven restarts and midnight splits."""
        from collection import ALL
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        tr=Tracker(s)
        tr.mode=EXCLUDE
        tr.excluded={"private.exe"}
        start=1767225600
        for t in range(0,7*86400+1,2):
            within=t%86400
            if 7200<=within<7800:
                continue
            if within==43200:
                # Restart loads durable rows; no inferred interval until a new sample.
                tr=Tracker(s)
                tr.mode=EXCLUDE
                tr.excluded={"private.exe"}
            idle=within-18000 if 18000<=within<21600 else 0
            process="private.exe" if 36000<=within<39600 else "synthetic.exe"
            tr.sample(start+t,t,0,process,idle)
        for delta in range(7):
            day=date(2026,1,1)+timedelta(days=delta)
            rpt=daily(s.db,day,datetime(2026,1,8))
            self.assertEqual(rpt.recorded,86400-602-3300-3600-2)
            self.assertEqual(rpt.gaps,((7198,7800),(18300,21600),(36000,39600)))
            self.assertEqual(rpt.apps,(("synthetic.exe",rpt.recorded),))
            for row in s.rows(day.isoformat()):
                self.assertGreater(row["end"],row["start"])
                self.assertTrue(start+delta*86400<=row["start"]<row["end"]<=start+(delta+1)*86400)
        self.assertFalse(s.rows("2026-01-08"))

    def test_rankings_do_not_double_count_repeated_wall_time(self):
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        start=1767225600
        # The second interval is another UTC instant but maps to the same displayed time.
        s.save("a","demo.exe",start+3600,start+5400,0)
        s.save("b","demo.exe",start+7200,start+9000,-60)
        report=daily(s.db,date(2026,1,1),datetime(2026,1,2))
        self.assertEqual(report.recorded,1800)
        self.assertEqual(report.apps,(("demo.exe",1800),))

    def test_state_hints_do_not_explain_unobserved_sleep_or_clock_rollback(self):
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        session=Session(s)
        session.changes.clear()
        wall=datetime(2026,1,1,9)
        with patch("capture_health.monotonic",return_value=10):
            session.mark("空闲中",wall)
        with patch("capture_health.monotonic",return_value=12):
            session.mark("空闲中",wall+timedelta(seconds=2))
        with patch("capture_health.monotonic",return_value=612):
            session.mark("空闲中",wall+timedelta(seconds=602))
        self.assertEqual(session.hint(wall.date(),9*3600+2,9*3600+600,wall+timedelta(seconds=602)),"无状态记录")
        self.assertEqual(session.hint(wall.date(),9*3600+630,9*3600+730,wall+timedelta(seconds=730)),"无状态记录")
        with patch("capture_health.monotonic",return_value=613):
            session.mark("记录中",wall-timedelta(minutes=1))
        self.assertEqual(session.hint(wall.date(),9*3600,9*3600+600,wall+timedelta(seconds=602)),"无状态记录")

    def test_tracker_clock_forward_rollback_and_offset_change(self):
        from collection import ALL
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        tr=Tracker(s)
        tr.mode=ALL
        start=1767225600
        tr.sample(start,0,0,"demo.exe")
        tr.sample(start+2,2,0,"demo.exe")
        tr.sample(start+3602,4,0,"demo.exe")  # forward wall jump: discard interval
        tr.sample(start+3604,6,-60,"demo.exe")  # offset change opens new row
        tr.sample(start+3606,8,-60,"demo.exe")
        with self.assertRaises(ValueError):
            tr.sample(start+10,10,0,"demo.exe")
        self.assertIsNone(tr.app)
        rows=s.rows("2026-01-01")
        self.assertEqual(sum(r["end"]-r["start"] for r in rows),6)
        self.assertEqual([r["offset"] for r in rows],[0,0,-60])

    def test_encrypted_interrupted_and_clean_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=Path(folder)
            s=Vault(profile)
            session=Session(s)
            self.assertFalse(session.interrupted)
            session.start()
            s.db.close()  # no clean stop
            s=Vault(profile)
            session=Session(s)
            self.assertTrue(session.interrupted)
            self.assertFalse(session.active)
            self.assertEqual(s.rows(date.today().isoformat()),[])
            session.start()
            session.finish()
            s.db.close()
            s=Vault(profile)
            self.assertFalse(Session(s).interrupted)
            s.db.close()

    def test_dashboard_and_demo_isolation(self):
        import main
        app=main.QApplication.instance() or main.QApplication([])
        s=Store(":memory:")
        s.set(capture_open=True)
        w=main.Window(s)
        self.addCleanup(w.quit_app)
        w.timer.stop()
        w.show()
        app.processEvents()
        self.assertIn("上次中断",w.home.capture.text())
        w.home.inspect.click()
        self.assertTrue(w.health_details.isVisible())
        w.lock_tools()
        self.assertIsNone(w.health_details)
        w.home.mode.setChecked(True)
        self.assertTrue(w.home.capture.isHidden())
        w.home.mode.setChecked(False)
        with patch("windows.unlocked",return_value=True),patch("windows.current",return_value=(None,0)):
            w.start_recording()
            self.assertNotIn("上次中断",w.home.capture.text())
            w.stop()
        self.assertFalse(s.get("capture_open",False))
