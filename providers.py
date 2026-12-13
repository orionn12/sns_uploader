from __future__ import annotations

import hashlib
from pathlib import Path
import re
import time
import urllib.parse

from auth import access_token, request_reauth, verify_account
from core import Stop, lock, now, require_fields, sha256, validate_job, verified_snapshot


def auth_headers(token):
    return {'Authorization': 'Bearer ' + token}


def youtube_send(store, jid, payload, cfg, token, http):
    with verified_snapshot(payload, store.path.parent) as snapshot:
        validate_job(store.get(jid))
        return _youtube_send_snapshot(store, jid, payload, cfg, token, http, snapshot)


def _youtube_send_snapshot(store, jid, payload, cfg, token, http, snapshot):
    status = dict(privacyStatus=payload['privacy'], selfDeclaredMadeForKids=payload['made_for_kids'],
                  containsSyntheticMedia=payload['synthetic'])
    body = dict(snippet=dict(title=payload['title'], description=payload['text'], categoryId='20'), status=status)
    parts = 'snippet,status'
    if payload.get('localizations'):
        # Sent with the upload itself, so the existing youtube.upload permission is enough.
        body['snippet']['defaultLanguage'] = 'ja'
        body['localizations'] = {**payload['localizations'], 'ja': dict(title=payload['title'], description=payload['text'])}
        parts += ',localizations'
    # Mark uncertain before any external write, so termination cannot permit a duplicate.
    store.update(jid, 'unknown_result', detail='youtube_upload_session_start')
    _, headers = http.request('POST', 'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=' + parts,
                             headers={**auth_headers(token), 'X-Upload-Content-Type': 'video/mp4',
                                      'X-Upload-Content-Length': str(payload['asset_bytes'])}, body=body)
    location = next((v for k, v in headers.items() if k.lower() == 'location'), None)
    if not location:
        raise Stop('Upload session was not returned; reconcile before retrying.')
    u = urllib.parse.urlsplit(location)
    if u.scheme != 'https' or u.hostname not in ('www.googleapis.com', 'youtube.googleapis.com') or not u.path.startswith('/upload/youtube/v3/videos') or u.port not in (None, 443) or u.username:
        raise Stop('Unexpected YouTube upload endpoint.')
    # Signed upload URLs are not persisted in the job database or printed.
    if sha256(snapshot) != payload['asset_sha256']:
        raise Stop('Asset changed before upload.')
    validate_job(store.get(jid))
    with open(snapshot, 'rb') as f:
        response, _ = http.request('PUT', location, data=f, headers={**auth_headers(token),
            'Content-Type': 'video/mp4', 'Content-Length': str(payload['asset_bytes'])})
    video_id = str(response.get('id', ''))
    if not re.fullmatch(r'[A-Za-z0-9_-]{6,100}', video_id):
        raise Stop('Upload outcome does not include a valid video ID.')
    url = 'https://www.youtube.com/watch?v=' + video_id
    store.update(jid, 'verifying', remote_id=video_id, public_url=url)
    return youtube_verify(store, jid, payload, token, http)


COVER_SET, COVER_FAILED = '_cover_set', '_cover_not_set'


def youtube_cover(job, payload, token, http):
    """Send the approved cover picture. The video is already posted, so a failure is reported, not raised."""
    try:
        picture = Path(payload['cover']).read_bytes()
        if hashlib.sha256(picture).hexdigest() != payload['cover_sha256']:
            return False
        result, _ = http.request('POST', 'https://www.googleapis.com/upload/youtube/v3/thumbnails/set?' + urllib.parse.urlencode({'videoId': job['remote_id']}),
                                 data=picture, headers={**auth_headers(token), 'Content-Type': 'image/jpeg', 'Content-Length': str(len(picture))})
        return bool(result.get('items'))
    except (Stop, OSError):
        return False


def cover_report(job):
    """What the user still has to do about the cover, if anything."""
    if not job['payload'].get('cover') or job['payload']['platform'] != 'youtube':
        return {}
    detail = job['detail'] or ''
    if detail.endswith(COVER_SET):
        return {'cover': 'set'}
    if detail.endswith(COVER_FAILED):
        return {'cover': 'not_set', 'cover_to_set_in_youtube_studio': job['payload']['cover']}
    return {'cover': 'unchanged' if job['status'] == 'completed' else 'pending_run_verify'}


