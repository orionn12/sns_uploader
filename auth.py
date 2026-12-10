from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import urllib.parse

from core import HTTP, Stop, Vault, chrome, lock, notify, now, require_fields

YT_SCOPE = 'https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly'
IG_SCOPE = 'instagram_business_basic,instagram_business_content_publish'


def account_info(provider, access, config, http):
    if provider == 'youtube':
        value, _ = http.request('GET', 'https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true',
                                headers={'Authorization': 'Bearer ' + access})
        items = value.get('items', [])
        if len(items) != 1:
            raise Stop('Exactly one authenticated YouTube channel is required.')
        return str(items[0]['id'])
    version = config.get('api_version')
    if not version or not __import__('re').fullmatch(r'v\d+\.\d+', version):
        raise Stop('Set the supported Instagram Graph API version explicitly.')
    value, _ = http.request('GET', f'https://graph.instagram.com/{version}/me?fields=id,user_id,username',
                            headers={'Authorization': 'Bearer ' + access})
    return str(value.get('user_id') or value['id'])


def verify_account(provider, access, config, http):
    require_fields(config, ('account',))
    actual = account_info(provider, access, config, http)
    if actual != config['account']:
        raise Stop('Authenticated account does not match the configured target.')
    return actual


def save_token(vault, provider, token, config, http, previous=None):
    require_fields(token, ('access_token', 'expires_in'))
    if float(token['expires_in']) <= 0:
        raise Stop('Provider returned an invalid token expiry.')
    verify_account(provider, token['access_token'], config, http)
    value = {**(previous or {}), **token, 'issued_at': now(), 'expires_at': now() + float(token['expires_in'])}
    vault.put(provider + '_token', value)
    return value


def access_token(provider, vault, http, *, force=False):
    # Covers read/refresh/write so two workers cannot rotate the same token concurrently.
    with lock(vault.path.parent / (provider + '-token.lock')):
        cfg = vault.read().get(provider)
        token = vault.read().get(provider + '_token')
        if not cfg or not token:
            raise Stop('OAuth client/account/token is not configured.')
        if provider == 'youtube':
            if not force and token.get('expires_at', 0) > now() + 300:
                return token['access_token']
            require_fields(cfg, ('client_id', 'client_secret', 'account'))
            require_fields(token, ('refresh_token',))
            value, _ = http.request('POST', 'https://oauth2.googleapis.com/token', form={
                'client_id': cfg['client_id'], 'client_secret': cfg['client_secret'],
                'refresh_token': token['refresh_token'], 'grant_type': 'refresh_token'})
        else:
            if not force and token.get('expires_at', 0) > now() + 14 * 86400:
                return token['access_token']
            if token.get('expires_at', 0) <= now():
                raise Stop('Instagram token expired; user reauthorization is required.')
            if token.get('issued_at', now()) > now() - 86400:
                if token.get('expires_at', 0) > now() + 300:
                    return token['access_token']
                raise Stop('Instagram token cannot yet be refreshed.')
            url = 'https://graph.instagram.com/refresh_access_token?' + urllib.parse.urlencode({
                'grant_type': 'ig_refresh_token', 'access_token': token['access_token']})
            value, _ = http.request('GET', url)
        return save_token(vault, provider, value, cfg, http, token)['access_token']


def authorization_url(provider, config, redirect, state, verifier):
    require_fields(config, ('client_id', 'client_secret', 'account'))
    common = dict(client_id=config['client_id'], redirect_uri=redirect, response_type='code', state=state)
    if provider == 'youtube':
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        return 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode({
            **common, 'scope': YT_SCOPE, 'access_type': 'offline', 'prompt': 'consent',
            'code_challenge': challenge, 'code_challenge_method': 'S256'})
    return 'https://www.instagram.com/oauth/authorize?' + urllib.parse.urlencode({
        **common, 'scope': IG_SCOPE, 'enable_fb_login': '0', 'force_reauth': 'true'})


