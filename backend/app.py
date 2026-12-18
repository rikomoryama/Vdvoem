import hashlib
import hmac
import json
import os
import base64
import binascii
import psycopg
from psycopg.types.json import Jsonb
import threading
import time
import secrets
from http.cookies import SimpleCookie, CookieError
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl
from urllib.request import Request, urlopen

TOKEN = os.environ['BOT_TOKEN']
URL = (os.environ.get('APP_URL') or os.environ['RENDER_EXTERNAL_URL']).rstrip('/') + '/'
MEMBERS = tuple(int(value) for value in os.environ['TELEGRAM_USER_IDS'].split(','))
OWNER_ID = MEMBERS[0]
if len(MEMBERS) != 2 or len(set(MEMBERS)) != 2 or not URL.startswith('https://'):
    raise ValueError('Configure two Telegram IDs and an HTTPS APP_URL')
SECRET = hmac.digest(b'WebAppData', TOKEN.encode(), 'sha256')
ROOT = Path(__file__).resolve().parent
DB = os.environ['DATABASE_URL']
THEMES = ('orange', 'gray', 'white', 'black')

@contextmanager
def database():
    db = psycopg.connect(DB, connect_timeout=10)
    try:
        with db:
            yield db
    finally:
        db.close()

def telegram(method, **fields):
    request = Request(f'https://api.telegram.org/bot{TOKEN}/{method}',
                      json.dumps(fields).encode(), {'Content-Type': 'application/json'})
    with urlopen(request, timeout=35) as response:
        return json.load(response)['result']

def authenticated_member(raw):
    try:
        fields = dict(parse_qsl(raw, strict_parsing=True))
        signature = fields.pop('hash')
        check = '\n'.join(f'{k}={v}' for k, v in sorted(fields.items()))
        member = json.loads(fields['user'])['id']
        if (hmac.compare_digest(signature, hmac.new(SECRET, check.encode(), hashlib.sha256).hexdigest())
                and -60 < time.time() - int(fields['auth_date']) < 86400
                and type(member) is int and member > 0 and member in MEMBERS):
            return member
    except (ValueError, TypeError, KeyError):
        pass
    return None

def latest_theme(db):
    changes, legacy = db.execute("""SELECT to_regclass('vdvoem_private.theme_changes'),
                                           to_regclass('vdvoem_private.appearance')""").fetchone()
    if changes:
        latest = db.execute("""SELECT revision, new_theme FROM vdvoem_private.theme_changes
                               ORDER BY revision DESC LIMIT 1""").fetchone()
        if latest:
            return latest
    if legacy:
        row = db.execute('SELECT theme FROM vdvoem_private.appearance WHERE singleton').fetchone()
        if row:
            return 0, row[0]
    return 0, 'orange'

def appearance(db, member, after_revision):
    revision, theme = latest_theme(db)
    events = []
    if after_revision is not None and after_revision < revision:
        # Bound both reads to the same revision if the owner changes theme mid-request.
        rows = db.execute("""SELECT revision, old_theme, new_theme FROM vdvoem_private.theme_changes
                             WHERE revision > %s AND revision <= %s ORDER BY revision""",
                          (after_revision, revision))
        events = [{'revision': number, 'from': old, 'to': new} for number, old, new in rows]
    return dict(theme=theme, canSetTheme=member == OWNER_ID, themeRevision=revision, themeEvents=events)

def relationship_start(db):
    if not db.execute("SELECT to_regclass('vdvoem_private.relationship')").fetchone()[0]:
        return None
    row = db.execute("SELECT started_on FROM vdvoem_private.relationship WHERE singleton").fetchone()
    return row[0].isoformat() if row else None

def set_relationship_start(db, value):
    started = date.fromisoformat(value)
    if started.isoformat() != value:
        raise ValueError('Use an ISO calendar date')
    db.execute("SELECT pg_advisory_xact_lock(hashtext('vdvoem.appearance'))")
    db.execute('CREATE SCHEMA IF NOT EXISTS vdvoem_private')
    db.execute("""CREATE TABLE IF NOT EXISTS vdvoem_private.relationship (
        singleton boolean PRIMARY KEY CHECK (singleton),
        started_on date NOT NULL
    )""")
    db.execute("""INSERT INTO vdvoem_private.relationship VALUES (true, %s)
                  ON CONFLICT (singleton) DO UPDATE SET started_on=excluded.started_on""", (started,))

