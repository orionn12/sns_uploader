from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys

from core import HTTP, MANUAL_PLATFORMS, PLATFORMS, ROOT, Stop, Store, Vault, canonical_public_url, inspect_asset, inspect_cover, inspect_localizations, job_public_url, json_bytes, lock, multilingual_caption, notify, prepare_manual, validate_payload
from auth import connect, refresh_all
from overlay import MARKS, decorate
from providers import publish, verify


def parser():
    p = argparse.ArgumentParser(prog='sns_uploader')
    commands = p.add_subparsers(dest='command', required=True)
    draft = commands.add_parser('draft')
    draft.add_argument('--platform', choices=PLATFORMS, required=True)
    draft.add_argument('--account', required=True)
    draft.add_argument('--asset', required=True)
    draft.add_argument('--cover')
    draft.add_argument('--localizations', help='JSON file with the title and description in every language (YouTube: registered per language; TikTok/Instagram: one line each in the caption)')
    draft.add_argument('--text', required=True)
    draft.add_argument('--title')
    draft.add_argument('--subreddit')
    draft.add_argument('--privacy', choices=('public', 'unlisted', 'private'))
    draft.add_argument('--made-for-kids', choices=('yes', 'no'))
    draft.add_argument('--synthetic', choices=('yes', 'no'))
    item = commands.add_parser('decorate')
    item.add_argument('--platform', choices=tuple(MARKS), required=True)
    item.add_argument('--asset', required=True)
    item.add_argument('--output')
    approve = commands.add_parser('approve')
    approve.add_argument('--job', required=True)
    approve.add_argument('--reference', required=True)
    approve.add_argument('--expires', required=True)
    approve.add_argument('--rights-confirmed', action='store_true')
    for name in ('prepare', 'publish'):
        item = commands.add_parser(name)
        item.add_argument('--job', required=True)
        item.add_argument('--execute', action='store_true')
        item.add_argument('--platform', choices=PLATFORMS)
    item = commands.add_parser('verify')
    item.add_argument('--job', required=True)
    item.add_argument('--continue-publish', action='store_true')
    item = commands.add_parser('confirm-publication')
    item.add_argument('--job', required=True)
    item.add_argument('--url', required=True)
    item.add_argument('--account', required=True)
    item.add_argument('--content-confirmed', action='store_true')
    item.add_argument('--media-confirmed', action='store_true')
    item = commands.add_parser('cancel')
    item.add_argument('--job', required=True)
    item.add_argument('--no-post-confirmed', action='store_true')
    commands.add_parser('status')
    item = commands.add_parser('import-history')
    item.add_argument('--design', required=True)
    item = commands.add_parser('configure')
    item.add_argument('--provider', choices=('ntfy', 'youtube', 'playwright_extension'), required=True)
    item = commands.add_parser('connect')
    item.add_argument('--provider', choices=('youtube',), required=True)
    item = commands.add_parser('refresh')
    item.add_argument('--execute', action='store_true')
    item = commands.add_parser('notify-test')
    item.add_argument('--execute', action='store_true')
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == 'draft':
        payload = dict(platform=args.platform, account=args.account, text=args.text,
                       **inspect_asset(args.asset, args.platform))
        if args.cover:
            payload.update(inspect_cover(args.cover))
        if args.localizations:
            texts = inspect_localizations(args.localizations)
            if args.platform == 'youtube':
                payload['localizations'] = texts
            elif args.platform in ('tiktok', 'instagram'):
                payload['text'] = multilingual_caption(args.text, texts)
            else:
                raise Stop('Translations are used for YouTube, TikTok and Instagram only.')
        if args.platform == 'youtube':
            payload.update(title=args.title, privacy=args.privacy,
                           made_for_kids=None if args.made_for_kids is None else args.made_for_kids == 'yes',
                           synthetic=None if args.synthetic is None else args.synthetic == 'yes')
        if args.platform == 'reddit':
            payload.update(title=args.title, subreddit=(args.subreddit or '').removeprefix('r/'))
        validate_payload(payload)
        return {'job': Store().create(payload), 'status': 'draft', 'authorized': False}
    if args.command == 'decorate':
        return decorate(args.asset, args.platform, args.output)
    if args.command == 'configure':
        # Secrets come through stdin, never command-line arguments or printed output.
        value = json.load(sys.stdin)
        if not isinstance(value, dict):
            raise Stop('Configuration must be a JSON object.')
        from core import require_fields
        if args.provider == 'ntfy':
            require_fields(value, ('server', 'topic'))
        elif args.provider == 'playwright_extension':
            require_fields(value, ('token',))
        else:
            require_fields(value, ('client_id', 'client_secret', 'account'))
        Vault().put(args.provider, value)
        return {'provider': args.provider, 'status': 'protected_config_saved'}
    if args.command == 'connect':
        return connect(args.provider, Vault(), HTTP())
    if args.command == 'refresh':
        return refresh_all(Vault(), HTTP(), execute=args.execute, store=Store())
    if args.command == 'notify-test':
        return {'notification': notify(Vault(), HTTP(), 'sns_uploader通知テスト（投稿はしていません）') if args.execute else 'dry_run'}
    store = Store()
    if args.command == 'import-history':
        from history import import_design_history
        return import_design_history(store, args.design)
    if args.command == 'status':
        return {'jobs': store.list(), 'token_health': store.health(), 'configured': {p: bool(Vault().read().get(p)) for p in ('ntfy', 'youtube', 'playwright_extension')},
                'browser_automation_enabled': False}
    if args.command == 'approve':
        try:
            date = datetime.fromisoformat(args.expires.replace('Z', '+00:00'))
            if date.tzinfo is None:
                raise ValueError()
        except ValueError:
            raise Stop('Expiry must include a timezone, e.g. 2026-12-09T12:00:00+09:00.') from None
        store.approve(args.job, args.reference, date.timestamp(), args.rights_confirmed)
        return {'job': args.job, 'status': 'approved'}
    if args.command in ('prepare', 'publish'):
        if args.platform and store.get(args.job)['payload']['platform'] != args.platform:
            raise Stop('Wrapper platform does not match the job.')
        platform = store.get(args.job)['payload']['platform']
        if args.command == 'publish' and platform != 'youtube':
            raise Stop('Only YouTube uses the official API; X/TikTok/Instagram/Reddit are prepared for the user (設計書 4-3).')
        if args.command == 'prepare':
            return prepare_manual(store, Vault(), HTTP(), args.job, execute=args.execute)
        return publish(store, Vault(), HTTP(), args.job, execute=args.execute, wait=900)
    if args.command == 'verify':
        return verify(store, Vault(), HTTP(), args.job, continue_publish=args.continue_publish)
    if args.command == 'confirm-publication':
        with lock(store.path.parent / (args.job + '-operation.lock')):
            return confirm_publication(store, args)
    if args.command == 'cancel':
        store.cancel(args.job, args.no_post_confirmed)
        return {'job': args.job, 'status': 'cancelled'}


