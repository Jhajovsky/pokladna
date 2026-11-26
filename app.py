#!/usr/bin/env python3
"""KBM Pokladňa: local test app. Python 3.11+, standard library only."""
import argparse
import base64
import csv
from contextlib import closing
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from socketserver import ThreadingMixIn
import threading
import time
import traceback
import unicodedata
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server
import zipfile
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
ZONE = ZoneInfo('Europe/Bratislava')
CATEGORIES = {'invoice': 'Úhrada faktúry', 'refund': 'Náhrada firemného výdavku',
              'other': 'Iný pohyb', 'transfer': 'Prevod / dotácia kasy',
              'opening': 'Počiatočný stav', 'reversal': 'Storno'}
ROLES = {'admin': 'Správca', 'writer': 'Zapisovateľ', 'accountant': 'Účtovníctvo'}
ORGANIZATION_SCHEMA = '''
CREATE TABLE IF NOT EXISTS companies (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS cashbooks (
 id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
 name TEXT NOT NULL, name_key TEXT NOT NULL, UNIQUE(company_id,name_key));
CREATE TABLE IF NOT EXISTS user_companies (
 user_id INTEGER NOT NULL REFERENCES users(id), company_id INTEGER NOT NULL REFERENCES companies(id),
 PRIMARY KEY(user_id,company_id));
CREATE TABLE IF NOT EXISTS access_audit (
 id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES users(id),
 created_at TEXT NOT NULL, action TEXT NOT NULL, details TEXT NOT NULL);
'''
SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','writer','accountant')), password TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions (
 token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 csrf TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ledger (
 id INTEGER PRIMARY KEY AUTOINCREMENT, amount_cents INTEGER NOT NULL CHECK(typeof(amount_cents)='integer'),
 cashbook_id INTEGER NOT NULL DEFAULT 1 REFERENCES cashbooks(id),
 category TEXT NOT NULL CHECK(category IN ('invoice','refund','other','transfer','opening','reversal')),
 reason TEXT NOT NULL, party TEXT NOT NULL DEFAULT '', invoice_ref TEXT NOT NULL DEFAULT '',
 document_scope TEXT NOT NULL DEFAULT '', document_ref TEXT NOT NULL DEFAULT '', receipt_date TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, business_day TEXT NOT NULL, author_id INTEGER NOT NULL REFERENCES users(id),
 reversal_of INTEGER UNIQUE REFERENCES ledger(id), duplicate_reason TEXT NOT NULL DEFAULT '',
 duplicate_ids TEXT NOT NULL DEFAULT '[]',
 CHECK((category='opening' AND amount_cents>=0) OR (category!='opening' AND amount_cents!=0)),
 CHECK((category='reversal')=(reversal_of IS NOT NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS single_opening ON ledger(cashbook_id) WHERE category='opening';
CREATE INDEX IF NOT EXISTS ledger_cashbook ON ledger(cashbook_id,id);
CREATE INDEX IF NOT EXISTS ledger_day ON ledger(business_day,id);
CREATE TABLE IF NOT EXISTS counts (
 id INTEGER PRIMARY KEY, actual_cents INTEGER NOT NULL CHECK(typeof(actual_cents)='integer' AND actual_cents>=0),
 cashbook_id INTEGER NOT NULL DEFAULT 1 REFERENCES cashbooks(id),
 expected_cents INTEGER NOT NULL, ledger_through INTEGER NOT NULL REFERENCES ledger(id),
 created_at TEXT NOT NULL, business_day TEXT NOT NULL, author_id INTEGER NOT NULL REFERENCES users(id), note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attachments (
 id INTEGER PRIMARY KEY, ledger_id INTEGER NOT NULL REFERENCES ledger(id), filename TEXT NOT NULL,
 mime TEXT NOT NULL, digest TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS requests (
 user_id INTEGER NOT NULL REFERENCES users(id), request_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
 response TEXT NOT NULL, PRIMARY KEY(user_id,request_key));
CREATE TRIGGER IF NOT EXISTS balance_guard BEFORE INSERT ON ledger
 WHEN (SELECT COALESCE(SUM(amount_cents),0) FROM ledger WHERE cashbook_id=NEW.cashbook_id)+NEW.amount_cents<0
 BEGIN SELECT RAISE(ABORT,'negative_balance'); END;
CREATE TRIGGER IF NOT EXISTS reversal_cashbook_guard BEFORE INSERT ON ledger
 WHEN NEW.reversal_of IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM ledger WHERE id=NEW.reversal_of AND cashbook_id=NEW.cashbook_id)
 BEGIN SELECT RAISE(ABORT,'wrong_cashbook'); END;
CREATE TRIGGER IF NOT EXISTS count_cashbook_guard BEFORE INSERT ON counts
 WHEN NOT EXISTS (SELECT 1 FROM ledger WHERE id=NEW.ledger_through AND cashbook_id=NEW.cashbook_id)
 BEGIN SELECT RAISE(ABORT,'wrong_cashbook'); END;
'''
for _table in ('ledger', 'counts', 'attachments', 'requests', 'access_audit'):
    for _op in ('UPDATE', 'DELETE'):
        SCHEMA += f"CREATE TRIGGER IF NOT EXISTS immutable_{_table}_{_op} BEFORE {_op} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable'); END;\n"


class Problem(Exception):
    def __init__(self, status, message, code='INVALID', **extra):
        self.status, self.payload = status, dict(error=message, code=code, **extra)


def stamp():
    now = datetime.now(timezone.utc)
    return now.isoformat(timespec='microseconds'), now.astimezone(ZONE).date().isoformat()


def norm(value):
    return ' '.join(unicodedata.normalize('NFKC', value).upper().split())


def text_field(data, key, required=False, maximum=300):
    value = data.get(key, '')
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value:
        raise Problem(400, f'Neplatné pole: {key}.')
    value = value.strip()
    if required and not value:
        raise Problem(400, f'Vyplňte pole: {key}.')
    return value


def money(data, key='amount_cents', allow_zero=False):
    value = data.get(key)
    if type(value) is not int or value < (0 if allow_zero else 1) or value > 100_000_000_00:
        raise Problem(400, 'Zadajte platnú sumu v celých centoch (najviac 100 mil. €).')
    return value


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()


def check_password(password, encoded):
    salt = encoded.split(':')[0]
    return hmac.compare_digest(password_hash(password, salt), encoded)


class Cashbook:
    def __init__(self, database):
        self.database = str(database)
        self.failed = {}
        self.login_lock = threading.Lock()

    def connect(self):
        db = sqlite3.connect(self.database, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=20000')
        return db

    def initialize(self):
        path = Path(self.database)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            columns = {r['name'] for r in db.execute('PRAGMA table_info(ledger)')}
            legacy = bool(columns) and 'cashbook_id' not in columns
            # Legacy rows belong to the original cashbook; migration is atomic.
            # Foreign keys must be disabled before adding a non-null REFERENCES
            # column with a default to an existing SQLite table.
            if legacy:
                db.execute('PRAGMA foreign_keys=OFF')
            migration = '''
ALTER TABLE ledger ADD COLUMN cashbook_id INTEGER NOT NULL DEFAULT 1 REFERENCES cashbooks(id);
ALTER TABLE counts ADD COLUMN cashbook_id INTEGER NOT NULL DEFAULT 1 REFERENCES cashbooks(id);
DROP INDEX IF EXISTS single_opening;
DROP TRIGGER IF EXISTS balance_guard;
''' if legacy else ''
            seed = '''
INSERT OR IGNORE INTO companies(id,name,name_key) VALUES(1,'KBM, s.r.o.','KBM, S.R.O.');
INSERT OR IGNORE INTO companies(id,name,name_key) VALUES(2,'KBM.digital, s.r.o.','KBM.DIGITAL, S.R.O.');
INSERT OR IGNORE INTO cashbooks(id,company_id,name,name_key) VALUES(1,1,'Hlavná pokladňa','HLAVNÁ POKLADŇA');
INSERT OR IGNORE INTO cashbooks(id,company_id,name,name_key) VALUES(2,2,'Hlavná pokladňa','HLAVNÁ POKLADŇA');
'''
            if legacy:
                seed += 'INSERT OR IGNORE INTO user_companies SELECT id,1 FROM users;\n'
            try:
                db.executescript('BEGIN IMMEDIATE;\n' + ORGANIZATION_SCHEMA + migration + SCHEMA + seed +
                                 'PRAGMA user_version=2;\nCOMMIT;')
            except Exception:
                db.rollback()
                raise
            finally:
                db.execute('PRAGMA foreign_keys=ON')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise RuntimeError('Databáza obsahuje neplatné väzby.')
        os.chmod(path, 0o600)

    def create_user(self, username, name, role, password, company_ids=None):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                cur = db.execute('INSERT INTO users(username,display_name,role,password) VALUES(?,?,?,?)',
                                 (username, name, role, password_hash(password)))
                db.executemany('INSERT INTO user_companies VALUES(?,?)',
                               [(cur.lastrowid, c) for c in ([1] if company_ids is None else company_ids)])
                db.commit()
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def access(db, user):
        companies = [dict(r) for r in db.execute('''SELECT c.id,c.name FROM companies c
          WHERE ?='admin' OR EXISTS (SELECT 1 FROM user_companies uc WHERE uc.company_id=c.id AND uc.user_id=?)
          ORDER BY c.id''', (user['role'], user['id']))]
        allowed = {c['id'] for c in companies}
        cashbooks = [dict(r) for r in db.execute('''SELECT b.id,b.company_id,b.name,c.name AS company_name
          FROM cashbooks b JOIN companies c ON c.id=b.company_id ORDER BY b.id''') if r['company_id'] in allowed]
        return dict(companies=companies, cashbooks=cashbooks)

    @staticmethod
    def require_cashbook(db, user, cashbook_id):
        row = db.execute('''SELECT b.*,c.name AS company_name FROM cashbooks b JOIN companies c ON c.id=b.company_id
          WHERE b.id=? AND (?='admin' OR EXISTS (SELECT 1 FROM user_companies uc
          WHERE uc.company_id=b.company_id AND uc.user_id=?))''',
                         (cashbook_id, user['role'], user['id'])).fetchone()
        if row is None:
            raise Problem(403, 'K tejto pokladni nemáte prístup. Požiadajte správcu o pridelenie firmy.', 'CASHBOOK_ACCESS')
        return dict(row)

    def selected_cashbook(self, db, user, env, query):
        header, param = env.get('HTTP_X_CASHBOOK_ID'), query.get('cashbook_id', [None])[0]
        if header and param and header != param:
            raise Problem(400, 'Výber pokladne sa nezhoduje.')
        selected = header or param
        if selected is None:
            available = self.access(db, user)['cashbooks']
            if not available:
                raise Problem(403, 'Zatiaľ nemáte pridelenú firmu. Kontaktujte správcu.', 'CASHBOOK_ACCESS')
            selected = str(available[0]['id'])
        if not re.fullmatch(r'[1-9][0-9]{0,9}', selected):
            raise Problem(400, 'Vyberte platnú pokladňu.')
        return self.require_cashbook(db, user, int(selected))

    def admin_state(self, db, user):
        self.roles(user, 'admin')
        db.execute('BEGIN')
        try:
            result = self.access(db,user)
            users = [dict(r) for r in db.execute('SELECT id,username,display_name,role,active FROM users ORDER BY id')]
            for person in users:
                person['company_ids'] = [r[0] for r in db.execute(
                    'SELECT company_id FROM user_companies WHERE user_id=? ORDER BY company_id', (person['id'],))]
            return dict(result, users=users)
        finally:
            db.rollback()

    @staticmethod
    def company_ids(db, data):
        values = data.get('company_ids')
        if not isinstance(values,list) or len(values)>200 or any(type(v) is not int or v<1 for v in values):
            raise Problem(400,'Vyberte platné firmy používateľa.')
        values = sorted(set(values))
        if any(not db.execute('SELECT 1 FROM companies WHERE id=?',(v,)).fetchone() for v in values):
            raise Problem(400,'Niektorá z vybraných firiem neexistuje.')
        return values

    def admin_change(self, db, user, path, data):
        self.roles(user,'admin')
        if path == '/api/admin/companies':
            name = text_field(data,'name',True,160)
            if db.execute('SELECT 1 FROM companies WHERE name_key=?',(norm(name),)).fetchone():
                raise Problem(409,'Firma s týmto názvom už existuje.')
            cur = db.execute('INSERT INTO companies(name,name_key) VALUES(?,?)',(name,norm(name)))
            company_id = cur.lastrowid
            db.execute('INSERT INTO cashbooks(company_id,name,name_key) VALUES(?,?,?)',
                       (company_id,'Hlavná pokladňa',norm('Hlavná pokladňa')))
            result = dict(id=company_id)
        elif path == '/api/admin/cashbooks':
            company_id = data.get('company_id')
            if type(company_id) is not int or not db.execute('SELECT 1 FROM companies WHERE id=?',(company_id,)).fetchone():
                raise Problem(400,'Vyberte existujúcu firmu.')
            name = text_field(data,'name',True,120)
            if db.execute('SELECT 1 FROM cashbooks WHERE company_id=? AND name_key=?',(company_id,norm(name))).fetchone():
                raise Problem(409,'Táto firma už má pokladňu s týmto názvom.')
            cur = db.execute('INSERT INTO cashbooks(company_id,name,name_key) VALUES(?,?,?)',(company_id,name,norm(name)))
            result = dict(id=cur.lastrowid,company_id=company_id)
        elif path == '/api/admin/users':
            username = text_field(data,'username',True,80)
            if not re.fullmatch(r'[A-Za-z0-9_.@-]{3,80}',username):
                raise Problem(400,'Prihlasovacie meno musí mať 3–80 znakov: písmená bez diakritiky, čísla, bodka, @, _ alebo pomlčka.')
            name = text_field(data,'display_name',True,160)
            role = data.get('role')
            if role not in ('writer','accountant'):
                raise Problem(400,'Vyberte rolu zapisovateľ alebo účtovníctvo.')
            password = text_field(data,'password',True,300)
            if len(password)<10:
                raise Problem(400,'Heslo musí mať aspoň 10 znakov.')
            companies = self.company_ids(db,data)
            if db.execute('SELECT 1 FROM users WHERE lower(username)=lower(?)',(username,)).fetchone():
                raise Problem(409,'Prihlasovacie meno už existuje.')
            cur = db.execute('INSERT INTO users(username,display_name,role,password) VALUES(?,?,?,?)',
                             (username,name,role,password_hash(password)))
            db.executemany('INSERT INTO user_companies VALUES(?,?)', [(cur.lastrowid,c) for c in companies])
            result = dict(id=cur.lastrowid)
        elif re.fullmatch(r'/api/admin/users/\d+/companies',path):
            person_id = int(path.split('/')[4])
            person = db.execute('SELECT id,role FROM users WHERE id=?',(person_id,)).fetchone()
            if person is None:
                raise Problem(404,'Používateľ neexistuje.')
            if person['role']=='admin':
                raise Problem(400,'Správca má prístup ku všetkým firmám.')
            companies = self.company_ids(db,data)
            db.execute('DELETE FROM user_companies WHERE user_id=?',(person_id,))
            db.executemany('INSERT INTO user_companies VALUES(?,?)',[(person_id,c) for c in companies])
            result = dict(id=person_id,company_ids=companies)
        else:
            raise Problem(404,'Činnosť neexistuje.')
        # Keep access changes auditable; never record submitted passwords.
        details = {k:v for k,v in data.items() if k!='password'}
        details['result'] = result
        db.execute('INSERT INTO access_audit(author_id,created_at,action,details) VALUES(?,?,?,?)',
                   (user['id'],stamp()[0],path,json.dumps(details,ensure_ascii=False)))
        return result

    def user(self, env, db):
        from http.cookies import SimpleCookie
        cookie = SimpleCookie()
        try:
            cookie.load(env.get('HTTP_COOKIE', ''))
            token = cookie['kbm_session'].value
        except Exception:
            raise Problem(401, 'Prihláste sa.', 'AUTH')
        row = db.execute('''SELECT u.id,u.username,u.display_name,u.role,s.csrf FROM sessions s
          JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires>? AND u.active=1''',
                         (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        if row is None:
            raise Problem(401, 'Prihlásenie vypršalo. Prihláste sa znovu.', 'AUTH')
        return dict(row)

    @staticmethod
    def roles(user, *allowed):
        if user['role'] not in allowed:
            raise Problem(403, 'Na túto činnosť nemáte oprávnenie.', 'FORBIDDEN')

    @staticmethod
    def balance(db, cashbook_id=1):
        return db.execute('SELECT COALESCE(SUM(amount_cents),0) FROM ledger WHERE cashbook_id=?', (cashbook_id,)).fetchone()[0]

    def movement_rows(self, db, where='', params=(), cashbook_id=1):
        rows = db.execute('''SELECT l.*,u.display_name AS author,
          (SELECT r.id FROM ledger r WHERE r.reversal_of=l.id AND r.cashbook_id=l.cashbook_id) AS reversed_by,
          (SELECT COALESCE(SUM(x.amount_cents),0) FROM ledger x WHERE x.id<=l.id AND x.cashbook_id=l.cashbook_id) AS balance_after
          FROM ledger l JOIN users u ON u.id=l.author_id WHERE l.cashbook_id=? ''' + where + ' ORDER BY l.id DESC', (cashbook_id,*params)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['internal_id'] = f'KP-{item["id"]:06d}'
            item['attachments'] = [dict(a) for a in db.execute(
                'SELECT id,filename,mime,digest FROM attachments WHERE ledger_id=?', (item['id'],))]
            item['duplicate_ids'] = json.loads(item['duplicate_ids'])
            result.append(item)
        return result

    def summary(self, db, cashbook_id=1):
        db.execute('BEGIN')
        try:
            count = db.execute('''SELECT c.*,u.display_name AS author FROM counts c JOIN users u
              ON u.id=c.author_id WHERE c.cashbook_id=? ORDER BY c.id DESC LIMIT 1''', (cashbook_id,)).fetchone()
            return dict(cashbook_id=cashbook_id, balance_cents=self.balance(db,cashbook_id), initialized=bool(db.execute(
                "SELECT 1 FROM ledger WHERE category='opening' AND cashbook_id=?", (cashbook_id,)).fetchone()),
                last_count=dict(count) if count else None,
                today=stamp()[1], timezone='Europe/Bratislava',
                ledger_through=db.execute('SELECT COALESCE(MAX(id),0) FROM ledger WHERE cashbook_id=?', (cashbook_id,)).fetchone()[0])
        finally:
            db.rollback()

    @staticmethod
    def parse_attachments(data):
        entries = data.get('attachments', [])
        if not isinstance(entries, list) or len(entries) > 3:
            raise Problem(400, 'Priložte najviac 3 súbory.')
        files, total = [], 0
        for item in entries:
            if not isinstance(item, dict):
                raise Problem(400, 'Neplatná príloha.')
            filename = text_field(item, 'filename', True, 140)
            filename = re.split(r'[/\\]', filename)[-1]
            try:
                raw = base64.b64decode(item.get('data', ''), validate=True)
            except Exception:
                raise Problem(400, 'Neplatná príloha.')
            mime = None
            if raw.startswith(b'%PDF-') and filename.lower().endswith('.pdf'):
                mime = 'application/pdf'
            elif raw.startswith(b'\x89PNG\r\n\x1a\n') and filename.lower().endswith('.png'):
                mime = 'image/png'
            elif raw.startswith(b'\xff\xd8\xff') and filename.lower().endswith(('.jpg', '.jpeg')):
                mime = 'image/jpeg'
            elif raw.startswith(b'RIFF') and raw[8:12] == b'WEBP' and filename.lower().endswith('.webp'):
                mime = 'image/webp'
            if not mime or not raw or len(raw) > 5*1024*1024:
                raise Problem(400, 'Povolené sú PDF, JPG, PNG a WebP do 5 MB.')
            total += len(raw)
            files.append((filename, mime, hashlib.sha256(raw).hexdigest(), raw))
        if total > 8*1024*1024:
            raise Problem(400, 'Prílohy spolu môžu mať najviac 8 MB.')
        return files

    def mutate(self, db, user, path, data, key, cashbook_id=1):
        management = path.startswith('/api/admin/')
        self.roles(user, *('admin',) if management else ('admin', 'writer'))
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', key):
            raise Problem(400, 'Chýba platný identifikátor odoslania.')
        fingerprint = hashlib.sha256((str(None if management else cashbook_id) + path + json.dumps(data, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
        db.execute('BEGIN IMMEDIATE')
        try:
            if not management:
                self.require_cashbook(db,user,cashbook_id)
            old = db.execute('SELECT fingerprint,response FROM requests WHERE user_id=? AND request_key=?', (user['id'],key)).fetchone()
            if old:
                if old['fingerprint'] != fingerprint:
                    raise Problem(409, 'Identifikátor odoslania už patrí inému zápisu.', 'REQUEST_REUSED')
                result = json.loads(old['response'])
                result['replayed'] = True
                db.rollback()
                return result
            if management:
                result = self.admin_change(db,user,path,data)
                db.execute('INSERT INTO requests VALUES(?,?,?,?)',(user['id'],key,fingerprint,json.dumps(result,ensure_ascii=False)))
                db.commit()
                return result
            now, day = stamp()
            balance = self.balance(db,cashbook_id)
            initialized = bool(db.execute("SELECT 1 FROM ledger WHERE category='opening' AND cashbook_id=?", (cashbook_id,)).fetchone())
            if path == '/api/opening':
                self.roles(user, 'admin')
                if initialized:
                    raise Problem(409, 'Počiatočný stav už bol potvrdený.', 'ALREADY_OPEN')
                if data.get('confirmed') is not True:
                    raise Problem(400, 'Potvrďte fyzický prepočet a jednu konkrétnu kasu.')
                amount = money(data, allow_zero=True)
                reason = text_field(data, 'reason', True)
                cur = db.execute('''INSERT INTO ledger(amount_cents,category,reason,created_at,business_day,author_id,cashbook_id)
                     VALUES(?,'opening',?,?,?,?,?)''', (amount,reason,now,day,user['id'],cashbook_id))
                result = dict(id=cur.lastrowid, balance_cents=amount)
            elif not initialized:
                raise Problem(409, 'Správca musí najprv potvrdiť počiatočný stav.', 'NOT_OPEN')
            elif path == '/api/counts':
                actual = money(data, 'actual_cents', True)
                note = text_field(data, 'note', maximum=600)
                current = db.execute('SELECT MAX(id) FROM ledger WHERE cashbook_id=?', (cashbook_id,)).fetchone()[0]
                # Prevent silently reconciling a different ledger than the user saw.
                if type(data.get('ledger_through')) is not int or data['ledger_through'] != current:
                    raise Problem(409, 'Počas prepočtu pribudol pohyb. Obnovte stav a prepočítajte kasu.', 'STALE_COUNT')
                cur = db.execute('''INSERT INTO counts(actual_cents,expected_cents,ledger_through,created_at,business_day,author_id,note,cashbook_id)
                      VALUES(?,?,?,?,?,?,?,?)''',(actual,balance,current,now,day,user['id'],note,cashbook_id))
                result = dict(id=cur.lastrowid,expected_cents=balance,actual_cents=actual,
                              difference_cents=actual-balance,balance_cents=balance)
            elif path == '/api/movements':
                amount = money(data)
                direction = data.get('direction')
                category = data.get('category')
                if direction not in ('in','out') or category not in ('invoice','refund','transfer','other'):
                    raise Problem(400, 'Vyberte platný druh a smer pohybu.')
                if (category == 'refund' and direction != 'out') or (category == 'invoice' and direction != 'in'):
                    raise Problem(400, 'Úhrada faktúry je príjem; náhrada výdavku je výdaj.')
                reason = text_field(data,'reason',True,600)
                party = text_field(data,'party',category in ('invoice','refund'))
                invoice = text_field(data,'invoice_ref',category == 'invoice',100)
                docref = text_field(data,'document_ref',maximum=100)
                scope = text_field(data,'document_scope',bool(docref),160)
                receipt_date = text_field(data,'receipt_date',maximum=10)
                if receipt_date:
                    try:
                        datetime.strptime(receipt_date, '%Y-%m-%d')
                    except ValueError:
                        raise Problem(400, 'Neplatný dátum pôvodného nákupu.')
                files = self.parse_attachments(data)
                matches = []
                if docref:
                    matches = [r['id'] for r in db.execute(
                        "SELECT id,document_ref,document_scope FROM ledger WHERE category!='reversal' AND cashbook_id=? ORDER BY id", (cashbook_id,))
                        if norm(r['document_ref']) == norm(docref) and norm(r['document_scope']) == norm(scope)]
                duplicate_reason = text_field(data,'duplicate_reason',maximum=600)
                if matches and (data.get('duplicate_ids') != matches or len(duplicate_reason) < 12):
                    raise Problem(409,'Tento hotovostný doklad už v knihe je. Overte, či nejde o tú istú platbu.',
                                  'DUPLICATE_DOCUMENT',duplicate_ids=matches)
                warnings = []
                if invoice and any(norm(r[0]) == norm(invoice) for r in db.execute(
                        "SELECT invoice_ref FROM ledger WHERE category='invoice' AND cashbook_id=?", (cashbook_id,))):
                    warnings.append('Faktúra už má pohyb. Ďalšia čiastková úhrada je povolená; overte sumu a samostatný doklad.')
                signed = amount if direction == 'in' else -amount
                if balance+signed < 0:
                    raise Problem(409,'Na tento výdaj nie je v kase dostatok evidovanej hotovosti.','INSUFFICIENT_FUNDS')
                cur = db.execute('''INSERT INTO ledger(amount_cents,category,reason,party,invoice_ref,document_scope,
                  document_ref,receipt_date,created_at,business_day,author_id,duplicate_reason,duplicate_ids,cashbook_id)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                  (signed,category,reason,party,invoice,scope,docref,receipt_date,now,day,user['id'],
                   duplicate_reason if matches else '',json.dumps(matches),cashbook_id))
                for file in files:
                    db.execute('INSERT INTO attachments(ledger_id,filename,mime,digest,data) VALUES(?,?,?,?,?)',(cur.lastrowid,*file))
                result = dict(id=cur.lastrowid,balance_cents=balance+signed,warnings=warnings)
            elif re.fullmatch(r'/api/movements/\d+/reverse', path):
                self.roles(user, 'admin')
                reason = text_field(data,'reason',True,600)
                if len(reason) < 8:
                    raise Problem(400,'Uveďte konkrétny dôvod storna (aspoň 8 znakov).')
                original_id = int(path.split('/')[3])
                original = db.execute('SELECT * FROM ledger WHERE id=? AND cashbook_id=?',(original_id,cashbook_id)).fetchone()
                if not original:
                    raise Problem(404,'Pohyb neexistuje.')
                if original['category'] in ('opening','reversal'):
                    raise Problem(409,'Počiatočný stav ani storno sa takto nestornujú.','NOT_REVERSIBLE')
                if db.execute('SELECT 1 FROM ledger WHERE reversal_of=?',(original_id,)).fetchone():
                    raise Problem(409,'Tento pohyb už bol stornovaný.','ALREADY_REVERSED')
                signed = -original['amount_cents']
                if balance+signed < 0:
                    raise Problem(409,'Storno by vytvorilo záporný zostatok. Najprv vyriešte skutočný stav hotovosti.','INSUFFICIENT_FUNDS')
                cur = db.execute('''INSERT INTO ledger(amount_cents,category,reason,party,invoice_ref,document_scope,
                   document_ref,created_at,business_day,author_id,reversal_of,cashbook_id) VALUES(?,'reversal',?,?,?,?,?,?,?,?,?,?)''',
                   (signed,reason,original['party'],original['invoice_ref'],original['document_scope'],
                    original['document_ref'],now,day,user['id'],original_id,cashbook_id))
                result = dict(id=cur.lastrowid,reversal_of=original_id,balance_cents=balance+signed)
            else:
                raise Problem(404,'Činnosť neexistuje.')
            result['cashbook_id'] = cashbook_id
            db.execute('INSERT INTO requests VALUES(?,?,?,?)',(user['id'],key,fingerprint,json.dumps(result,ensure_ascii=False)))
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def csv_bytes(rows):
        output = io.StringIO(newline='')
        writer = csv.writer(output, delimiter=';')
        for row in rows:
            # Spreadsheet formula injection: quote every untrusted text cell.
            writer.writerow(["'"+str(v) if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) and not re.fullmatch(r'-?\d+\.\d{2}',v) else v for v in row])
        return ('\ufeff'+output.getvalue()).encode('utf-8')

    def export(self, db, month, cashbook_id=1):
        if not re.fullmatch(r'\d{4}-\d{2}', month):
            raise Problem(400,'Vyberte mesiac vo formáte RRRR-MM.')
        try:
            start = datetime.strptime(month+'-01','%Y-%m-%d').date()
        except ValueError:
            raise Problem(400,'Neplatný mesiac.')
        end = start.replace(year=start.year+1,month=1) if start.month==12 else start.replace(month=start.month+1)
        db.execute('BEGIN')
        try:
            cashbook = db.execute('SELECT b.name,c.name AS company_name FROM cashbooks b JOIN companies c ON c.id=b.company_id WHERE b.id=?',(cashbook_id,)).fetchone()
            rows = self.movement_rows(db,'AND l.business_day>=? AND l.business_day<?',(start.isoformat(),end.isoformat()),cashbook_id)
            opening = db.execute('SELECT COALESCE(SUM(amount_cents),0) FROM ledger WHERE business_day<? AND cashbook_id=?',(start.isoformat(),cashbook_id)).fetchone()[0]
            closing = opening+sum(r['amount_cents'] for r in rows)
            fmt = lambda c: f'{c//100}.{c%100:02d}' if c>=0 else '-'+f'{(-c)//100}.{(-c)%100:02d}'
            summary = [['KBM Pokladňa – testovací export',month],['Časové pásmo','Europe/Bratislava'],
                       ['Firma',cashbook['company_name']],['Pokladňa',cashbook['name']],['ID pokladne',cashbook_id],
                       ['Počiatočný stav EUR',fmt(opening)],['Konečný stav EUR',fmt(closing)],
                       ['Počet pohybov',len(rows)],['Vytvorené UTC',stamp()[0]],
                       ['Poznámka','Interná evidencia; bez účtovného importu. Príjem a výdaj sú skutočné presuny hotovosti.']]
            movements = [['ID','Čas UTC','Deň Bratislava','Typ','Suma EUR','Zostatok EUR','Dôvod','Protistrana','Faktúra',
                          'Zdroj dokladu','Hotovostný doklad','Pôvodný nákup','Autor','Storno pohybu','Stornované pohybom',
                          'Duplicity ID','Dôvod rozlíšenia','Prílohy']]
            archive = io.BytesIO()
            with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
                for row in reversed(rows):
                    names = []
                    for a in db.execute('SELECT * FROM attachments WHERE ledger_id=?',(row['id'],)):
                        safe = re.sub(r'[^A-Za-z0-9._-]','_',a['filename'])
                        name = f'doklady/{row["internal_id"]}/{a["id"]}-{safe}'
                        names.append(name)
                        z.writestr(name,a['data'])
                    movements.append([row['internal_id'],row['created_at'],row['business_day'],CATEGORIES[row['category']],
                         fmt(row['amount_cents']),fmt(row['balance_after']),row['reason'],row['party'],row['invoice_ref'],
                         row['document_scope'],row['document_ref'],row['receipt_date'],row['author'],row['reversal_of'] or '',
                         row['reversed_by'] or '',','.join(map(str,row['duplicate_ids'])),row['duplicate_reason'],' | '.join(names)])
                counts = [['Čas UTC','Deň Bratislava','Evidované EUR','Fyzicky EUR','Rozdiel EUR','K pohybu ID','Autor','Poznámka']]
                for row in db.execute('''SELECT c.*,u.display_name AS author FROM counts c JOIN users u ON u.id=c.author_id
                         WHERE c.business_day>=? AND c.business_day<? AND c.cashbook_id=? ORDER BY c.id''',(start.isoformat(),end.isoformat(),cashbook_id)):
                    counts.append([row['created_at'],row['business_day'],fmt(row['expected_cents']),fmt(row['actual_cents']),
                                   fmt(row['actual_cents']-row['expected_cents']),row['ledger_through'],row['author'],row['note']])
                z.writestr('suhrn.csv',self.csv_bytes(summary))
                z.writestr('pohyby.csv',self.csv_bytes(movements))
                z.writestr('prepocty.csv',self.csv_bytes(counts))
                z.writestr('CITAJTE.txt','Fiktívny testovací export. Pohyby sú nemenné; storno je samostatný opačný pohyb. '
                           'Dátum pôvodného nákupu nemení dátum výplaty z kasy. Číslo faktúry môže mať viac úhrad. '
                           'Prílohy sú iba pri priamo priložených pohyboch; pôvodná príloha storna je v období pôvodného pohybu. '
                           'Zostatky sa vzťahujú na deň zaúčtovania hotovostného pohybu v Bratislave.\n')
            return archive.getvalue()
        finally:
            db.rollback()

    def __call__(self, env, start_response):
        status, headers, body = 200, [], b''
        try:
            status, headers, body = self.handle(env)
        except Problem as exc:
            status, body = exc.status, json.dumps(exc.payload,ensure_ascii=False).encode()
            headers = [('Content-Type','application/json; charset=utf-8')]
        except Exception:
            traceback.print_exc()
            status, body = 500, json.dumps({'error':'Zápis sa nepodaril. Obnovte stav a skúste znovu s tým istým odoslaním.','code':'SERVER_ERROR'}).encode()
            headers = [('Content-Type','application/json; charset=utf-8')]
        from http import HTTPStatus
        headers += [('Content-Length',str(len(body))),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),
                    ('X-Frame-Options','DENY'),('Referrer-Policy','same-origin'),
                    ('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
        start_response(f'{status} {HTTPStatus(status).phrase}',headers)
        return [body]

    def handle(self, env):
        path, method = env.get('PATH_INFO','/'),env['REQUEST_METHOD']
        def json_result(value, headers=None):
            return 200,[('Content-Type','application/json; charset=utf-8')]+(headers or []),json.dumps(value,ensure_ascii=False).encode()
        if method == 'GET' and path in ('/','/app.js','/style.css','/companies.css'):
            filename = 'index.html' if path == '/' else path[1:]
            mime = {'index.html':'text/html','app.js':'text/javascript','style.css':'text/css','companies.css':'text/css'}[filename]
            return 200,[('Content-Type',mime+'; charset=utf-8')],(ROOT/'static'/filename).read_bytes()
        if not path.startswith('/api/'):
            raise Problem(404,'Stránka neexistuje.')
        # Consume bounded request bodies before rejecting a method or CSRF header.
        # Closing a Windows socket with unread input can reset the connection and
        # prevent the client from receiving the actual JSON error response.
        raw_body = b''
        if method != 'GET':
            try:
                length = int(env.get('CONTENT_LENGTH','0'))
            except ValueError:
                raise Problem(400,'Neplatná dĺžka odoslania.')
            if length < 0 or length > 12*1024*1024:
                raise Problem(413,'Odosielané dáta sú príliš veľké alebo prázdne.')
            raw_body = env['wsgi.input'].read(length)
        if method not in ('GET','POST'):
            raise Problem(405,'Záznamy sa nemenia ani nemažú.')
        data = None
        if method == 'POST':
            if env.get('HTTP_X_KBM_REQUEST') != '1' or not env.get('CONTENT_TYPE','').startswith('application/json'):
                raise Problem(403,'Nepovolený spôsob odoslania.','CSRF')
            try:
                if not raw_body:
                    raise Problem(413,'Odosielané dáta sú príliš veľké alebo prázdne.')
                data = json.loads(raw_body)
                if not isinstance(data,dict):
                    raise ValueError()
            except (ValueError,UnicodeError):
                raise Problem(400,'Neplatné odoslanie.')
        db = self.connect()
        try:
            if path == '/api/login' and method == 'POST':
                username = text_field(data,'username',True,80)
                password = text_field(data,'password',True,300)
                with self.login_lock:
                    record = self.failed.get(env.get('REMOTE_ADDR','')+norm(username),(0,0))
                    if record[0] >= 8 and time.time()-record[1] < 900:
                        raise Problem(429,'Priveľa pokusov. Skúste o 15 minút.')
                user = db.execute('SELECT * FROM users WHERE username=? AND active=1',(username,)).fetchone()
                # Compute a hash even for unknown accounts.
                valid = check_password(password,user['password'] if user else password_hash('invalid', '00'*16))
                if not user or not valid:
                    with self.login_lock:
                        old = record[0] if time.time()-record[1]<900 else 0
                        self.failed[env.get('REMOTE_ADDR','')+norm(username)] = (old+1,time.time())
                    raise Problem(401,'Nesprávne meno alebo heslo.','AUTH')
                with self.login_lock:
                    self.failed.pop(env.get('REMOTE_ADDR','')+norm(username),None)
                token, csrf = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
                db.execute('INSERT INTO sessions VALUES(?,?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),user['id'],csrf,time.time()+8*3600))
                secure = '; Secure' if os.getenv('KBM_SECURE_COOKIE')=='1' else ''
                return json_result(dict(user={k:user[k] for k in ('id','username','display_name','role')},csrf=csrf),
                                   [('Set-Cookie',f'kbm_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800{secure}')])
            user = self.user(env,db)
            if method == 'POST' and not hmac.compare_digest(env.get('HTTP_X_CSRF_TOKEN',''),user['csrf']):
                raise Problem(403,'Neplatný bezpečnostný token. Obnovte stránku.','CSRF')
            if path == '/api/me' and method == 'GET':
                return json_result(dict(user={k:v for k,v in user.items() if k!='csrf'},csrf=user['csrf']))
            if path == '/api/logout' and method == 'POST':
                db.execute('DELETE FROM sessions WHERE user_id=? AND csrf=?',(user['id'],user['csrf']))
                return json_result({'ok':True},[('Set-Cookie','kbm_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0')])
            query = parse_qs(env.get('QUERY_STRING',''))
            if path == '/api/access' and method == 'GET':
                return json_result(self.access(db,user))
            if path == '/api/admin' and method == 'GET':
                return json_result(self.admin_state(db,user))
            if path.startswith('/api/admin/'):
                if method == 'POST':
                    return json_result(self.mutate(db,user,path,data,env.get('HTTP_IDEMPOTENCY_KEY','')))
                raise Problem(404,'Činnosť neexistuje.')
            cashbook = self.selected_cashbook(db,user,env,query)
            cashbook_id = cashbook['id']
            if path == '/api/summary' and method == 'GET':
                return json_result(dict(self.summary(db,cashbook_id),cashbook=cashbook))
            if path == '/api/movements' and method == 'GET':
                # Snapshot keeps rows and attachment metadata consistent.
                db.execute('BEGIN')
                try:
                    rows = self.movement_rows(db,cashbook_id=cashbook_id)
                    month, kind, term = (query.get(k,[''])[0] for k in ('month','direction','q'))
                    if month:
                        rows = [r for r in rows if r['business_day'].startswith(month)]
                    if kind in ('in','out'):
                        rows = [r for r in rows if (r['amount_cents']>=0)==(kind=='in')]
                    if term:
                        rows = [r for r in rows if norm(term) in norm(' '.join(str(r[k]) for k in
                                ('internal_id','reason','party','invoice_ref','document_ref','document_scope','author')))]
                    for r in rows:
                        for a in r['attachments']:
                            a['can_read'] = user['role'] in ('admin','accountant') or r['author_id']==user['id']
                    return json_result({'movements':rows})
                finally:
                    db.rollback()
            if path == '/api/counts' and method == 'GET':
                rows = db.execute('''SELECT c.*,u.display_name AS author FROM counts c JOIN users u ON u.id=c.author_id
                  WHERE c.cashbook_id=? ORDER BY c.id DESC''',(cashbook_id,)).fetchall()
                return json_result({'counts':[dict(r) for r in rows]})
            if re.fullmatch(r'/api/attachments/\d+',path) and method == 'GET':
                item = db.execute('''SELECT a.*,l.author_id FROM attachments a JOIN ledger l ON l.id=a.ledger_id
                  WHERE a.id=? AND l.cashbook_id=?''', (int(path.split('/')[-1]),cashbook_id)).fetchone()
                if not item:
                    raise Problem(404,'Príloha neexistuje.')
                if user['role']=='writer' and item['author_id']!=user['id']:
                    raise Problem(403,'Zapisovateľ môže stiahnuť iba vlastné prílohy.','FORBIDDEN')
                ext = Path(item['filename']).suffix.lower()
                return 200,[('Content-Type',item['mime']),('Content-Disposition',f'attachment; filename="doklad-{item["id"]}{ext}"')],bytes(item['data'])
            if path == '/api/export' and method == 'GET':
                self.roles(user,'admin','accountant')
                month = query.get('month',[''])[0]
                result = self.export(db,month,cashbook_id)
                return 200,[('Content-Type','application/zip'),('Content-Disposition',f'attachment; filename="KBM-pokladna-{cashbook_id}-{month}.zip"')],result
            if method == 'POST':
                return json_result(self.mutate(db,user,path,data,env.get('HTTP_IDEMPOTENCY_KEY',''),cashbook_id))
            raise Problem(404,'Činnosť neexistuje.')
        finally:
            db.close()


class ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def serve(app, host='127.0.0.1', port=8000):
    return make_server(host,port,app,server_class=ThreadedServer,handler_class=QuietHandler)


def main():
    parser = argparse.ArgumentParser(description='KBM Pokladňa — lokálna testovacia aplikácia')
    parser.add_argument('command',choices=['init-demo','serve','backup'])
    parser.add_argument('--db',default=str(ROOT/'data'/'pokladna.sqlite3'))
    parser.add_argument('--sample',action='store_true',help='Pridať fiktívny scenár 500+180−35 a prepočet 640.')
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',type=int,default=int(os.getenv('PORT','8000')))
    parser.add_argument('--output',help='Cieľ zálohy SQLite.')
    args = parser.parse_args()
    app = Cashbook(args.db)
    if args.command=='init-demo':
        app.initialize()
        with closing(app.connect()) as db:
            if db.execute('SELECT 1 FROM users LIMIT 1').fetchone():
                raise SystemExit('Databáza už obsahuje účty. Inicializácia nič nezmenila.')
        for username,name,role in [('spravca','Testovací správca','admin'),('zapisovatel','Testovací kolega','writer'),('uctovnictvo','Testovné účtovníctvo','accountant')]:
            app.create_user(username,name,role,'Demo-KBM-2026!')
        if args.sample:
            with closing(app.connect()) as db:
                user = dict(id=1,role='admin')
                app.mutate(db,user,'/api/opening',dict(amount_cents=50000,confirmed=True,reason='TEST: zásuvka A, fyzický úvodný stav'),secrets.token_hex(16))
                app.mutate(db,user,'/api/movements',dict(amount_cents=18000,direction='in',category='invoice',reason='TEST: úhrada faktúry',party='Fiktívny zákazník A',invoice_ref='TEST-F-2026-001',document_scope='TEST firma / pokladňa A / 2026 / P',document_ref='TEST-P-001'),secrets.token_hex(16))
                app.mutate(db,user,'/api/movements',dict(amount_cents=3500,direction='out',category='refund',reason='TEST: náhrada kancelárskeho nákupu',party='Fiktívny kolega B',document_scope='TEST obchod / 2026 / B',document_ref='TEST-B-035'),secrets.token_hex(16))
                app.mutate(db,user,'/api/counts',dict(actual_cents=64000,ledger_through=3,note='TEST: rozdiel ponechaný na preverenie'),secrets.token_hex(16))
        print('Vytvorená lokálna TESTOVACIA kasa. Účty a pokyny sú v README.md.')
    elif args.command=='backup':
        if not args.output or not Path(args.db).is_file():
            raise SystemExit('Zadajte existujúcu databázu a --output NOVY_SUBOR.')
        if Path(args.output).exists():
            raise SystemExit('Cieľ už existuje; záloha ho neprepíše.')
        with closing(app.connect()) as source, closing(sqlite3.connect(args.output)) as dest:
            source.backup(dest)
        os.chmod(args.output,0o600)
        print('Záloha vytvorená.')
    else:
        if not Path(args.db).is_file():
            raise SystemExit('Najprv spustite python app.py init-demo [--sample].')
        app.initialize()
        server = serve(app,args.host,args.port)
        print(f'KBM Pokladňa TEST: http://{args.host}:{server.server_port}',flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__=='__main__':
    main()