def store_theme(db, theme):
    if theme not in THEMES:
        raise ValueError('Invalid theme')
    # Serialize both first-time setup and the choice of the next revision.
    db.execute("SELECT pg_advisory_xact_lock(hashtext('vdvoem.appearance'))")
    revision, old_theme = latest_theme(db)
    if old_theme == theme:
        return
    if revision == 0:
        db.execute('CREATE SCHEMA IF NOT EXISTS vdvoem_private')
        db.execute("""CREATE TABLE IF NOT EXISTS vdvoem_private.theme_changes (
            revision bigint PRIMARY KEY,
            old_theme text NOT NULL,
            new_theme text NOT NULL
        )""")
    db.execute("""INSERT INTO vdvoem_private.theme_changes (revision, old_theme, new_theme)
                  VALUES (%s, %s, %s)""", (revision + 1, old_theme, theme))

def validate_memory(item):
    if 'memoryFormat' not in item and 'messages' not in item:
        return
    if item.get('group') != 'memory' or item.get('memoryFormat') not in ('photo', 'chat'):
        raise ValueError('Invalid memory format')
    if item['memoryFormat'] == 'photo':
        if 'messages' in item:
            raise ValueError('Unexpected transcript')
        return
    messages = item.get('messages')
    if not isinstance(messages, list) or not 1 <= len(messages) <= 100:
        raise ValueError('Invalid transcript length')
    transcript = []
    for message in messages:
        if not isinstance(message, dict) or message.get('sender') not in ('owner', 'partner'):
            raise ValueError('Invalid sender')
        text = message.get('text')
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000:
            raise ValueError('Invalid message')
        transcript.append({'sender': message['sender'], 'text': text.strip()})
    item['messages'] = transcript


def digest(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()

def issue_link(member):
    code = secrets.token_hex(8)
    with database() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext('vdvoem.devices'))")
        db.execute("CREATE SCHEMA IF NOT EXISTS vdvoem_private")
        db.execute("""CREATE TABLE IF NOT EXISTS vdvoem_private.devices (
            hash text PRIMARY KEY, member bigint NOT NULL, kind text NOT NULL, expires timestamptz NOT NULL)""")
        db.execute("DELETE FROM vdvoem_private.devices WHERE expires <= now() OR (member=%s AND kind='code')", (member,))
        db.execute("INSERT INTO vdvoem_private.devices VALUES (%s,%s,'code',now()+interval '5 minutes')", (digest(code),member))
    return code

def device_member(value, exchange=False):
    if len(value) != (16 if exchange else 64) or any(c not in '0123456789abcdef' for c in value):
        return None
    with database() as db:
        if not db.execute("SELECT to_regclass('vdvoem_private.devices')").fetchone()[0]:
            return None
        if exchange:
            row = db.execute("DELETE FROM vdvoem_private.devices WHERE hash=%s AND kind='code' AND expires>now() RETURNING member", (digest(value),)).fetchone()
        else:
            row = db.execute("SELECT member FROM vdvoem_private.devices WHERE hash=%s AND kind='session' AND expires>now()", (digest(value),)).fetchone()
        if not row or row[0] not in MEMBERS:
            return None
        if exchange:
            token = secrets.token_hex(32)
            db.execute("INSERT INTO vdvoem_private.devices VALUES (%s,%s,'session',now()+interval '90 days')", (digest(token),row[0]))
            return row[0], token
        return row[0]

