import unittest
from datetime import datetime, timezone,timedelta
from activity import Store
from mcp_memory import Session,Denied
import mcp_broker
import subprocess,os,sys,time,json
from pathlib import Path
ZONE=timezone(timedelta(hours=8))
FIRST="2026-12-31";LAST="2027-01-01"
def stamp(s):return int(datetime.fromisoformat(s).timestamp())
class McpTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        a=stamp("2026-12-31T23:50:00+08:00")
        self.store.save("c","meeting.exe",a,a+900,480)
        self.store.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",("note",LAST,"00:01","meeting","meeting excerpt"))
        self.store.db.commit()
        self.session=Session(self.store.db,FIRST,LAST,["local","notes"],zone=ZONE,unlocked=lambda:True)
        self.args=dict(first=FIRST,last=LAST,sources=["local","notes"])
    def tearDown(self):
        self.session.stop()
        self.store.db.close()
    def test_read_and_invalidate(self):
        before=self.store.db.serialize()
        res=self.session.run("get_timeline",self.args)
        self.assertEqual(res["totals"]["combined_seconds"],900)
        self.assertEqual(res["days"][FIRST]["combined_seconds"],600)
        self.assertEqual(res["days"][LAST]["combined_seconds"],300)
        ref=next(x["ref"] for x in res["records"] if x["source"]=="notes")
        self.assertIn("excerpt",self.session.run("get_source",{"ref":ref}))
        self.assertEqual(before,self.store.db.serialize())
        self.store.db.execute("UPDATE notes SET body='changed' WHERE id='note'")
        with self.assertRaisesRegex(Denied,"STALE_SOURCE"):self.session.run("get_source",{"ref":ref})
        with self.assertRaisesRegex(Denied,"OUT_OF_SCOPE"):self.session.run("get_timeline",dict(self.args,sources=["bill"]))
        self.session.stop()
        with self.assertRaisesRegex(Denied,"ACCESS_REVOKED"):self.session.run("get_source",{"ref":ref})
    def test_page(self):
        args=dict(self.args,limit=1)
        first=self.session.run("get_timeline",args)
        last=self.session.run("get_timeline",dict(args,cursor=first["next_cursor"]))
        self.assertNotEqual(first["records"][0]["source"],last["records"][0]["source"])
        self.assertIsNone(last["next_cursor"])
    @unittest.skipUnless(sys.platform=="win32","Windows pipe only")
    def test_real_client(self):
        broker=mcp_broker.Broker(self.session)
        try:
            env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token)
            proc=subprocess.Popen([sys.executable,"mcp_client_demo.py",broker.name,FIRST,LAST],env=env,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            start=time.monotonic()
            while proc.poll() is None and time.monotonic()-start<30:
                broker.pump();time.sleep(.005)
            if proc.poll() is None:proc.kill()
            out,err=proc.communicate()
            self.assertEqual(proc.returncode,0,err.decode(errors="replace"))
            self.assertEqual(json.loads(out)["count"],2)
        finally:broker.stop()

    def test_midnight_scope_and_revocation(self):
        import hub
        from datetime import date
        phone=next(e for e in hub.demo(date.fromisoformat(LAST)) if e["kind"]=="phone")
        phone.update(start="2027-01-01T00:00:00+08:00",end="2027-01-01T00:10:00+08:00")
        bill=next(e for e in hub.demo(date.fromisoformat(LAST)) if e["kind"]=="bill")
        bill["data"]["merchant"]="PRIVATE_BILL_SENTINEL"
        rows,_=hub.stage([phone,bill],FIRST,LAST)
        hub.commit(self.store.db,rows)
        self.assertEqual(hub.commit(self.store.db,rows),0)
        active=[True]
        session=Session(self.store.db,FIRST,LAST,["local","notes","phone"],zone=ZONE,unlocked=lambda:active[0])
        args=dict(self.args,sources=["local","notes","phone"])
        before=self.store.db.serialize()
        result=session.run("get_timeline",args)
        self.assertEqual(result["totals"]["combined_seconds"],1200)
        self.assertEqual(result["totals"]["computer_seconds"],900)
        self.assertEqual(result["totals"]["phone_seconds"],600)
        self.assertEqual(result["totals"]["overlap_seconds"],300)
        self.assertEqual([x["combined_seconds"] for x in result["days"].values()],[600,600])
        self.assertNotIn("PRIVATE_BILL_SENTINEL",json.dumps(result))
        self.assertEqual(session.run("search_memory",dict(args,query="PRIVATE_BILL_SENTINEL"))["count"],0)
        self.assertEqual(before,self.store.db.serialize())
        for kind in ["bill","health","audio"]:
            with self.assertRaisesRegex(Denied,"OUT_OF_SCOPE"):session.run("get_timeline",dict(args,sources=[kind]))
        first=session.run("get_timeline",dict(args,limit=1))
        active[0]=False
        with self.assertRaisesRegex(Denied,"ACCESS_REVOKED"):session.run("get_source",{"ref":result["records"][0]["ref"]})
        active[0]=True
        with self.assertRaisesRegex(Denied,"ACCESS_REVOKED"):session.run("get_timeline",dict(args,cursor=first["next_cursor"]))
    def test_other_session_cannot_resolve(self):
        ref=self.session.run("get_timeline",self.args)["records"][0]["ref"]
        other=Session(self.store.db,FIRST,LAST,["local","notes"],zone=ZONE,unlocked=lambda:True)
        with self.assertRaisesRegex(Denied,"REFERENCE_EXPIRED"):other.run("get_source",{"ref":ref})
        with self.assertRaisesRegex(Denied,"INVALID_ARGUMENTS"):other.run("get_timeline",dict(self.args,sql="SELECT *"))
        with self.assertRaisesRegex(Denied,"UNKNOWN_TOOL"):other.run("write",{})

    @unittest.skipUnless(sys.platform=="win32","Windows pipe only")
    def test_invalid_holder(self):
        broker=mcp_broker.Broker(self.session)
        try:
            env=dict(os.environ,LIFETRACE_MCP_TOKEN="not-the-token")
            proc=subprocess.Popen([sys.executable,"mcp_client_demo.py",broker.name,FIRST,LAST],env=env,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            start=time.monotonic()
            while proc.poll() is None and time.monotonic()-start<30:
                broker.pump();time.sleep(.005)
            if proc.poll() is None:proc.kill()
            out,err=proc.communicate()
            self.assertNotEqual(proc.returncode,0)
            self.assertEqual(out,b"")
            self.assertIsNone(broker.handle)
            self.assertFalse(self.session.enabled)
        finally:broker.stop()

    @unittest.skipUnless(sys.platform=="win32","DPAPI Windows only")
    def test_vault_bytes_unchanged(self):
        import tempfile,hashlib
        from vault import Vault
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=Vault(root)
            try:
                store.save("pc","synthetic.exe",stamp("2026-12-31T23:50:00+08:00"),stamp("2027-01-01T00:05:00+08:00"),480)
                store.flush()
                def snapshot():
                    return {x.name:hashlib.sha256(x.read_bytes()).digest() for x in root.iterdir() if x.is_file()}
                files=snapshot();db=store.db.serialize();changes=store.db.total_changes
                s=Session(store.db,FIRST,LAST,["local"],zone=ZONE,unlocked=lambda:True)
                result=s.run("get_timeline",dict(self.args,sources=["local"]))
                s.run("get_source",{"ref":result["records"][0]["ref"]})
                self.assertEqual((snapshot(),store.db.serialize(),store.db.total_changes),(files,db,changes))
                s.stop()
            finally:store.db.close()
    @unittest.skipUnless(sys.platform=="win32","Windows only")
    def test_disconnect_invalidates_token(self):
        broker=mcp_broker.Broker(self.session)
        try:
            client=mcp_broker.Client(broker.name,broker.token)
            broker.pump()
            self.assertTrue(broker.connected)
            self.assertTrue(self.session.enabled)
            client.close()
            for _ in range(20):
                broker.pump()
                if broker.handle is None:break
                time.sleep(.01)
            self.assertIsNone(broker.handle)
            self.assertFalse(self.session.enabled)
            self.assertFalse(broker.token)
        finally:broker.stop()

    @unittest.skipUnless(sys.platform=="win32","Windows only")
    def test_access_page_explicit_scope_and_lock(self):
        import tempfile
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication,QWidget
        from vault import Vault
        from mcp_access_page import AccessPage
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            store=Vault(Path(d));parent=QWidget()
            parent.store=store
            parent.ready=True
            parent.blocked=False
            page=AccessPage(parent)
            try:
                page.resize(900,640)
                self.assertLess(page.minimumSizeHint().height(),500)
                self.assertLess(page.minimumSizeHint().width(),850)
                self.assertIsNone(page.broker)
                with patch("windows.unlocked",return_value=True):
                    page.sources["notes"].setChecked(True)
                    page.start()
                    self.assertIsNone(page.broker)
                    page.consent.setChecked(True)
                    self.assertTrue(page.start_button.isEnabled())
                    page.start()
                    self.assertIsNotNone(page.broker)
                    token=page.broker.token
                    self.assertIn(token,page.output.toPlainText())
                    page.sources["phone"].setChecked(True)
                    self.assertIsNone(page.broker)
                    self.assertEqual(page.output.toPlainText(),"")
                    self.assertFalse(page.consent.isChecked())
                    page.output.undo()
                    self.assertEqual(page.output.toPlainText(),"")
                    page.consent.setChecked(True);page.start()
                    self.assertNotEqual(page.broker.token,token)
                    parent.blocked=True
                    page.pump()
                    self.assertIsNone(page.broker)
                    self.assertEqual(page.output.toPlainText(),"")
                    self.assertFalse(page.consent.isChecked())
            finally:
                page.stop()
                parent.deleteLater()
                store.db.close()
