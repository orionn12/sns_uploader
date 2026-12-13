from __future__ import annotations

import contextlib
import ctypes
from ctypes import wintypes
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent
PLATFORMS = ('x', 'tiktok', 'youtube', 'instagram', 'reddit')
# 設計書 4-3 (12/9): X, TikTok, Instagram and Reddit are prepared for the user, who presses the post button.
# YouTube uses the official API. The Instagram API route is not used (12/9 decision).
MANUAL_PLATFORMS = ('x', 'tiktok', 'instagram', 'reddit')
PORTRAIT_PLATFORMS = ('tiktok', 'youtube', 'instagram')


class Stop(Exception):
    pass


def now():
    return datetime.now(timezone.utc).timestamp()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def content_key(payload):
    fields = ('platform', 'account', 'text', 'title', 'subreddit', 'privacy', 'made_for_kids', 'synthetic', 'asset_sha256')
    value = {k: payload[k] for k in fields if k in payload}
    if value.get('platform') in MANUAL_PLATFORMS:
        value['account'] = value['account'].lstrip('@').lower()
    if 'subreddit' in value:
        value['subreddit'] = value['subreddit'].lower()
    value['text'] = value['text'].replace('\r\n', '\n').strip()
    if 'title' in value:
        value['title'] = value['title'].strip()
    return hashlib.sha256(json_bytes(value)).hexdigest()