class App(BaseHTTPRequestHandler):
    def respond(self, status, content, mime='application/json', cookie=None):
        self.send_response(status)
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.send_header('Content-Type', mime)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if self.path == '/':
            self.respond(200, (ROOT / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        else:
            self.respond(404, b'{}')

    def do_POST(self):
        member = authenticated_member(self.headers.get('X-Telegram-Init', ''))
        android = self.headers.get('X-Vdvoem-Android') == '1'
        if self.path != '/api' or (not android and member is None):
            self.respond(403, b'{}')
            return
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size <= 3_000_000:
                raise ValueError()
            action = json.loads(self.rfile.read(size))
            operation = action['op']
            if android:
                if operation == 'linkAndroid':
                    linked = device_member(str(action.get('code','')), exchange=True)
                    if not linked:
                        self.respond(403,b'{}')
                        return
                    uid, token = linked
                    secure = '; Secure' if os.environ.get('SECURE_COOKIES', '1') != '0' else ''
                    cookie_name = '__Host-vdvoem' if secure else 'vdvoem'
                    self.respond(200,json.dumps({'member':uid}).encode(),cookie=f'{cookie_name}={token}; Path=/; Max-Age=7776000{secure}; HttpOnly; SameSite=Lax')
                    return
                cookies = SimpleCookie()
                cookies.load(self.headers.get('Cookie',''))
                session = cookies.get('__Host-vdvoem') or cookies.get('vdvoem')
                member = device_member(session.value) if session else None
                standalone = os.environ.get('STANDALONE', '1') == '1'
                if member is None and android and standalone:
                    member = OWNER_ID
                if member is None or operation == 'androidCode':
                    self.respond(403,b'{}')
                    return
            elif operation == 'androidCode':
                self.respond(200,json.dumps({'code':issue_link(member)}).encode())
                return
            if operation == 'figurines':
                self.respond(200, (ROOT / 'figurines.webp').read_bytes(), 'image/webp')
                return
            if operation in ('setTheme', 'setRelationshipStart') and member != OWNER_ID:
                self.respond(403, b'{}')
                return
            after_revision = action.get('afterThemeRevision')
            if after_revision is not None and (type(after_revision) is not int or after_revision < 0):
                raise ValueError('Invalid theme revision')
            with database() as db:
                db.execute('''CREATE TABLE IF NOT EXISTS vdvoem_items (
                    id text PRIMARY KEY,
                    body jsonb NOT NULL,
                    photo bytea,
                    created_at timestamptz NOT NULL DEFAULT now()
                )''')
                if operation == 'setTheme':
                    store_theme(db, action['theme'])
                elif operation == 'setRelationshipStart':
                    set_relationship_start(db, action['date'])
                elif operation == 'put':
                    item = action['item']
                    photo = item.pop('photo', None)
                    if not isinstance(item['title'], str) or not 0 < len(item['title']) <= 160:
                        raise ValueError()
                    validate_memory(item)
                    db.execute(
                        """INSERT INTO vdvoem_items (id, body) VALUES (%s, %s)
                           ON CONFLICT (id) DO UPDATE SET body=CASE WHEN excluded.body->>'group'='memory'
                               THEN vdvoem_items.body || excluded.body ELSE excluded.body END""",
                        (item['id'], Jsonb(item)),
                    )
                    if photo is not None:
                        raw = base64.b64decode(photo, validate=True)
                        if item['group'] != 'memory' or len(raw) > 2_000_000 or not raw.startswith(bytes.fromhex('ffd8ff')):
                            raise ValueError()
                        db.execute('UPDATE vdvoem_items SET photo=%s WHERE id=%s', (raw, item['id']))
                    if action.get('removePhoto'):
                        db.execute('UPDATE vdvoem_items SET photo=NULL WHERE id=%s', (item['id'],))
                elif operation == 'delete':
                    db.execute('DELETE FROM vdvoem_items WHERE id=%s', (action['id'],))
                elif operation == 'done':
                    db.execute("UPDATE vdvoem_items SET body=jsonb_set(body, '{done}', %s) WHERE id=%s",
                               (Jsonb(bool(action['done'])), action['id']))
                elif operation == 'photo':
                    row = db.execute('SELECT photo FROM vdvoem_items WHERE id=%s', (action['id'],)).fetchone()
                    if row and row[0]:
                        self.respond(200, row[0], 'image/jpeg')
                    else:
                        self.respond(404, b'{}')
                    return
                elif operation not in ('list', 'appearance'):
                    raise ValueError()
                if operation == 'appearance':
                    result = appearance(db, member, after_revision)
                else:
                    rows = [dict(body, hasPhoto=has_photo) for body, has_photo in
                            db.execute('SELECT body, photo IS NOT NULL FROM vdvoem_items ORDER BY created_at, id')]
                    result = (dict(items=rows, relationshipStart=relationship_start(db), **appearance(db, member, after_revision))
                              if action.get('withAppearance') else rows)
            self.respond(200, json.dumps(result).encode())
        except (ValueError, KeyError, TypeError, binascii.Error, CookieError):
            self.respond(400, b'{}')
        except psycopg.Error:
            self.respond(503, b'{}')

def bot():
    offset = 0
    while True:
        try:
            updates = telegram('getUpdates', offset=offset, timeout=25, allowed_updates=['message'])
            for update in updates:
                message = update.get('message', {})
                text = message.get('text', '').split()
                member = message.get('chat', {}).get('id')
                if text and text[0] == '/start':
                    if member in MEMBERS:
                        telegram('sendMessage', chat_id=member, text='Откройте «Вдвоём».',
                                 reply_markup={'inline_keyboard': [[{'text': 'Открыть «Вдвоём»', 'web_app': {'url': URL}}]]})
                    elif message.get('chat', {}).get('type') == 'private':
                        telegram('sendMessage', chat_id=member, text=f'Ваш Telegram ID: {member}')
                offset = update['update_id'] + 1
        except Exception:
            print('Bot polling failed; will retry.', flush=True)
            time.sleep(5)

if __name__ == '__main__':
    threading.Thread(target=bot, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), App).serve_forever()
