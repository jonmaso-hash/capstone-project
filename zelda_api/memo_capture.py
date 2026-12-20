"""
Opt-in capture of the IC Memo text at each generation stage, for disposable fixture QA runs only.

Written only when all three hold:
  * ZELDA_MEMO_CAPTURE_DIR names a directory (tools/qa/run_ic_memo_fixture.sh sets it when CAPTURE=1),
  * settings.DEBUG is on,
  * the default database is SQLite (the fixture database), never a server database.

Each stage is one JSON file, <dir>/doc<document_id>/<nn>_<stage>.json, holding memo section text and, for the
repair request, the problems listed. No credentials, prompts, keys or request metadata are written. Without a
garble's model text a broken sentence cannot be traced to the stage that broke it (fixture orders 9e193988,
ed7ae99c).
"""
import json
import logging
import os

logger = logging.getLogger(__name__)

STAGES = ('initial', 'sent_to_repair', 'repair_response', 'after_fallbacks', 'final')


def capture_dir():
    from django.conf import settings
    root = os.environ.get('ZELDA_MEMO_CAPTURE_DIR', '').strip()
    if not root or not getattr(settings, 'DEBUG', False):
        return None
    engine = settings.DATABASES.get('default', {}).get('ENGINE', '')
    if not engine.endswith('sqlite3'):
        return None
    return root


def _sections(sections):
    return {k: v for k, v in (sections or {}).items() if isinstance(v, str)}


def capture(document_id, stage, sections, problems=None):
    """Write one stage; never raises into memo generation."""
    root = capture_dir()
    if not root or stage not in STAGES:
        return None
    try:
        folder = os.path.join(root, f'doc{document_id}')
        os.makedirs(folder, exist_ok=True)
        payload = {'document_id': document_id, 'stage': stage, 'sections': _sections(sections)}
        if problems is not None:
            payload['problems'] = [{'section': p.section, 'kind': p.kind, 'sentence': p.sentence, 'detail': p.detail}
                                   for p in problems]
        path = os.path.join(folder, f'{STAGES.index(stage) + 1:02d}_{stage}.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        return path
    except Exception as e:      # capture is diagnostic; a failure must not change the memo
        logger.warning('Memo capture failed for document %s at %s: %s', document_id, stage, e)
        return None
