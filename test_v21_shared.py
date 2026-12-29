"""One synthetic cross-year meeting shared by all four 2.1 entry points."""
from datetime import date, datetime, timedelta, timezone
import json
import unittest

from activity import Store
import hub
import event_memory as event
import evidence_report as reports
import entity_trends as entities
import mcp_memory as mcp

ZONE = timezone(timedelta(hours=8))
FIRST, LAST = date(2025, 12, 31), date(2026, 1, 1)
START = datetime(2025, 12, 31, 23, 50, tzinfo=ZONE)
ALLOWED = frozenset(('local','phone','audio','notes'))
SENTINELS = ('PRIVATE_V21_BILL_MERCHANT','PRIVATE_V21_TAG','837291')
NOTE = 'shared-v21-note'


def fixture(store):
    db=store.db
    store.set(days=0)
    for key,a,b in (('v21-pc1',0,7),('v21-pc2',7,15)):
        store.save(key,'meeting.exe',int((START+timedelta(minutes=a)).timestamp()),
                   int((START+timedelta(minutes=b)).timestamp()),480)
        with db: db.execute('INSERT INTO tags VALUES (?,?,?)',(key,'开发','星桥'))
    other=timezone(timedelta(hours=-5))
    rows=[]
    for kind,key,a,b,data,zone in (
        ('phone','v21-phone',10,20,{'app':'移动协作'},other),
        ('audio','v21-audio',0,20,{'title':'#星桥 会议','transcript':'待办：核对联调记录。','duration_ms':1200000,'path':''},ZONE),
        ('bill','v21-bill',12,12,{'direction':'expense','amount_fen':837291,'merchant':SENTINELS[0],'currency':'CNY','category':SENTINELS[1]},ZONE)):
        rows.append(hub.validate(dict(v=1,kind=kind,source='synthetic',device='v21-sample',id=key,
                    start=(START+timedelta(minutes=a)).astimezone(zone).isoformat(),
                    end=(START+timedelta(minutes=b)).astimezone(zone).isoformat(),data=data),local_audio=True))
    hub.commit(db,rows)
    if hub.commit(db,rows)!=0: raise AssertionError('duplicate source imported')
    with db: db.execute('INSERT INTO notes VALUES (?,?,?,?,?)',(NOTE,LAST.isoformat(),'00:02','星桥会议','@小林 #星桥 地点：青室。待办：核对联调记录。'))

class SharedMeeting(unittest.TestCase):
    def test_four_lines_same_range_and_source_lifecycle(self):
        store=Store(':memory:'); self.addCleanup(store.db.close); db=store.db; fixture(store)
        original=db.serialize()
        draft=event.generate(db,FIRST,LAST,ALLOWED,zone=ZONE)
        self.assertEqual(tuple(n//1_000_000 for n in event.foreground_totals(draft.events)),(900,600,300,1200))
        self.assertEqual([event.foreground_totals([g])[3]//1_000_000 for g in draft.events],[600,600])
        self.assertEqual(draft.source_count,5)
        eref=next(p.ref for g in draft.events for p in g.pieces if p.ref.kind=='notes')
        self.assertEqual(eref.key,(NOTE,))
        rep_scope=reports.Scope(FIRST,LAST,ALLOWED,frozenset({'audio'}),ZONE)
        rep=reports.build(db,rep_scope)
        self.assertEqual([x[1:] for x in rep.totals],[(600,0,0,600),(300,600,300,600)])
        number=next(i for i,x in enumerate(rep.records,1) if x.ref.kind=='notes')
        self.assertEqual(rep.records[number-1].ref.key,(NOTE,))
        self.assertIn('核对联调记录',rep.read(db,number,rep_scope))
        active=[True]
        session=mcp.Session(db,FIRST.isoformat(),LAST.isoformat(),sorted(ALLOWED),zone=ZONE,unlocked=lambda:active[0]); self.addCleanup(session.stop)
        args=dict(first=FIRST.isoformat(),last=LAST.isoformat(),sources=sorted(ALLOWED))
        timeline=session.run('get_timeline',args)
        self.assertEqual([timeline['totals'][k] for k in ('computer_seconds','phone_seconds','overlap_seconds','combined_seconds')],[900,600,300,1200])
        self.assertEqual([v['combined_seconds'] for v in timeline['days'].values()],[600,600])
        mref=next(x['ref'] for x in timeline['records'] if x['source']=='notes')
        self.assertIn('核对联调记录',json.dumps(session.run('get_source',{'ref':mref}),ensure_ascii=False))
        ent_scope=entities.Scope(FIRST,LAST,ALLOWED,ZONE)
        links=entities.refs(db,ent_scope)
        dref=next(x for x in links if x.kind=='notes')
        self.assertEqual(dref.key,(NOTE,)); self.assertEqual(original,db.serialize())
        for material in (event.render_period(draft.events,FIRST,LAST,zone=ZONE),rep.text(),json.dumps(timeline,ensure_ascii=False),repr(links)):
            for marker in SENTINELS:self.assertNotIn(marker,material)
        node=None
        for ref in links:
            if ref.kind in ('local','phone','notes','audio'):
                node=entities.decide(store,ent_scope,entities.manual(db,ent_scope,ref,'项目','星桥'),'星桥',node)
        self.assertEqual([row[2:] for row in entities.trends(db,ent_scope,node)],[(600,0,0,600),(300,600,300,600)])
        with db:db.execute('UPDATE notes SET body=? WHERE id=?',('已修改',NOTE))
        with self.assertRaises(ValueError):event.revalidate(db,[eref],ZONE)
        self.assertIsNone(rep.read(db,number,rep_scope))
        with self.assertRaisesRegex(mcp.Denied,'STALE_SOURCE'):session.run('get_source',{'ref':mref})
        with self.assertRaises(ValueError):entities.read(db,ent_scope,dref)
        active[0]=False
        with self.assertRaisesRegex(mcp.Denied,'ACCESS_REVOKED'):session.run('get_timeline',args)
        active[0]=True
        with self.assertRaisesRegex(mcp.Denied,'ACCESS_REVOKED'):session.run('get_source',{'ref':mref})
        restricted=entities.Scope(FIRST,LAST,frozenset({'local'}),ZONE)
        with self.assertRaises(ValueError):entities.read(db,restricted,dref)
