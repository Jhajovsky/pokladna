"""Contract tests through actual threaded HTTP, using fictitious data only."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import io
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app

PASSWORD='Fiktivne-testovacie-heslo!'
PDF=b'%PDF-1.4\n% TESTOVACI DOKLAD, BEZ OSOBNYCH UDAJOV\n%%EOF'


class Client:
    def __init__(self, url, cashbook_id=None):
        self.url,self.cookie,self.csrf=url,'',''
        self.cashbook_id=cashbook_id
    def request(self,path,body=None,key=None,method=None,extra=None):
        headers={'Cookie':self.cookie}
        if self.cashbook_id is not None:headers['X-Cashbook-ID']=str(self.cashbook_id)
        if body is not None:
            headers.update({'Content-Type':'application/json','X-KBM-Request':'1','X-CSRF-Token':self.csrf,
                            'Idempotency-Key':key or secrets.token_hex(16)})
        if extra: headers.update(extra)
        request=urllib.request.Request(self.url+path,data=json.dumps(body).encode() if body is not None else None,
                                       headers=headers,method=method)
        try: response=urllib.request.urlopen(request,timeout=30)
        except urllib.error.HTTPError as e: response=e
        with closing(response):
            raw=response.read()
            data=json.loads(raw) if 'application/json' in response.headers.get('Content-Type','') else raw
            if response.headers.get('Set-Cookie'):
                self.cookie=response.headers['Set-Cookie'].split(';')[0]
        if isinstance(data,dict) and 'csrf' in data:self.csrf=data['csrf']
        return response.status,data,response.headers
    def login(self,username):
        result=self.request('/api/login',dict(username=username,password=PASSWORD))
        assert result[0]==200,result
        return self


class HTTPContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='kbm-pokladna-test-')
        self.db=Path(self.temp.name)/'cash.sqlite3'
        self.application=app.Cashbook(self.db);self.application.initialize()
        for username,name,role in [('admin','Test správca','admin'),('writer','Test kolega A','writer'),
                                   ('writer2','Test kolega B','writer'),('account','Test účtovníctvo','accountant')]:
            self.application.create_user(username,name,role,PASSWORD)
        self.server=app.serve(self.application,port=0)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url=f'http://127.0.0.1:{self.server.server_port}'
        self.admin=Client(self.url).login('admin');self.writer=Client(self.url).login('writer')
        self.writer2=Client(self.url).login('writer2');self.account=Client(self.url).login('account')
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(5);self.temp.cleanup()
    def opening(self,cents=50000):
        status,result,_=self.admin.request('/api/opening',dict(amount_cents=cents,reason='TEST: zásuvka A, fyzický prepočet',confirmed=True))
        self.assertEqual(status,200,result);return result
    def movement(self,cents=18000,direction='in',category='invoice',**fields):
        return dict(amount_cents=cents,direction=direction,category=category,reason='TEST pohyb hotovosti',
                    party='Fiktívny zákazník',invoice_ref='TEST-F-001',**fields)
    def post(self,body,client=None,key=None):
        return (client or self.writer).request('/api/movements',body,key)
    def balance(self):
        status,result,_=self.admin.request('/api/summary');self.assertEqual(status,200,result);return result['balance_cents']
    def test_required_business_scenario(self):
        self.opening(50000)
        self.assertEqual(self.post(self.movement())[0],200)
        self.assertEqual(self.post(self.movement(3500,'out','refund'))[0],200)
        status,count,_=self.writer.request('/api/counts',dict(actual_cents=64000,ledger_through=3,note='TEST: overiť rozdiel'))
        self.assertEqual(status,200,count)
        self.assertEqual((count['expected_cents'],count['actual_cents'],count['difference_cents']),(64500,64000,-500))
        self.assertEqual(self.balance(),64500)
        summary=self.admin.request('/api/summary')[1]
        self.assertEqual(summary['last_count']['ledger_through'],3)
        self.assertEqual(summary['timezone'],'Europe/Bratislava')
        for table in ['ledger','counts']:
            with closing(self.application.connect()) as db:
                with self.assertRaises(sqlite3.IntegrityError):db.execute(f'DELETE FROM {table}')
                with self.assertRaises(sqlite3.IntegrityError):db.execute(f'UPDATE {table} SET author_id=2')
    def test_admin_opening_once_and_before_other_movements(self):
        self.assertEqual(self.post(self.movement())[0],409)
        opening=dict(amount_cents=0,reason='TEST nulový fyzický stav',confirmed=True)
        self.assertEqual(self.writer.request('/api/opening',opening)[0],403)
        self.assertEqual(self.account.request('/api/opening',opening)[0],403)
        self.assertEqual(self.admin.request('/api/opening',dict(opening,confirmed=False))[0],400)
        self.assertEqual(self.admin.request('/api/opening',opening)[0],200)
        self.assertEqual(self.admin.request('/api/opening',opening)[0],409)
        self.assertEqual(self.balance(),0)
    def test_same_invoice_partial_payments_and_cross_user_document_duplicate(self):
        self.opening(10000)
        a=self.movement(4000,document_scope='TEST: vydavateľ A / kasa A / 2026 / P',document_ref='001')
        a['invoice_ref']='F-100'
        b=dict(a,document_ref='002')
        first=self.post(a);second=self.post(b)
        self.assertEqual(first[0],200,first);self.assertEqual(second[0],200,second)
        self.assertTrue(second[1]['warnings']);self.assertEqual(self.balance(),18000)
        duplicate=self.post(a,client=self.writer2)
        self.assertEqual(duplicate[0],409,duplicate)
        self.assertEqual(duplicate[1]['code'],'DUPLICATE_DOCUMENT')
        self.assertEqual(duplicate[1]['duplicate_ids'],[first[1]['id']])
        self.assertEqual(self.balance(),18000)
        # A checkbox without a concrete reason is insufficient.
        self.assertEqual(self.post(dict(a,duplicate_ids=[first[1]['id']],duplicate_reason='áno'),client=self.writer2)[0],409)
        # An explicit distinction is permitted and preserved for audit.
        confirmed=dict(a,duplicate_ids=duplicate[1]['duplicate_ids'],duplicate_reason='TEST: iný skutočný pohyb po ručnom overení dokladov')
        override=self.post(confirmed,client=self.writer2);self.assertEqual(override[0],200,override)
        row=self.admin.request('/api/movements')[1]['movements'][0]
        self.assertEqual(row['duplicate_reason'],confirmed['duplicate_reason'])
        self.assertEqual(row['duplicate_ids'],[first[1]['id']])
    def test_same_document_number_different_sources_is_not_global_duplicate(self):
        self.opening(10000)
        a=self.movement(4000,document_scope='TEST obchod A / 2026 / P',document_ref='1')
        b=dict(a,document_scope='TEST obchod B / 2026 / P')
        self.assertEqual(self.post(a)[0],200);self.assertEqual(self.post(b)[0],200)
        # Whitespace/case differences cannot conceal the same source and reference.
        copied=dict(a,document_scope='  test OBCHOD   a / 2026 / p ',document_ref=' 1 ')
        self.assertEqual(self.post(copied,client=self.writer2)[1]['code'],'DUPLICATE_DOCUMENT')
        self.assertEqual(self.balance(),18000)
    def test_idempotency_and_payload_mismatch(self):
        self.opening(10000);key=secrets.token_hex(16);payload=self.movement(4000)
        a=self.post(payload,key=key);b=self.post(payload,key=key)
        self.assertEqual((a[0],b[0]),(200,200));self.assertTrue(b[1]['replayed'])
        self.assertEqual(a[1]['id'],b[1]['id']);self.assertEqual(self.balance(),14000)
        self.assertEqual(self.post(dict(payload,amount_cents=5000),key=key)[1]['code'],'REQUEST_REUSED')
        countkey=secrets.token_hex(16);payload=dict(actual_cents=14000,ledger_through=2,note='TEST')
        c=self.writer.request('/api/counts',payload,countkey);d=self.writer.request('/api/counts',payload,countkey)
        self.assertEqual(c[1]['id'],d[1]['id']);self.assertEqual(len(self.writer.request('/api/counts')[1]['counts']),1)
    def test_concurrent_withdrawals_never_overdraw(self):
        self.opening(10000)
        barrier=threading.Barrier(2)
        def withdraw(client):
            barrier.wait();return self.post(self.movement(8000,'out','other'),client=client)
        with ThreadPoolExecutor(2) as pool:
            futures=[pool.submit(withdraw,c) for c in [self.writer,self.writer2]]
            results=[f.result() for f in futures]
        self.assertEqual(sorted(r[0] for r in results),[200,409],results)
        self.assertEqual(self.balance(),2000)
    def test_concurrent_identical_request(self):
        self.opening(10000);key=secrets.token_hex(16);payload=self.movement(4000)
        barrier=threading.Barrier(2)
        def submit():barrier.wait();return self.post(payload,key=key)
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:submit(),range(2)))
        self.assertTrue(all(r[0]==200 for r in results),results)
        self.assertEqual(len({r[1]['id'] for r in results}),1);self.assertEqual(self.balance(),14000)
    def test_reversal_is_new_immutable_entry_and_cannot_repeat(self):
        self.opening(50000);original=self.post(self.movement(3500,'out','refund'))[1]['id']
        path=f'/api/movements/{original}/reverse';reason=dict(reason='TEST: nesprávne zadaná náhrada')
        self.assertEqual(self.writer.request(path,reason)[0],403)
        key=secrets.token_hex(16);a=self.admin.request(path,reason,key);b=self.admin.request(path,reason,key)
        self.assertEqual((a[0],b[0]),(200,200));self.assertTrue(b[1]['replayed'])
        self.assertEqual(self.balance(),50000)
        self.assertEqual(self.admin.request(path,reason)[1]['code'],'ALREADY_REVERSED')
        rows=self.admin.request('/api/movements')[1]['movements']
        orig=next(r for r in rows if r['id']==original)
        self.assertEqual(orig['reversed_by'],a[1]['id']);self.assertEqual(rows[0]['reversal_of'],original)
        self.assertEqual(self.admin.request(f'/api/movements/{a[1]["id"]}/reverse',reason)[0],409)
        self.assertEqual(self.admin.request('/api/movements/1/reverse',reason)[0],409)
        self.assertEqual(self.admin.request(path,{},method='DELETE')[0],405)
    def test_concurrent_reversals(self):
        self.opening(10000);mid=self.post(self.movement(3000,'out','other'))[1]['id'];barrier=threading.Barrier(2)
        def reverse():barrier.wait();return self.admin.request(f'/api/movements/{mid}/reverse',dict(reason='TEST: chybný hotovostný pohyb'))
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:reverse(),range(2)))
        self.assertEqual(sorted(r[0] for r in results),[200,409]);self.assertEqual(self.balance(),10000)
    def test_reversal_cannot_make_balance_negative(self):
        self.opening(0);mid=self.post(self.movement(10000))[1]['id']
        self.assertEqual(self.post(self.movement(8000,'out','other'))[0],200)
        result=self.admin.request(f'/api/movements/{mid}/reverse',dict(reason='TEST: chybný príjem z faktúry'))
        self.assertEqual(result[1]['code'],'INSUFFICIENT_FUNDS');self.assertEqual(self.balance(),2000)
    def test_counts_are_snapshot_and_detect_intervening_entry(self):
        self.opening(10000);self.post(self.movement(1000))
        stale=self.writer.request('/api/counts',dict(actual_cents=10000,ledger_through=1,note='TEST'))
        self.assertEqual(stale[1]['code'],'STALE_COUNT')
        self.assertEqual(self.writer.request('/api/counts')[1]['counts'],[])
        count=self.writer.request('/api/counts',dict(actual_cents=10500,ledger_through=2,note='TEST'))[1]
        self.post(self.movement(500))
        summary=self.admin.request('/api/summary')[1]
        self.assertEqual(summary['last_count']['expected_cents'],11000)
        self.assertEqual(summary['last_count']['actual_cents'],10500)
        self.assertEqual(summary['balance_cents'],11500);self.assertEqual(count['difference_cents'],-500)
    def test_server_roles_and_private_attachments_and_export(self):
        self.opening(10000)
        attachment=dict(filename='TEST-blocek.pdf',data=base64.b64encode(PDF).decode())
        mid=self.post(self.movement(3500,'out','refund',attachments=[attachment]))[1]['id']
        rows=self.writer.request('/api/movements')[1]['movements'];aid=next(r for r in rows if r['id']==mid)['attachments'][0]['id']
        path=f'/api/attachments/{aid}'
        for client in [self.admin,self.writer,self.account]:self.assertEqual(client.request(path)[0],200)
        self.assertEqual(self.writer.request(path)[1],PDF)
        self.assertEqual(self.writer2.request(path)[0],403)
        self.assertEqual(Client(self.url).request(path)[0],401)
        month=self.admin.request('/api/summary')[1]['today'][:7]
        self.assertEqual(self.writer.request('/api/export?month='+month)[0],403)
        for client in [self.admin,self.account]:
            status,data,_=client.request('/api/export?month='+month);self.assertEqual(status,200)
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                file=next(n for n in z.namelist() if n.endswith('.pdf'));self.assertEqual(z.read(file),PDF)
                self.assertIn(b'65.00',z.read('suhrn.csv'))
        self.assertEqual(self.account.request('/api/movements',self.movement())[0],403)
        self.assertEqual(self.account.request('/api/counts',dict(actual_cents=6500,ledger_through=2))[0],403)
        self.assertEqual(self.balance(),6500)
    def test_bad_amounts_and_categories_are_atomic(self):
        self.opening(10000)
        for amount in [1.5,True,'3500',0,-1,10**20]:
            self.assertEqual(self.post(self.movement(amount))[0],400,amount)
        self.assertEqual(self.post(self.movement(500,'in','refund'))[0],400)
        self.assertEqual(self.post(self.movement(500,'out','invoice'))[0],400)
        self.assertEqual(self.post(self.movement(500,document_ref='1'))[0],400)
        self.assertEqual(self.post(self.movement(500,attachments=[{'filename':'fake.pdf','data':base64.b64encode(b'<html>bad</html>').decode()}]))[0],400)
        self.assertEqual(self.post(self.movement(500,attachments=[{'filename':'x.pdf','data':'not base64'}]))[0],400)
        self.assertEqual(self.balance(),10000)
    def test_authentication_csrf_logout_and_filters(self):
        self.opening(10000)
        self.assertEqual(Client(self.url).request('/api/summary')[0],401)
        self.assertEqual(self.writer.request('/api/movements',self.movement(),extra={'X-CSRF-Token':'wrong'})[0],403)
        self.assertEqual(self.writer.request('/api/movements',self.movement(),extra={'X-KBM-Request':'0'})[0],403)
        self.assertEqual(self.balance(),10000)
        self.post(self.movement(1000));self.post(self.movement(500,'out','transfer'))
        rows=self.writer.request('/api/movements?direction=out&q=TEST')[1]['movements']
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['category'],'transfer')
        self.assertEqual(self.writer.request('/api/logout',{})[0],200)
        self.assertEqual(self.writer.request('/api/summary')[0],401)
        self.assertEqual(self.writer.request('/')[0],200)
    def test_export_month_boundary_bratislava_and_safe_csv(self):
        def at(iso):
            now=datetime.fromisoformat(iso)
            return lambda:(now.isoformat(),now.astimezone(app.ZONE).date().isoformat())
        with patch('app.stamp',at('2026-10-31T22:30:00+00:00')):self.opening(10000)
        body=self.movement(4000);body['reason']='=HYPERLINK("TEST")';body['party']='@TEST'
        with patch('app.stamp',at('2026-10-31T23:30:00+00:00')):self.post(body)
        data=self.account.request('/api/export?month=2026-11')[1]
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            summary=z.read('suhrn.csv').decode('utf-8-sig');movements=z.read('pohyby.csv').decode('utf-8-sig')
            self.assertIn('Počiatočný stav EUR;100.00',summary)
            self.assertIn('Konečný stav EUR;140.00',summary)
            self.assertIn('2026-11-01',movements)
            self.assertIn("'=HYPERLINK",movements);self.assertIn("'@TEST",movements)
            self.assertNotIn('Počiatočný stav',movements)
        self.assertEqual(self.account.request('/api/export?month=2026-13')[0],400)
    def test_receipt_date_is_informational_not_cash_movement_date(self):
        self.opening(10000);today=self.admin.request('/api/summary')[1]['today']
        self.post(self.movement(3500,'out','refund',receipt_date='2020-01-01'))
        row=self.admin.request('/api/movements')[1]['movements'][0]
        self.assertEqual(row['receipt_date'],'2020-01-01');self.assertEqual(row['business_day'],today)
        self.assertEqual(self.balance(),6500)
    def test_application_survives_real_process_restart_and_backup(self):
        self.opening(50000)
        payload=self.movement(3500,'out','refund',attachments=[dict(filename='TEST.pdf',data=base64.b64encode(PDF).decode())])
        self.post(payload)
        command=[sys.executable,str(app.ROOT/'app.py'),'serve','--db',str(self.db),'--port','0']
        def start():
            p=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            line=p.stdout.readline().strip();self.assertIn('http://',line)
            return p,Client(line.split('http://',1)[0] and 'http://'+line.split('http://',1)[1])
        process,client=start()
        try:
            client.login('admin');cookie,csrf=client.cookie,client.csrf
            self.assertEqual(client.request('/api/summary')[1]['balance_cents'],46500)
        finally:process.terminate();process.communicate(timeout=10)
        process,client=start();client.cookie=cookie;client.csrf=csrf
        try:
            self.assertEqual(client.request('/api/summary')[1]['balance_cents'],46500)
            self.assertEqual(client.request('/api/attachments/1')[1],PDF)
            self.assertEqual(len(client.request('/api/movements')[1]['movements']),2)
        finally:process.terminate();process.communicate(timeout=10)
        dest=Path(self.temp.name)/'backup.sqlite3'
        result=subprocess.run([sys.executable,str(app.ROOT/'app.py'),'backup','--db',str(self.db),'--output',str(dest)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        with closing(sqlite3.connect(dest)) as backup:
            self.assertEqual(backup.execute('SELECT SUM(amount_cents) FROM ledger').fetchone()[0],46500)
            self.assertEqual(backup.execute('SELECT data FROM attachments').fetchone()[0],PDF)


if __name__=='__main__':unittest.main(verbosity=2)