def youtube_verify(store, jid, payload, token, http):
    job = store.get(jid)
    if not job['remote_id']:
        raise Stop('No saved video ID; inspect the channel before any further upload.')
    url = 'https://www.googleapis.com/youtube/v3/videos?' + urllib.parse.urlencode({
        'part': 'snippet,status,processingDetails' + (',localizations' if payload.get('localizations') else ''), 'id': job['remote_id']})
    response, _ = http.request('GET', url, headers=auth_headers(token))
    items = response.get('items', [])
    if len(items) != 1:
        store.update(jid, 'verifying', detail='video_not_yet_readable')
        return 'verifying'
    video = items[0]
    snippet, status = video.get('snippet', {}), video.get('status', {})
    if snippet.get('channelId') != payload['account'] or snippet.get('title') != payload['title'] or snippet.get('description') != payload['text']:
        store.update(jid, 'verifying', detail='metadata_or_account_mismatch')
        raise Stop('Uploaded video metadata/account does not match the approved job.')
    if status.get('uploadStatus') in ('failed', 'rejected', 'deleted'):
        store.update(jid, 'failed', detail='remote_video_failed')
        return 'failed'
    if status.get('privacyStatus') != payload['privacy']:
        store.update(jid, 'verifying', detail='privacy_mismatch')
        return 'verifying'
    # videos.list does not return containsSyntheticMedia (Google resource reference).
    # It is explicitly sent on insert; only compare it here if a provider returns it.
    if status.get('selfDeclaredMadeForKids') is not payload['made_for_kids'] or ('containsSyntheticMedia' in status and status['containsSyntheticMedia'] is not payload['synthetic']):
        store.update(jid, 'verifying', detail='disclosure_not_confirmed')
        return 'verifying'
    if payload.get('localizations'):
        saved = video.get('localizations', {})
        if any(saved.get(code, {}).get('title') != item['title'] or saved[code].get('description') != item['description']
               for code, item in payload['localizations'].items()):
            store.update(jid, 'verifying', detail='translations_not_confirmed')
            return 'verifying'
    if status.get('uploadStatus') == 'processed' and video.get('processingDetails', {}).get('processingStatus') == 'succeeded':
        # API processing and public playback are separate checks.
        detail = 'api_verified_playback_not_checked_synthetic_sent_not_readable'
        if payload.get('cover'):
            # Shorts accept a cover only after processing has succeeded. A completed job is left
            # alone, so a cover the user changed later in YouTube Studio is never replaced.
            done = job['status'] == 'completed' or (job['detail'] or '').endswith(COVER_SET)
            detail += COVER_SET if done or youtube_cover(job, payload, token, http) else COVER_FAILED
        store.update(jid, 'uploaded_verified', detail=detail)
        return 'uploaded_verified'
    store.update(jid, 'processing', detail='video_processing')
    return 'processing'


def instagram_send(store, jid, payload, cfg, token, http):
    # Instagram Login currently requires Meta to fetch the video from an accessible URL.
    # No automatic hosting or change to the chosen login method is permitted.
    require_fields(payload, ('media_url',))
    media = urllib.parse.urlsplit(payload['media_url'])
    if media.scheme != 'https' or media.username or media.password or media.fragment or media.port not in (None, 443):
        raise Stop('Instagram needs an approved HTTPS media URL.')
    if media.hostname not in cfg.get('approved_media_hosts', []):
        raise Stop('Media host has not been explicitly approved.')
    if payload.get('hosted_sha256') != payload['asset_sha256']:
        raise Stop('Hosted media must be independently checked against the local SHA256.')
    if http.media_hash(payload['media_url'], payload['asset_bytes'], cfg['approved_media_hosts']) != payload['asset_sha256']:
        raise Stop('Hosted media bytes do not match the approved local asset.')
    base = 'https://graph.instagram.com/' + cfg['api_version']
    account = urllib.parse.quote(payload['account'], safe='')
    value, _ = http.request('GET', f'{base}/{account}/content_publishing_limit?fields=config,quota_usage', headers=auth_headers(token))
    entries = value.get('data', [])
    if not entries or 'quota_usage' not in entries[0] or int(entries[0]['quota_usage']) >= 50:
        raise Stop('Instagram quota is unknown or the local 50-per-day cap was reached.')
    validate_job(store.get(jid))
    store.update(jid, 'unknown_result', detail='instagram_container_start')
    container, _ = http.request('POST', f'{base}/{account}/media', headers=auth_headers(token), form={
        'media_type': 'REELS', 'video_url': payload['media_url'], 'caption': payload['text'], 'share_to_feed': 'true'})
    container_id = str(container.get('id', ''))
    if not container_id.isdigit():
        raise Stop('Instagram container ID is missing.')
    store.update(jid, 'processing', remote_id=container_id, detail='instagram_container')
    return instagram_continue(store, jid, payload, cfg, token, http, allow_publish=True)


