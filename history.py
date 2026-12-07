from pathlib import Path
import re

from core import Stop, inspect_asset, public_url


def import_design_history(store, design_path):
    text = Path(design_path).read_text(encoding='utf-8-sig')
    try:
        section = text.split('### 3-1 X投稿（2026-12-06公開済み）', 1)[1].split('### 3-2', 1)[0]
        body, remainder = section.strip().split('\n\n添付：', 1)
        asset = remainder.splitlines()[0].strip()
        account = re.search(r'公開先は\s+(@[A-Za-z0-9_]+)', section).group(1)
        url = re.search(r'公開URL：(https://x\.com/[A-Za-z0-9_]+/status/\d+)', section).group(1)
        expected_hash = re.search(r'SHA256一致：([0-9A-Fa-f]{64})', text).group(1).lower()
    except (IndexError, ValueError, AttributeError):
        raise Stop('The completed design publication could not be parsed; history was not imported.') from None
    asset_info = inspect_asset(asset, 'x', probe=False)
    if asset_info['asset_sha256'] != expected_hash:
        raise Stop('Historical asset does not match the recorded publication hash.')
    remote = public_url('x', account, url)
    payload = dict(platform='x', account=account, text=body.strip(), **asset_info)
    from core import content_key
    with store.connect() as db:
        existing = db.execute('SELECT id,status,public_url FROM jobs WHERE content_key=?', (content_key(payload),)).fetchone()
    if existing:
        if existing['status'] == 'completed' and existing['public_url'] == url:
            return {'status': 'history_already_imported', 'job': existing['id'], 'url': url}
        raise Stop('A matching local job exists; inspect it before importing history.')
    jid = store.create(payload)
    store.update(jid, 'completed', remote_id=remote, public_url=url, detail='historical_design_publication_no_new_send')
    return {'status': 'history_imported', 'job': jid, 'url': url}
