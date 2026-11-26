"""Multi-company isolation and administrator access management over real HTTP."""
import base64
from contextlib import closing
import io
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest

import test_http as contracts
import app


class CompanyContracts(unittest.TestCase):
    setUp = contracts.HTTPContracts.setUp
    tearDown = contracts.HTTPContracts.tearDown
    opening = contracts.HTTPContracts.opening
    movement = contracts.HTTPContracts.movement
    post = contracts.HTTPContracts.post
    balance = contracts.HTTPContracts.balance

    def assign(self, user_id, companies):
        status,result,_=self.admin.request(f'/api/admin/users/{user_id}/companies',{'company_ids':companies})
        self.assertEqual(status,200,result)

    def test_company_access_cannot_be_bypassed_by_header_query_or_body(self):
        self.opening(10000)
        self.assertEqual(len(self.admin.request('/api/access')[1]['companies']),2)
        self.assertEqual([c['id'] for c in self.writer.request('/api/access')[1]['companies']],[1])
        self.writer.cashbook_id=2
        for path in ['/api/summary','/api/movements','/api/counts','/api/export?month=2026-11','/api/attachments/1']:
            self.assertEqual(self.writer.request(path)[0],403,path)
        self.assertEqual(self.post(self.movement(),client=self.writer)[0],403)
        self.writer.cashbook_id=1
        self.assertEqual(self.writer.request('/api/summary?cashbook_id=2')[0],400)
        self.assertEqual(self.writer.request('/api/summary',extra={'X-Cashbook-ID':'bad'})[0],400)
        self.assertEqual(self.writer.request('/api/summary',extra={'X-Cashbook-ID':'0'})[0],400)
        self.assertEqual(self.post(dict(self.movement(100),cashbook_id=2))[0],200)
        self.admin.cashbook_id=2
        self.assertEqual(self.balance(),0)

    def test_balances_openings_counts_and_reversals_are_separate(self):
        self.opening(10000)
        one=self.post(self.movement(500))[1]['id']
        self.admin.cashbook_id=2
        self.opening(1000)
        self.assertEqual(self.admin.request('/api/movements',self.movement(2000,'out','other'))[0],409)
        two=self.admin.request('/api/movements',self.movement(200))[1]['id']
        self.assertEqual(self.balance(),1200)
        self.assertEqual(self.admin.request(f'/api/movements/{one}/reverse',{'reason':'TEST chybný pohyb'})[0],404)
        self.assertEqual(self.admin.request('/api/counts',{'actual_cents':1200,'ledger_through':one})[1]['code'],'STALE_COUNT')
        self.assertEqual(self.admin.request('/api/counts',{'actual_cents':1200,'ledger_through':two})[0],200)
        self.admin.cashbook_id=1
        self.assertEqual(self.balance(),10500)
        self.assertEqual(self.admin.request('/api/counts')[1]['counts'],[])
        self.assertEqual(self.admin.request('/api/summary')[1]['ledger_through'],one)
        self.assertEqual(len(self.admin.request('/api/movements')[1]['movements']),2)
        with closing(self.application.connect()) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO ledger(amount_cents,category,reason,created_at,business_day,author_id,cashbook_id) VALUES(-2000,'other','TEST','2026-11-26','2026-11-26',1,2)")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO counts(actual_cents,expected_cents,ledger_through,created_at,business_day,author_id,note,cashbook_id) VALUES(0,0,?,'2026-11-26','2026-11-26',1,'TEST',2)",(one,))

    def test_assign_and_revoke_apply_to_existing_sessions(self):
        self.opening(0)
        self.assign(2,[2])
        self.assertEqual([c['id'] for c in self.writer.request('/api/access')[1]['companies']],[2])
        self.writer.cashbook_id=1
        self.assertEqual(self.writer.request('/api/summary')[0],403)
        self.assertEqual(self.post(self.movement())[0],403)
        self.assign(2,[])
        self.assertEqual(self.writer.request('/api/access')[1]['cashbooks'],[])
        self.writer.cashbook_id=None
        self.assertEqual(self.writer.request('/api/summary')[0],403)
        self.assign(2,[1,2])
        self.assertEqual(len(self.writer.request('/api/access')[1]['cashbooks']),2)
        self.assertEqual(self.writer.request('/api/summary')[0],200)
        with closing(self.application.connect()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM access_audit').fetchone()[0],3)
            with self.assertRaises(sqlite3.IntegrityError):db.execute('DELETE FROM access_audit')

    def test_admin_can_add_company_cashbook_and_user(self):
        for client in [self.writer,self.account]:
            self.assertEqual(client.request('/api/admin')[0],403)
            self.assertEqual(client.request('/api/admin/companies',{'name':'TEST cudzia firma'})[0],403)
            self.assertEqual(client.request('/api/admin/users/2/companies',{'company_ids':[2]})[0],403)
        key=secrets.token_hex(16)
        a=self.admin.request('/api/admin/companies',{'name':'TEST Ďalšia firma'},key)
        b=self.admin.request('/api/admin/companies',{'name':'TEST Ďalšia firma'},key)
        self.assertEqual(a[0],200,a);self.assertTrue(b[1]['replayed'])
        company_id=a[1]['id']
        self.assertEqual(self.admin.request('/api/admin/companies',{'name':' test   ďalšia FIRMA '})[0],409)
        cash=self.admin.request('/api/admin/cashbooks',{'company_id':company_id,'name':'TEST Trezor'})
        self.assertEqual(cash[0],200,cash)
        self.assertEqual(self.admin.request('/api/admin/cashbooks',{'company_id':company_id,'name':'test trezor'})[0],409)
        body=dict(username='new.writer',display_name='TEST nový kolega',password=contracts.PASSWORD,role='writer',company_ids=[company_id])
        self.assertEqual(self.admin.request('/api/admin/users',dict(body,role='admin'))[0],400)
        self.assertEqual(self.admin.request('/api/admin/users',dict(body,company_ids=[999]))[0],400)
        created=self.admin.request('/api/admin/users',body)
        self.assertEqual(created[0],200,created)
        client=contracts.Client(self.url).login('new.writer')
        access=client.request('/api/access')[1]
        self.assertEqual([c['id'] for c in access['companies']],[company_id])
        self.assertEqual(len(access['cashbooks']),2)
        self.assertEqual(client.request('/api/summary')[1]['initialized'],False)
        client.cashbook_id=1
        self.assertEqual(client.request('/api/summary')[0],403)
        state=self.admin.request('/api/admin')[1]
        self.assertNotIn('password',json.dumps(state))
        with closing(self.application.connect()) as db:
            self.assertNotIn(contracts.PASSWORD,db.execute('SELECT details FROM access_audit ORDER BY id DESC LIMIT 1').fetchone()[0])

    def test_same_company_can_have_multiple_independent_cashbooks(self):
        self.opening(50000)
        created=self.admin.request('/api/admin/cashbooks',{'company_id':1,'name':'TEST Druhá kasa'})
        self.assertEqual(created[0],200,created)
        cashbook_id=created[1]['id']
        self.admin.cashbook_id=cashbook_id
        self.opening(3000)
        self.writer.cashbook_id=cashbook_id
        self.assertEqual(self.post(self.movement(200,'out','other'))[0],200)
        self.assertEqual(self.balance(),2800)
        self.admin.cashbook_id=1
        self.assertEqual(self.balance(),50000)

    def test_attachments_duplicates_and_exports_do_not_cross_companies(self):
        self.opening(10000)
        payload=self.movement(500,document_scope='TEST rovnaký zdroj',document_ref='001',
                              attachments=[dict(filename='firma-a.pdf',data=base64.b64encode(contracts.PDF+b'FIRMA-A').decode())])
        aid=self.post(payload)[1]['id']
        attachment_id=self.writer.request('/api/movements')[1]['movements'][0]['attachments'][0]['id']
        self.admin.cashbook_id=2
        self.opening(2000)
        payload['attachments']=[dict(filename='firma-b.pdf',data=base64.b64encode(contracts.PDF+b'FIRMA-B').decode())]
        payload['reason']='TEST iba firma B'
        result=self.admin.request('/api/movements',payload)
        self.assertEqual(result[0],200,result);self.assertEqual(result[1]['warnings'],[])
        self.assertEqual(self.admin.request(f'/api/attachments/{attachment_id}')[0],404)
        month=self.admin.request('/api/summary')[1]['today'][:7]
        status,raw,_=self.admin.request('/api/export?month='+month)
        self.assertEqual(status,200)
        with contracts.zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertIn('KBM.digital, s.r.o.',archive.read('suhrn.csv').decode('utf-8-sig'))
            self.assertIn('25.00',archive.read('suhrn.csv').decode('utf-8-sig'))
            self.assertNotIn(f'KP-{aid:06d}',archive.read('pohyby.csv').decode('utf-8-sig'))
            self.assertTrue(any(n.endswith('firma-b.pdf') for n in archive.namelist()))
            self.assertFalse(any(n.endswith('firma-a.pdf') for n in archive.namelist()))
        self.assertEqual(self.writer.request(f'/api/attachments/{attachment_id}?cashbook_id=2')[0],403)

    def test_idempotency_cannot_replay_another_cashbook(self):
        self.opening(10000)
        key=secrets.token_hex(16);payload=self.movement(100)
        self.assertEqual(self.admin.request('/api/movements',payload,key)[0],200)
        self.admin.cashbook_id=2;self.opening(1000)
        self.assertEqual(self.admin.request('/api/movements',payload,key)[1]['code'],'REQUEST_REUSED')
        self.assertEqual(self.balance(),1000)


class MigrationContracts(unittest.TestCase):
    def test_legacy_migration_preserves_rows_sessions_and_access(self):
        legacy_schema=app.SCHEMA.replace(' cashbook_id INTEGER NOT NULL DEFAULT 1 REFERENCES cashbooks(id),\n','')
        legacy_schema=legacy_schema[:legacy_schema.index('CREATE UNIQUE INDEX IF NOT EXISTS single_opening')]+'''
CREATE UNIQUE INDEX single_opening ON ledger(category) WHERE category='opening';
CREATE TABLE counts (id INTEGER PRIMARY KEY,actual_cents INTEGER NOT NULL,expected_cents INTEGER NOT NULL,
ledger_through INTEGER NOT NULL REFERENCES ledger(id),created_at TEXT NOT NULL,business_day TEXT NOT NULL,
author_id INTEGER NOT NULL REFERENCES users(id),note TEXT NOT NULL);
CREATE TABLE attachments (id INTEGER PRIMARY KEY,ledger_id INTEGER NOT NULL REFERENCES ledger(id),filename TEXT NOT NULL,
mime TEXT NOT NULL,digest TEXT NOT NULL,data BLOB NOT NULL);
CREATE TABLE requests (user_id INTEGER NOT NULL,request_key TEXT NOT NULL,fingerprint TEXT NOT NULL,response TEXT NOT NULL,
PRIMARY KEY(user_id,request_key));
CREATE TRIGGER immutable_ledger_UPDATE BEFORE UPDATE ON ledger BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER immutable_ledger_DELETE BEFORE DELETE ON ledger BEGIN SELECT RAISE(ABORT,'immutable'); END;
'''
        with tempfile.TemporaryDirectory(prefix='kbm-migration-') as temporary:
            path=Path(temporary)/'legacy.sqlite3'
            with closing(sqlite3.connect(path)) as db:
                db.executescript(legacy_schema)
                db.execute("INSERT INTO users VALUES(1,'admin','TEST admin','admin','hash',1)")
                db.execute("INSERT INTO users VALUES(2,'writer','TEST writer','writer','hash',1)")
                db.execute("INSERT INTO ledger(amount_cents,category,reason,created_at,business_day,author_id) VALUES(0,'opening','TEST nula','2026-11-26','2026-11-26',1)")
                db.execute("INSERT INTO sessions VALUES('token',2,'csrf',9999999999)")
                db.execute("INSERT INTO counts VALUES(1,0,0,1,'2026-11-26','2026-11-26',1,'TEST')")
                db.commit()
            cashbook=app.Cashbook(path);cashbook.initialize();cashbook.initialize()
            with closing(cashbook.connect()) as db:
                self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
                self.assertEqual(db.execute('SELECT cashbook_id,amount_cents,reason FROM ledger').fetchone()[:],(1,0,'TEST nula'))
                self.assertEqual(db.execute('SELECT cashbook_id FROM counts').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0],1)
                self.assertEqual([c['id'] for c in cashbook.access(db,dict(id=2,role='writer'))['companies']],[1])
                with self.assertRaises(sqlite3.IntegrityError):db.execute("UPDATE ledger SET reason='changed'")