def sha256(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def data_dir():
    if os.name != 'nt':
        raise Stop('Windows is required for the protected local store.')
    p = Path(os.environ['LOCALAPPDATA']) / 'sns_uploader'
    p.mkdir(exist_ok=True)
    return p


@contextlib.contextmanager
def lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open('a+b')
    try:
        f.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise Stop('Another operation is running.') from None
        else:
            import fcntl
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Stop('Another operation is running.') from None
        yield
    finally:
        f.close()


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.pending-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class Vault:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / 'secrets.dpapi'

    @staticmethod
    def crypt(content, decrypt=False):
        if os.name != 'nt':
            raise Stop('DPAPI is only available on Windows.')

        class Blob(ctypes.Structure):
            _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]

        buf = ctypes.create_string_buffer(content)
        source = Blob(len(content), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        target = Blob()
        crypt = ctypes.WinDLL('crypt32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
        fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        fn.restype = wintypes.BOOL
        if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
            raise Stop('Protected storage could not be accessed.')
        try:
            return ctypes.string_at(target.pbData, target.cbData)
        finally:
            kernel.LocalFree(target.pbData)

    def read(self):
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.crypt(self.path.read_bytes(), decrypt=True))
        except (ValueError, OSError):
            raise Stop('Protected configuration is unreadable.') from None

    def put(self, key, value):
        with lock(self.path.with_suffix('.lock')):
            state = self.read()
            state[key] = value
            atomic_write(self.path, self.crypt(json_bytes(state)))


class Store:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / 'jobs.sqlite'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, content_key TEXT UNIQUE NOT NULL,
                payload TEXT NOT NULL, status TEXT NOT NULL, approval TEXT,
                remote_id TEXT, public_url TEXT, detail TEXT, updated REAL NOT NULL)''')
            db.execute('CREATE TABLE IF NOT EXISTS token_health (provider TEXT PRIMARY KEY, status TEXT NOT NULL, expires REAL, updated REAL NOT NULL)')

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    def create(self, payload):
        fingerprint = hashlib.sha256(json_bytes(payload)).hexdigest()
        jid = uuid.uuid4().hex
        try:
            with self.connect() as db:
                db.execute('INSERT INTO jobs(id,fingerprint,content_key,payload,status,updated) VALUES(?,?,?,?,?,?)',
                           (jid, fingerprint, content_key(payload), json_bytes(payload).decode(), 'draft', now()))
        except sqlite3.IntegrityError:
            raise Stop('This exact post intent already exists; inspect its status.') from None
        return jid

    def get(self, jid):
        with self.connect() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not row:
            raise Stop('Unknown job ID.')
        result = dict(row)
        result['payload'] = json.loads(result['payload'])
        result['approval'] = json.loads(result['approval']) if result['approval'] else None
        return result

    def approve(self, jid, reference, expires, rights):
        job = self.get(jid)
        if not reference.strip() or expires <= now() or not rights:
            raise Stop('A current instruction reference, future expiry and rights confirmation are required.')
        if job['status'] not in ('draft', 'approved', 'blocked'):
            raise Stop('This job cannot be approved again; inspect the existing result.')
        approval = dict(reference=reference, expires=expires, fingerprint=job['fingerprint'], rights=True)
        with self.connect() as db:
            n = db.execute("UPDATE jobs SET approval=?,status='approved',detail=NULL,updated=? WHERE id=? AND status IN ('draft','approved','blocked')",
                           (json_bytes(approval).decode(), now(), jid)).rowcount
            if n != 1:
                raise Stop('Job changed concurrently.')

    def claim(self, jid):
        with self.connect() as db:
            n = db.execute("UPDATE jobs SET status='claimed',updated=? WHERE id=? AND status='approved'", (now(), jid)).rowcount
            if n != 1:
                raise Stop('Job already started, not approved, or requires reconciliation.')

    def update(self, jid, status, *, remote_id=None, public_url=None, detail=None):
        with self.connect() as db:
            db.execute('UPDATE jobs SET status=?,remote_id=COALESCE(?,remote_id),public_url=COALESCE(?,public_url),detail=?,updated=? WHERE id=?',
                       (status, remote_id, public_url, detail, now(), jid))

    def list(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT id,status,public_url,detail,updated FROM jobs ORDER BY updated DESC')]

    def record_health(self, provider, status, expires=None):
        with self.connect() as db:
            db.execute('INSERT INTO token_health(provider,status,expires,updated) VALUES(?,?,?,?) ON CONFLICT(provider) DO UPDATE SET status=excluded.status,expires=excluded.expires,updated=excluded.updated', (provider, status, expires, now()))

    def health(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT provider,status,expires,updated FROM token_health ORDER BY provider')]

    def cancel(self, jid, confirmed):
        if not confirmed:
            raise Stop('Confirm that no post was sent before cancelling.')
        with lock(self.path.parent / (jid + '-operation.lock')):
            with self.connect() as db:
                changed = db.execute("UPDATE jobs SET status='cancelled',detail='local_only_no_remote_deletion',updated=? WHERE id=? AND status IN ('draft','approved','blocked','prepared','notified','awaiting_user_action')", (now(), jid)).rowcount
                if changed != 1:
                    raise Stop('Job is active, sent, uncertain, or cannot be cancelled.')


def require_fields(value, fields):
    if any(k not in value or value[k] is None or value[k] == '' for k in fields):
        raise Stop('Required fields are missing: ' + ', '.join(fields))


def inspect_asset(path, platform, *, probe=True):
    p = Path(path)
    if not p.is_absolute() or not p.is_file() or p.is_symlink() or p.stat().st_size == 0:
        raise Stop('An existing, nonempty, absolute asset path is required.')
    if p.suffix.lower() != '.mp4':
        raise Stop('This release accepts MP4 videos only.')
    result = dict(asset=str(p.resolve()), asset_sha256=sha256(p), asset_bytes=p.stat().st_size)
    if probe:
        executable = shutil.which('ffprobe')
        if not executable and os.name == 'nt':
            portable = data_dir() / 'tools/ffprobe.exe'
            executable = str(portable) if portable.is_file() else None
        if not executable:
            raise Stop('ffprobe is required for media validation.')
        proc = subprocess.run([executable, '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', str(p)],
                              capture_output=True, timeout=60, creationflags=0x08000000 if os.name == 'nt' else 0)
        if proc.returncode:
            raise Stop('Media probing failed.')
        try:
            media = json.loads(proc.stdout)
            videos = [s for s in media['streams'] if s['codec_type'] == 'video']
            audio = [s for s in media['streams'] if s['codec_type'] == 'audio']
            v = videos[0]
            duration = float(media['format']['duration'])
            if duration <= 0 or v['codec_name'] != 'h264' or any(a['codec_name'] != 'aac' for a in audio):
                raise ValueError()
            if platform in PORTRAIT_PLATFORMS and (v['width'] > v['height'] or duration > 180):
                raise ValueError()
            result['media'] = dict(duration=duration, width=v['width'], height=v['height'], video='h264', audio=bool(audio))
        except (ValueError, KeyError, IndexError, TypeError):
            raise Stop('Video must be H.264/AAC; short/reel media must be portrait or square and within 180 seconds.') from None
    return result


# Every display language of YouTube (i18nLanguages, 2026-12-13). Regional versions do not fall back
# to the base language: without en-GB, a viewer using British English gets the Japanese text.
YOUTUBE_LANGUAGES = tuple('''af am ar as az be bg bn bs ca cs da de el en en-GB en-IN es es-419 es-US et eu fa fi fil
fr fr-CA gl gu hi hr hu hy id is it iw ja ka kk km kn ko ky lo lt lv mk ml mn mr ms my ne nl no or pa pl pt pt-PT ro ru
si sk sl sq sr sr-Latn sv sw ta te th tr uk ur uz vi zh-CN zh-HK zh-TW zu'''.split())


def inspect_localizations(path):
    """Title and description for every YouTube language except Japanese, the original (設計書 3-2)."""
    p = Path(path)
    if not p.is_absolute() or not p.is_file():
        raise Stop('The translations must be an existing JSON file with an absolute path.')
    try:
        value = json.loads(p.read_text(encoding='utf-8'))
    except ValueError:
        raise Stop('The translations file is not valid JSON.') from None
    check_localizations(value)
    return value


def check_localizations(value):
    if not isinstance(value, dict) or set(value) != set(YOUTUBE_LANGUAGES) - {'ja'}:
        found = set(value) if isinstance(value, dict) else set()
        raise Stop('Translations must cover every YouTube language. Different: ' + ', '.join(sorted(found ^ (set(YOUTUBE_LANGUAGES) - {'ja'}))))
    for code, item in value.items():
        if not isinstance(item, dict) or set(item) != {'title', 'description'} or not all(isinstance(v, str) and v.strip() for v in item.values()):
            raise Stop('Each translation needs a title and a description: ' + code)
        if len(item['title']) > 100 or len(item['description'].encode('utf-8')) > 5000 or any(c in item['title'] + item['description'] for c in '<>'):
            raise Stop('Translation is outside the YouTube limits: ' + code)


def bilingual_caption(text, localizations):
    """TikTok and Instagram keep one caption per post and have no text per language (checked 2026-12-13),
    so English follows the Japanese text (user decision). Links are left out: captions do not make them clickable."""
    english = localizations['en']
    parts = [p for p in english['description'].split('\n\n') if 'http' not in p and not p.startswith('#')]
    body, _, tags = text.rstrip().rpartition('\n')
    if not tags.startswith('#'):
        body, tags = text.rstrip(), ''
    return '\n\n'.join(p for p in (body.rstrip(), english['title'] + '\n' + '\n'.join(parts), tags) if p)


COVER_PLATFORMS = ('tiktok', 'youtube', 'instagram')


def inspect_cover(path):
    """The cover (thumbnail) picture is approved together with the video (設計書 9.4-8)."""
    p = Path(path)
    if not p.is_absolute() or not p.is_file() or p.is_symlink() or p.suffix.lower() != '.jpg':
        raise Stop('The cover must be an existing .jpg with an absolute path.')
    with p.open('rb') as f:
        if f.read(3) != b'\xff\xd8\xff' or p.stat().st_size > 2 * 1024 * 1024:
            raise Stop('The cover must be a JPEG picture up to 2 MB.')
    return dict(cover=str(p.resolve()), cover_sha256=sha256(p))


def validate_payload(p):
    require_fields(p, ('platform', 'account', 'text', 'asset', 'asset_sha256', 'asset_bytes'))
    if p['platform'] not in PLATFORMS or not re.fullmatch(r'[@\w.\-]{1,100}', p['account'], re.ASCII):
        raise Stop('Invalid platform or account ID.')
    if ('cover' in p) != ('cover_sha256' in p) or ('cover' in p and p['platform'] not in COVER_PLATFORMS):
        raise Stop('A cover picture is only used for TikTok, YouTube and Instagram.')
    if 'localizations' in p:
        if p['platform'] != 'youtube':
            raise Stop('Only YouTube accepts separate translations.')
        check_localizations(p['localizations'])
    if '\x00' in p['text']:
        raise Stop('Text contains an invalid control character.')
    if p['platform'] == 'x':
        # Deliberately conservative: final official composer counter is required.
        replaced = re.sub(r'https?://\S+', 'a' * 23, p['text'])
        weight = sum(1 if ord(c) <= 0x10ff or 0x2000 <= ord(c) <= 0x200d or 0x2010 <= ord(c) <= 0x201f or 0x2032 <= ord(c) <= 0x2037 else 2 for c in replaced)
        if weight > 280:
            raise Stop('X text exceeds the conservative 280-unit limit.')
    if p['platform'] == 'tiktok' and len(p['text']) > 2200:
        raise Stop('Caption exceeds the supported limit.')
    if p['platform'] == 'youtube':
        require_fields(p, ('title', 'privacy', 'made_for_kids', 'synthetic'))
        if p['privacy'] not in ('private', 'unlisted', 'public') or type(p['made_for_kids']) is not bool or type(p['synthetic']) is not bool:
            raise Stop('YouTube privacy and disclosures must be explicit.')
        if len(p['title']) > 100 or len(p['text'].encode('utf-8')) > 5000 or any(c in p['title'] + p['text'] for c in '<>'):
            raise Stop('YouTube text is outside supported limits.')
    if p['platform'] == 'instagram' and len(p['text']) > 2200:
        raise Stop('Instagram caption exceeds the supported limit.')
    if p['platform'] == 'reddit':
        require_fields(p, ('title', 'subreddit'))
        if not re.fullmatch(r'[A-Za-z0-9_]{2,21}', p['subreddit'], re.ASCII):
            raise Stop('Invalid subreddit name.')
        if not 1 <= len(p['title']) <= 300 or '\n' in p['title'] or '\r' in p['title'] or len(p['text']) > 40000:
            raise Stop('Reddit title/body is outside supported limits.')
    if p.get('media_url'):
        url = urllib.parse.urlsplit(p['media_url'])
        if url.scheme != 'https' or url.query or url.fragment or url.username or url.password or url.port not in (None, 443):
            raise Stop('Use an approved public media URL without credentials, query or fragment.')


def validate_job(job, *, probe=True, require_approval=True):
    p = job['payload']
    validate_payload(p)
    if hashlib.sha256(json_bytes(p)).hexdigest() != job['fingerprint']:
        raise Stop('Stored post intent changed.')
    if require_approval:
        a = job['approval']
        if not a or a['expires'] <= now() or a['fingerprint'] != job['fingerprint'] or not a['rights']:
            raise Stop('This exact post intent has no valid authorization.')
    actual = inspect_asset(p['asset'], p['platform'], probe=probe)
    if actual['asset_sha256'] != p['asset_sha256'] or actual['asset_bytes'] != p['asset_bytes']:
        raise Stop('Asset changed after draft/authorization.')
    if p.get('cover') and inspect_cover(p['cover'])['cover_sha256'] != p['cover_sha256']:
        raise Stop('Cover picture changed after draft/authorization.')
    return p


def chrome(url):
    candidates = [Path(os.environ.get('PROGRAMFILES', 'C:/Program Files')) / 'Google/Chrome/Application/chrome.exe',
                  Path(os.environ.get('PROGRAMFILES(X86)', 'C:/Program Files (x86)')) / 'Google/Chrome/Application/chrome.exe',
                  Path(os.environ.get('LOCALAPPDATA', '.')) / 'Google/Chrome/Application/chrome.exe']
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        raise Stop('Google Chrome was not found.')
    subprocess.Popen([str(exe), '--new-window', url], creationflags=0x08000000)


def clipboard(text):
    if os.name != 'nt':
        raise Stop('Windows clipboard is required.')
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                    '[Console]::InputEncoding = [Text.UTF8Encoding]::new($false); $inputText = [Console]::In.ReadToEnd(); Set-Clipboard -Value $inputText'],
                   input=text.encode('utf-8'), check=True, capture_output=True,
                   env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}, creationflags=0x08000000)


API_ERROR_CODES = frozenset({
    'PERMISSION_DENIED', 'UNAUTHENTICATED', 'RESOURCE_EXHAUSTED', 'INVALID_ARGUMENT',
    'NOT_FOUND', 'FAILED_PRECONDITION', 'UNAVAILABLE', 'INTERNAL',
    'accessNotConfigured', 'insufficientPermissions', 'forbidden', 'quotaExceeded',
    'dailyLimitExceeded', 'rateLimitExceeded', 'userRateLimitExceeded',
    'uploadLimitExceeded', 'videoNotFound', 'channelNotFound', 'invalidVideoMetadata',
    'invalidPrivacySetting', 'invalid_grant', 'invalid_client', 'invalid_request',
    'unauthorized_client', 'access_denied', 'unsupported_grant_type', 'invalid_scope',
})


def error_reason(e):
    """Machine-readable error codes from an API error body (e.g. insufficientPermissions), nothing else."""
    try:
        body = json.loads(e.read(65536) or b'{}')
    except Exception:
        return ''
    err = body.get('error') if isinstance(body, dict) else None
    found = []
    if isinstance(err, str):
        found.append(err)
    elif isinstance(err, dict):
        found.append(err.get('status'))
        for item in err.get('errors') or []:
            if isinstance(item, dict):
                found.append(item.get('reason'))
    codes = list(dict.fromkeys(c for c in found if isinstance(c, str) and c in API_ERROR_CODES))
    return f' ({", ".join(codes[:3])})' if codes else ''


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTP:
    def __init__(self):
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, url, *, data=None, headers=None, form=None, body=None, allowed=None):
        parsed = urllib.parse.urlsplit(url)
        hosts = allowed or {'www.googleapis.com', 'youtube.googleapis.com', 'oauth2.googleapis.com',
                            'graph.instagram.com', 'api.instagram.com'}
        if parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise Stop('Unexpected API endpoint; request blocked.')
        h = dict(headers or {})
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            h['Content-Type'] = 'application/x-www-form-urlencoded'
        if body is not None:
            data = json_bytes(body)
            h['Content-Type'] = 'application/json; charset=utf-8'
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with self.opener.open(req, timeout=90) as res:
                raw = res.read(2 * 1024 * 1024)
                return (json.loads(raw) if raw else {}), dict(res.headers)
        except urllib.error.HTTPError as e:
            # Never echo provider bodies, URLs, headers, tokens or upload locations: only short error codes.
            raise Stop(f'API HTTP {e.code}{error_reason(e)}; no automatic resend.') from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise Stop('API connection/result unavailable; no automatic resend.') from None

    def media_hash(self, url, expected_bytes, allowed):
        import ipaddress
        import socket
        u = urllib.parse.urlsplit(url)
        if u.scheme != 'https' or u.hostname not in allowed or u.username or u.password or u.query or u.fragment or u.port not in (None, 443):
            raise Stop('Unapproved media URL.')
        try:
            addresses = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                raise Stop('Media URL resolves to a nonpublic address.')
            digest, count = hashlib.sha256(), 0
            with self.opener.open(urllib.request.Request(url), timeout=90) as response:
                if response.headers.get('Content-Type', '').split(';')[0] not in ('video/mp4', 'application/octet-stream'):
                    raise Stop('Hosted media has an unexpected MIME type.')
                while chunk := response.read(min(1024 * 1024, expected_bytes - count + 1)):
                    count += len(chunk)
                    if count > expected_bytes:
                        raise Stop('Hosted media exceeds the approved file size.')
                    digest.update(chunk)
            if count != expected_bytes:
                raise Stop('Hosted media size does not match the approved asset.')
            return digest.hexdigest()
        except (urllib.error.URLError, OSError, ValueError):
            raise Stop('Hosted media could not be verified.') from None


# The topic is shared with the blog/agent completion notifications (設計書 8章, 12/8 user decision);
# the title prefix and tag tell SNS posting notices apart on the phone.
NTFY_TITLE = '[SNS投稿] sns_uploader'
NTFY_TAGS = ('loudspeaker',)


def notify(vault, http, message):
    cfg = vault.read().get('ntfy')
    if not cfg:
        return 'not_configured'
    require_fields(cfg, ('server', 'topic'))
    server = urllib.parse.urlsplit(cfg['server'])
    if server.scheme != 'https' or not server.hostname or server.path not in ('', '/') or server.query or server.fragment or server.username or server.port not in (None, 443):
        raise Stop('Invalid ntfy server.')
    if not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', cfg['topic']):
        raise Stop('The secret ntfy topic must contain 16–128 safe characters.')
    headers = {'Authorization': 'Bearer ' + cfg['token']} if cfg.get('token') else {}
    http.request('POST', cfg['server'].rstrip('/'), body={'topic': cfg['topic'], 'title': NTFY_TITLE, 'message': message, 'tags': list(NTFY_TAGS)},
                 headers=headers, allowed={server.hostname})
    return 'sent'


def prepare_attachment(payload, directory=None):
    directory = Path(directory) if directory else ROOT / 'attach'
    if directory.is_symlink() or directory.is_junction():
        raise Stop('Attachment directory must not be a link or junction.')
    directory.mkdir(exist_ok=True)
    if directory.resolve().parent != (ROOT if directory == ROOT / 'attach' else directory.parent.resolve()):
        raise Stop('Unsafe attachment directory.')
    children = list(directory.iterdir())
    if any(p.is_symlink() or p.is_junction() or not p.is_file() for p in children):
        raise Stop('Unexpected attachment contents; no files were removed.')
    source = Path(payload['asset']).resolve()
    if directory.resolve() in source.parents:
        raise Stop('Attachment source must be outside the staging directory.')
    # Stage and verify before replacing the old selection.
    fd, tmp = tempfile.mkstemp(dir=directory.parent, prefix='.asset-')
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        if sha256(tmp) != payload['asset_sha256'] or sha256(source) != payload['asset_sha256']:
            raise Stop('Asset changed while copying.')
        for p in children:
            p.unlink()
        target = directory / source.name
        os.replace(tmp, target)
        if payload.get('cover'):
            cover = directory / Path(payload['cover']).name
            shutil.copyfile(payload['cover'], cover)
            if sha256(cover) != payload['cover_sha256']:
                cover.unlink()
                raise Stop('Cover picture changed while copying.')
        if len(list(directory.iterdir())) != (2 if payload.get('cover') else 1):
            raise Stop('Attachment directory is inconsistent.')
        return target
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def verified_snapshot(payload, parent):
    with tempfile.TemporaryDirectory(prefix='upload-', dir=parent) as temporary:
        snapshot = Path(temporary) / 'approved.mp4'
        shutil.copyfile(payload['asset'], snapshot)
        if snapshot.stat().st_size != payload['asset_bytes'] or sha256(snapshot) != payload['asset_sha256']:
            raise Stop('Upload snapshot differs from the approved asset.')
        yield snapshot


ATTACHMENT_STATES = ('claimed', 'prepared', 'notified', 'awaiting_user_action', 'reported', 'unknown_result')


def pending_attachment_job(store, jid):
    """Another manual/browser job (X/TikTok/Instagram/Reddit) that still owns the single staged
    attachment or an unresolved outcome. YouTube API jobs never use attach/, so they do not block."""
    placeholders = ','.join('?' * len(ATTACHMENT_STATES))
    with store.connect() as db:
        rows = db.execute(f'SELECT id,payload FROM jobs WHERE id<>? AND status IN ({placeholders})',
                          (jid, *ATTACHMENT_STATES)).fetchall()
    return next((r['id'] for r in rows if json.loads(r['payload']).get('platform') in MANUAL_PLATFORMS), None)


def manual_url(p):
    if p['platform'] == 'x':
        return 'https://x.com/intent/tweet?' + urllib.parse.urlencode({'text': p['text']})
    if p['platform'] == 'tiktok':
        return 'https://www.tiktok.com/tiktokstudio/upload'
    if p['platform'] == 'instagram':
        return 'https://www.instagram.com/'
    # Reddit pre-fills only the title; the body is on the clipboard (設計書 4-3).
    return f"https://www.reddit.com/r/{p['subreddit']}/submit?" + urllib.parse.urlencode({'title': p['title']})


def manual_message(p):
    name = {'x': 'X', 'tiktok': 'TikTok', 'instagram': 'Instagram', 'reddit': 'Reddit'}[p['platform']]
    where = f"：r/{p['subreddit']}" if p['platform'] == 'reddit' else ''
    steps = {'x': '動画をドラッグし、本文・アカウントを確認して投稿してください。',
             'tiktok': '動画をドラッグし、本文（クリップボード）を貼り付けて投稿してください。',
             'instagram': '「作成」から動画をドラッグし、本文（クリップボード）を貼り付けてシェアしてください。スマホで投稿する場合も素材はPCの添付用フォルダにあります。',
             'reddit': '動画をドラッグし、本文（クリップボード）を貼り付け、フレアを選んで投稿してください。'}[p['platform']]
    cover = '表紙（カバー）には、同じフォルダの「_cover.jpg」の画像を指定してください。' if p.get('cover') else ''
    return f'{name}の準備ができました{where}。{steps}{cover}'


def prepare_manual(store, vault, http, jid, **kwargs):
    with lock(store.path.parent / (jid + '-operation.lock')):
        return _prepare_manual_locked(store, vault, http, jid, **kwargs)


def _prepare_manual_locked(store, vault, http, jid, *, execute=False, probe=True, directory=None, opener=chrome, copy_text=clipboard, explorer=None):
    job = store.get(jid)
    p = validate_job(job, probe=probe)
    if p['platform'] not in MANUAL_PLATFORMS:
        raise Stop('Manual preparation supports X/TikTok/Instagram/Reddit only.')
    if job['status'] != 'approved':
        raise Stop('Job already started or is not approved.')
    url = manual_url(p)
    if not execute:
        return dict(status='dry_run', platform=p['platform'], account=p['account'], asset_sha256=p['asset_sha256'], external_effects=False)
    with lock(store.path.parent / 'attachments.lock'):
        # A second pending manual job must not replace the file visible to the user.
        if pending_attachment_job(store, jid):
            raise Stop('Another manual post is awaiting the user; its attachment was preserved.')
        store.claim(jid)
        try:
            target = prepare_attachment(p, directory)
            if p['platform'] != 'x':
                copy_text(p['text'])
            opener(url)
            if explorer:
                explorer(target)
            else:
                subprocess.Popen(['explorer.exe', '/select,', str(target)])
            store.update(jid, 'prepared')
            try:
                result = notify(vault, http, manual_message(p))
                store.update(jid, 'notified' if result == 'sent' else 'awaiting_user_action', detail='notification_' + result)
            except Stop:
                store.update(jid, 'awaiting_user_action', detail='notification_failed')
        except Exception:
            # The browser may already be open. Do not execute the preparation again blindly.
            store.update(jid, 'awaiting_user_action', detail='preparation_interrupted_check_desktop')
            raise
    return dict(status=store.get(jid)['status'], job=jid)


PUBLIC_HOSTS = {'x': ('x.com', 'www.x.com', 'mobile.x.com', 'twitter.com', 'www.twitter.com', 'mobile.twitter.com'),
                'reddit': ('www.reddit.com', 'reddit.com', 'old.reddit.com', 'new.reddit.com', 'sh.reddit.com'),
                'tiktok': ('www.tiktok.com', 'tiktok.com', 'm.tiktok.com'),
                'youtube': ('www.youtube.com', 'youtube.com', 'm.youtube.com', 'youtu.be'),
                'instagram': ('www.instagram.com', 'instagram.com')}


def canonical_public_url(platform, account, url):
    """Return (canonical URL, remote ID). Share links often carry tracking queries
    (?s=20, ?is_from_webapp=1, ?igsh=...): they are dropped, never stored."""
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme != 'https' or u.username or u.password or u.port not in (None, 443):
        raise Stop('Invalid public URL.')
    host = (u.hostname or '').lower()
    if host not in PUBLIC_HOSTS[platform]:
        raise Stop('URL does not match the selected platform.')
    path = u.path
    if platform == 'x':
        m = re.fullmatch(r'/([A-Za-z0-9_]{1,15})/status/(\d{1,25})/?', path)
        if not m:
            raise Stop('URL does not match the selected platform.')
        handle, remote = m.groups()
        canonical = f'https://x.com/{handle}/status/{remote}'
    elif platform == 'tiktok':
        m = re.fullmatch(r'/@([A-Za-z0-9_.]{1,24})/video/(\d{1,25})/?', path)
        if not m:
            raise Stop('URL does not match the selected platform.')
        handle, remote = m.groups()
        canonical = f'https://www.tiktok.com/@{handle}/video/{remote}'
    elif platform == 'youtube':
        handle = None
        if host == 'youtu.be':
            m = re.fullmatch(r'/([A-Za-z0-9_-]{11})/?', path)
        elif path == '/watch':
            ids = urllib.parse.parse_qs(u.query).get('v', [])
            m = re.fullmatch(r'([A-Za-z0-9_-]{11})', ids[0]) if len(ids) == 1 else None
        else:
            m = re.fullmatch(r'/shorts/([A-Za-z0-9_-]{11})/?', path)
        if not m:
            raise Stop('Invalid YouTube publication URL.')
        remote = m.group(1)
        canonical = 'https://www.youtube.com/watch?v=' + remote
    elif platform == 'reddit':
        handle = None
        # /r/<sub>/comments/<id>/<slug>/ ; the subreddit is checked against the job by the caller.
        m = re.fullmatch(r'/r/([A-Za-z0-9_]{2,21})/comments/([a-z0-9]{1,12})(?:/[^/]*)?/?', path)
        if not m:
            raise Stop('URL does not match the selected platform.')
        sub, remote = m.groups()
        canonical = f'https://www.reddit.com/r/{sub}/comments/{remote}/'
    else:
        handle = None
        # Reels permalinks are /reel/<code>/; some feeds show the same media as /p/<code>/.
        # /<username>/reel/<code>/ is accepted only when it names the target account (manual route, 12/9).
        m = re.fullmatch(r'/(?:([A-Za-z0-9._]{1,30})/)?(?:reels?|p)/([A-Za-z0-9_-]{1,64})/?', path)
        if not m:
            raise Stop('URL does not match the selected platform.')
        handle, remote = m.groups()
        canonical = f'https://www.instagram.com/reel/{remote}/'
    if handle is not None and handle.lower() != account.lstrip('@').lower():
        raise Stop('URL belongs to a different account.')
    return canonical, remote


def job_public_url(payload, url):
    """canonical_public_url plus the checks that need the whole post intent (Reddit subreddit)."""
    canonical, remote = canonical_public_url(payload['platform'], payload['account'], url)
    if payload['platform'] == 'reddit':
        sub = canonical.split('/r/', 1)[1].split('/', 1)[0]
        if sub.lower() != payload['subreddit'].lower():
            raise Stop('URL belongs to a different subreddit.')
    return canonical, remote


def public_url(platform, account, url):
    return canonical_public_url(platform, account, url)[1]