def instagram_continue(store, jid, payload, cfg, token, http, *, allow_publish=False):
    job = store.get(jid)
    if allow_publish and (job['status'] != 'processing' or job['detail'] != 'instagram_container'):
        raise Stop('This container cannot be submitted; reconcile the existing attempt.')
    if not job['remote_id']:
        raise Stop('No saved Instagram container/media ID; reconcile manually.')
    base = 'https://graph.instagram.com/' + cfg['api_version']
    if job['detail'] == 'instagram_media' or job['public_url']:
        media, _ = http.request('GET', f"{base}/{job['remote_id']}?fields=id,permalink,caption,username", headers=auth_headers(token))
        if media.get('caption', '') != payload['text'] or media.get('username') != cfg.get('username'):
            raise Stop('Instagram publication metadata/account mismatch.')
        url = media.get('permalink', '')
        from core import public_url
        public_url('instagram', payload['account'], url)
        store.update(jid, 'uploaded_verified', public_url=url, detail='api_verified_playback_not_checked')
        return 'uploaded_verified'
    result, _ = http.request('GET', f"{base}/{job['remote_id']}?fields=status_code", headers=auth_headers(token))
    status = result.get('status_code')
    if status in ('ERROR', 'EXPIRED'):
        store.update(jid, 'failed', detail='instagram_container_failed')
        return 'failed'
    if status == 'PUBLISHED':
        # A prior publish may have succeeded without returning a media ID.
        store.update(jid, 'unknown_result', detail='instagram_published_without_saved_media_id')
        return 'unknown_result'
    if status != 'FINISHED' or not allow_publish:
        return 'processing' if status != 'FINISHED' else 'ready_to_publish'
    validate_job(store.get(jid))
    store.update(jid, 'unknown_result', detail='instagram_publish_requested')
    published, _ = http.request('POST', f"{base}/{payload['account']}/media_publish", headers=auth_headers(token), form={'creation_id': job['remote_id']})
    media_id = str(published.get('id', ''))
    if not media_id.isdigit():
        raise Stop('Instagram publish result did not include a media ID.')
    store.update(jid, 'verifying', remote_id=media_id, detail='instagram_media')
    return instagram_continue(store, jid, payload, cfg, token, http)


def publish(store, vault, http, jid, *, execute=False, probe=True, wait=0):
    with lock(store.path.parent / (jid + '-operation.lock')):
        return _publish_locked(store, vault, http, jid, execute=execute, probe=probe, wait=wait)


def _publish_locked(store, vault, http, jid, *, execute=False, probe=True, wait=0):
    job = store.get(jid)
    p = validate_job(job, probe=probe)
    provider = p['platform']
    if provider != 'youtube':
        raise Stop('Only YouTube uses the API; use manual preparation or the optional browser route for this platform.')
    if job['status'] != 'approved':
        raise Stop('Job already started or is not approved; use verify instead.')
    if not execute:
        return {'status': 'dry_run', 'provider': provider, 'account': p['account'], 'external_effects': False}
    cfg = vault.read().get(provider)
    if not cfg or cfg.get('account') != p['account']:
        raise Stop('Configured account does not match the approved job.')
    if provider == 'instagram':
        require_fields(cfg, ('username', 'api_version'))
        require_fields(p, ('media_url', 'hosted_sha256'))
    store.claim(jid)
    try:
        token = access_token(provider, vault, http)
        verify_account(provider, token, cfg, http)
    except Stop:
        store.update(jid, 'blocked', detail='authentication_or_account_check_failed')
        request_reauth(provider, vault, http)
        raise
    try:
        # Revalidate immediately before the first upload, including expiry and source hash.
        validate_job(store.get(jid), probe=probe)
        state = youtube_send(store, jid, p, cfg, token, http) if provider == 'youtube' else instagram_send(store, jid, p, cfg, token, http)
        # Read-only polling until processing ends, so the cover is set in the same run. Nothing is resent.
        deadline = time.monotonic() + wait
        while provider == 'youtube' and state in ('processing', 'verifying') and time.monotonic() < deadline:
            time.sleep(15)
            state = youtube_verify(store, jid, p, token, http)
        job = store.get(jid)
        return {'job': jid, 'status': state, 'url': job['public_url'], **cover_report(job)}
    except Exception:
        current = store.get(jid)
        if current['status'] == 'claimed':
            store.update(jid, 'blocked', detail='preflight_failed_before_upload')
        # unknown_result / processing / verifying remain durable. No automatic retry.
        raise


def verify(store, vault, http, jid, *, continue_publish=False):
    with lock(store.path.parent / (jid + '-operation.lock')):
        return _verify_locked(store, vault, http, jid, continue_publish=continue_publish)


def _verify_locked(store, vault, http, jid, *, continue_publish=False):
    job = store.get(jid)
    p = job['payload']
    provider = p['platform']
    if provider != 'youtube':
        raise Stop('Manual posts need a public URL and an explicit human/browser confirmation.')
    cfg = vault.read().get(provider)
    if not cfg or cfg.get('account') != p['account']:
        raise Stop('Configured account mismatch.')
    token = access_token(provider, vault, http)
    verify_account(provider, token, cfg, http)
    if continue_publish:
        if provider != 'instagram' or job['status'] != 'processing' or job['detail'] != 'instagram_container':
            raise Stop('Only a saved, unsubmitted Instagram container can continue publishing.')
        validate_job(job)
    state = youtube_verify(store, jid, p, token, http) if provider == 'youtube' else instagram_continue(store, jid, p, cfg, token, http, allow_publish=continue_publish)
    job = store.get(jid)
    return {'status': state, 'url': job['public_url'], **cover_report(job)}