def confirm_publication(store, args):
    job = store.get(args.job)
    if job['status'] not in ('prepared', 'notified', 'awaiting_user_action', 'reported', 'uploaded_verified', 'verifying', 'unknown_result', 'processing'):
        raise Stop('This job has not been prepared or sent.')
    if not args.content_confirmed or not args.media_confirmed or args.account != job['payload']['account']:
        raise Stop('Actual account, content and media playback confirmations are required.')
    platform = job['payload']['platform']
    # Share links (/shorts/ID, youtu.be, ?s=20, ?igsh=...) are reduced to one canonical form.
    url, remote_id = job_public_url(job['payload'], args.url)
    if job['remote_id'] and platform == 'youtube':
        saved = canonical_public_url(platform, args.account, job['public_url'])[0] if job['public_url'] else None
        if url != saved:
            raise Stop('Confirmed URL differs from the saved API publication URL.')
    if job['remote_id'] and platform in MANUAL_PLATFORMS and job['remote_id'] != remote_id:
        raise Stop('Confirmed URL differs from the post reported by the browser route.')
    store.update(args.job, 'completed', remote_id=remote_id, public_url=url, detail='account_content_playback_confirmed')
    return {'job': args.job, 'status': 'completed', 'url': url}


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except Stop as e:
        print(json.dumps({'error': str(e)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
    except Exception:
        print(json.dumps({'error': 'Operation stopped; inspect configuration and saved job state. Provider details were suppressed.'}), file=sys.stderr)
        sys.exit(2)