def exchange(provider, code, redirect, verifier, config, http):
    params = dict(client_id=config['client_id'], client_secret=config['client_secret'],
                  grant_type='authorization_code', redirect_uri=redirect, code=code)
    if provider == 'youtube':
        params['code_verifier'] = verifier
        token, _ = http.request('POST', 'https://oauth2.googleapis.com/token', form=params)
        require_fields(token, ('refresh_token',))
        return token
    short, _ = http.request('POST', 'https://api.instagram.com/oauth/access_token', form=params)
    require_fields(short, ('access_token',))
    long_url = 'https://graph.instagram.com/access_token?' + urllib.parse.urlencode({
        'grant_type': 'ig_exchange_token', 'client_secret': config['client_secret'], 'access_token': short['access_token']})
    token, _ = http.request('GET', long_url)
    return token


def connect(provider, vault, http, *, opener=chrome, timeout=180):
    config = vault.read().get(provider)
    if not config:
        raise Stop('Configure the OAuth client and target account first.')
    require_fields(config, ('client_id', 'client_secret', 'account'))
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    result = {}
    redirect_config = config.get('redirect_uri', 'http://127.0.0.1:0/callback')
    u = urllib.parse.urlsplit(redirect_config)
    # Meta may only accept https://localhost:<port>/... as a redirect; either name is served on 127.0.0.1 only.
    if u.hostname not in ('127.0.0.1', 'localhost') or u.query or u.fragment or u.username or u.scheme not in ('http', 'https'):
        raise Stop('This local OAuth receiver requires a registered loopback callback.')
    if provider == 'instagram' and (u.scheme != 'https' or not u.port):
        raise Stop('Instagram requires a registered HTTPS loopback callback and local TLS certificate.')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            values = urllib.parse.parse_qs(parsed.query)
            valid = parsed.path == (u.path or '/callback') and secrets.compare_digest(values.get('state', [''])[0], state)
            if not valid:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'Invalid OAuth callback.')
                return
            if values.get('error'):
                result['error'] = True
            elif len(values.get('code', [])) == 1:
                result['code'] = values['code'][0]
            else:
                result['error'] = True
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(b'OAuth response received. Return to sns_uploader. No post was sent.')

    with lock(vault.path.parent / (provider + '-oauth.lock')):
        with HTTPServer(('127.0.0.1', u.port or 0), Handler) as server:
            server.timeout = 1
            if u.scheme == 'https':
                require_fields(config, ('tls_cert', 'tls_key'))
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.load_cert_chain(config['tls_cert'], config['tls_key'])
                server.socket = context.wrap_socket(server.socket, server_side=True)
            redirect = f'{u.scheme}://{u.hostname}:{server.server_port}{u.path or "/callback"}'
            opener(authorization_url(provider, config, redirect, state, verifier))
            deadline = now() + timeout
            while not result and now() < deadline:
                server.handle_request()
            if not result.get('code'):
                raise Stop('OAuth consent was not completed. No post was sent.')
            token = exchange(provider, result.pop('code'), redirect, verifier, config, http)
            save_token(vault, provider, token, config, http)
    return {'provider': provider, 'status': 'connected', 'post_resumed': False}


def request_reauth(provider, vault, http, *, launch=True):
    try:
        notification = notify(vault, http, f'再ログインが必要です（{provider}）。投稿を停止しました。')
    except Stop:
        notification = 'failed'
    config = vault.read().get(provider)
    if not config:
        return {'notification': notification, 'oauth': 'not_configured'}
    if launch:
        # A separate receiver remains alive while the user grants consent. No posting follows.
        subprocess.Popen([sys.executable, str(Path(__file__).parent / 'uploader.py'), 'connect', '--provider', provider],
                         creationflags=0x08000000 if os.name == 'nt' else 0,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {'notification': notification, 'oauth': 'requested' if launch else 'not_opened'}


def refresh_all(vault, http, *, execute=False, store=None):
    result = {}
    # Instagram API was retired; stale protected credentials must not reactivate it.
    for provider in ('youtube',):
        configured = bool(vault.read().get(provider) and vault.read().get(provider + '_token'))
        if not execute or not configured:
            result[provider] = 'ready_for_check' if configured else 'not_configured'
            if store and execute:
                store.record_health(provider, result[provider])
            continue
        try:
            access_token(provider, vault, http)
            result[provider] = 'valid_or_refreshed'
        except Stop:
            result[provider] = {'status': 'reauthorization_required', **request_reauth(provider, vault, http)}
        if store:
            status = result[provider] if isinstance(result[provider], str) else result[provider]['status']
            store.record_health(provider, status, vault.read().get(provider + '_token', {}).get('expires_at'))
    return result
