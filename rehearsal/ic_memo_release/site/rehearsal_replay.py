"""
REHEARSAL ONLY (loaded by sitecustomize.py inside a rehearsal worker, never part of the release image).

Offline replay of saved fixtures, adapted from tools/qa/ic_memo_replay.py (qa/ic-memo-standalone @ 528b140) so it
runs inside a Celery worker of the release image and serves several orders at once, chosen by the order's company:

  * every model client is blocked (an attempt raises and is counted), so the worker makes no model call;
  * the memo model's replies are the recorded replies of the P22 fixture run (528b140), with each citation translated
    to the same record's reference in this run;
  * Truth Delta check outcomes are the recorded report, written for the new document with each recorded claim mapped
    to the freshly extracted claim that states the same sentence on the same page (an unmapped claim stops the order);
  * REHEARSAL_FAIL_FIRST_COMPANY: the evidence renderer raises the first time it runs for that company's document
    (once per rehearsal, recorded in a marker file), to exercise the order's failure and retry path. The worker's own
    renderer self-test (document 0) is never affected.

Extraction, claim derivation, the memo's guards, the renderer, fulfillment, Library and the report page run as they
are in the image. Counters are written to REHEARSAL_STATE_DIR/replay_<worker>_<pid>.json.
"""
import json
import os
import re
import socket
import sys
from pathlib import Path
from unittest import mock

MEMO_FIELDS = ('executive_summary', 'problem_solution', 'market_analysis', 'team_assessment', 'financial_analysis',
               'risk_assessment', 'business_model_analysis', 'information_readiness', 'supported_points',
               'open_concerns', 'what_would_change_the_picture', 'upside_scenario', 'base_scenario',
               'downside_scenario', 'zelda_advantage', 'questions_for_management', 'evidence_level')

_installed = False
_patchers = []
FIXTURES = {}
COUNTS = dict(memo_replies=0, blocked_model_clients=0, checks_replayed=0, claims_mapped_by_containment=0,
              refs_translated=0, refs_unmatched=0, forced_renderer_failures=0, by_company={})


def _log(*parts):
    print('[rehearsal replay]', *parts, file=sys.stderr, flush=True)


def _state_dir():
    return Path(os.environ.get('REHEARSAL_STATE_DIR', '/tmp'))


def _save_counts():
    name = os.environ.get('REHEARSAL_WORKER', socket.gethostname()).replace('@', '_')
    try:
        (_state_dir() / f'replay_{name}_{os.getpid()}.json').write_text(json.dumps(COUNTS, indent=1), encoding='utf-8')
    except OSError as exc:
        _log('could not write counters:', exc)


def _bump(company, key, n=1):
    COUNTS[key] += n
    per = COUNTS['by_company'].setdefault(company or '?', {})
    per[key] = per.get(key, 0) + n
    _save_counts()


def _norm(text):
    return ' '.join((text or '').split())


def load():
    for path in sorted(Path(os.environ['REHEARSAL_REPLAY_DIR']).glob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        FIXTURES[data['company']] = data
    _log('fixtures:', ', '.join(sorted(FIXTURES)))


def _fixture_for(document_id):
    from zelda_api.vector_models import DocumentSource
    row = DocumentSource.objects.filter(id=document_id).values('source_entity', 'filename').first()
    if not row:
        raise LookupError(f'document {document_id} not found')
    fx = FIXTURES.get(row['source_entity'])
    if fx is None:
        fx = next((f for f in FIXTURES.values() if f['deck'] == row['filename']), None)
    if fx is None:
        raise LookupError(f'no rehearsal fixture for document {document_id}; a model call is never made instead')
    return fx


def _reply(fx, call_number):
    if fx['replies']:
        return dict(fx['replies'][min(call_number, len(fx['replies']) - 1)])
    return dict(fx['stored'])


_GROUP = re.compile(r'\[([SCP]\d+(?:\s*,\s*[SCP]\d+)*)\]')


def translate_refs(sections, old_refs, context, claim_ids, company):
    """The reply's citations, renumbered to this run's context: the same statement text, or the mapped claim."""
    by_text = {}
    for item in context.items:
        if item.kind == 'statement':
            by_text.setdefault(_norm(item.statement), []).append(item.ref)
    by_claim = {item.claim_id: item.ref for item in context.items if item.kind == 'claim'}
    table = {}
    for ref, (kind, key) in old_refs.items():
        new = None
        if kind == 'statement' and len(by_text.get(_norm(key), [])) == 1:
            new = by_text[_norm(key)][0]
        elif kind == 'claim' and key in claim_ids:
            new = by_claim.get(claim_ids[key])
        if new:
            table[ref] = new
    tally = dict(translated=0, unmatched=0)

    def group(m):
        out = []
        for r in (r.strip() for r in m.group(1).split(',')):
            if r in table:
                tally['translated'] += table[r] != r
                out.append(table[r])
            else:
                tally['unmatched'] += not r.startswith('P')
                out.append(r)
        return '[' + ', '.join(dict.fromkeys(out)) + ']'
    result = {k: _GROUP.sub(group, v) if isinstance(v, str) else v for k, v in sections.items()}
    _bump(company, 'refs_translated', tally['translated'])
    _bump(company, 'refs_unmatched', tally['unmatched'])
    return result


def _remap(value, ids):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == 'claim_id' and v is not None:
                if v not in ids:
                    raise LookupError(f'recorded check row for claim {v} has no matching new claim')
                out[k] = ids[v]
            elif k == 'claim_ids' and isinstance(v, list):
                out[k] = [ids[x] for x in v]
            else:
                out[k] = _remap(v, ids)
        return out
    if isinstance(value, list):
        return [_remap(v, ids) for v in value]
    return value


def claim_map(recorded_claims, new_claims):
    """Recorded claim id -> new claim id (same category, sentence and page; else whole-sentence containment)."""
    by_key = {(c.category, _norm(c.source_sentence), c.page_number): c.id for c in new_claims}
    ids, missing, contained = {}, [], []
    for c in recorded_claims:
        new = by_key.get((c['category'], _norm(c['source_sentence']), c['page_number']))
        if new is None:
            sentence = _norm(c['source_sentence'])
            candidates = [n.id for n in new_claims if n.category == c['category'] and n.page_number == c['page_number']
                          and n.claimed_value_numeric == c['claimed_value_numeric'] and sentence
                          and sentence in _norm(n.source_sentence)]
            if len(candidates) == 1:
                new = candidates[0]
                contained.append(c['id'])
        if new is None:
            missing.append(c)
        else:
            ids[c['id']] = new
    if len(set(ids.values())) != len(ids):
        raise LookupError('two recorded claims map to one new claim')
    return ids, missing, contained


def install():
    """Start the patches in this process (once). They stay for the life of the process."""
    global _installed
    if _installed:
        return
    _installed = True
    load()
    from django.db.models import JSONField
    from zelda_api import evidence_memo
    from zelda_api.intelligence_pipeline import ZeldaIntelligencePipelineV2
    from zelda_api.truth_delta_engine import TruthDeltaEngine
    from zelda_api.truth_delta_models import ClaimedDatapoint, TruthDeltaReport
    from zelda_api.vector_models import DocumentSource

    def blocked(*args, **kwargs):
        _bump(None, 'blocked_model_clients')
        raise RuntimeError('model call blocked: the rehearsal replays saved fixtures and makes no model calls')

    def memo_reply(self, context, report_date=None, repair=None):
        fx = _fixture_for(context.document_id)
        reply = _reply(fx, 0 if repair is None else 1)
        _bump(fx['company'], 'memo_replies')
        new_claims = list(ClaimedDatapoint.objects.filter(document_id=context.document_id).order_by('id'))
        ids, _, _ = claim_map(fx['claims'], new_claims)
        return translate_refs(reply, fx['old_refs'], context, ids, fx['company'])

    def verify(self, document_id):
        fx = _fixture_for(document_id)
        new_claims = list(ClaimedDatapoint.objects.filter(document_id=document_id).order_by('id'))
        if not new_claims:
            if fx['report'] is not None:
                raise LookupError('the recorded run had a check report; this run extracted no claims')
            return None
        if fx['report'] is None:
            raise LookupError('this run extracted claims; the recorded run had no check report')
        ids, missing, contained = claim_map(fx['claims'], new_claims)
        _bump(fx['company'], 'claims_mapped_by_containment', len(contained))
        if missing:
            raise LookupError(f'{len(missing)} recorded claims have no matching new claim: '
                              + '; '.join(f'{c["category"]} p{c["page_number"]}' for c in missing))
        fields = {f.attname: f for f in TruthDeltaReport._meta.concrete_fields}
        values = {k: v for k, v in fx['report'].items() if k in fields and k not in ('id', 'document_id', 'created_at')}
        for k, v in list(values.items()):
            if isinstance(fields[k], JSONField) and isinstance(v, str):
                values[k] = json.loads(v)
        values['details'] = _remap(values.get('details') or {}, ids)
        _bump(fx['company'], 'checks_replayed', len(values['details'].get('comparison') or []))
        return TruthDeltaReport.objects.create(document_id=document_id, **values)

    fail_company = os.environ.get('REHEARSAL_FAIL_FIRST_COMPANY', '')
    real_sections = evidence_memo.evidence_sections

    def evidence_sections(context):
        if fail_company and getattr(context, 'document_id', 0):
            company = DocumentSource.objects.filter(id=context.document_id).values_list(
                'source_entity', flat=True).first()
            marker = _state_dir() / 'forced_renderer_failure.done'
            if company == fail_company:
                try:
                    fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    fd = None
                if fd is not None:
                    os.write(fd, str(context.document_id).encode())
                    os.close(fd)
                    _bump(company, 'forced_renderer_failures')
                    raise RuntimeError('forced renderer failure (rehearsal): first memo stage for this order')
        return real_sections(context)

    for target in (mock.patch('zelda_api.anthropic_client._client', side_effect=blocked),
                   mock.patch('anthropic.Anthropic', side_effect=blocked),
                   mock.patch.object(ZeldaIntelligencePipelineV2, '_call_claude_for_memo', memo_reply),
                   mock.patch.object(TruthDeltaEngine, 'verify_document', verify),
                   mock.patch.object(evidence_memo, 'evidence_sections', evidence_sections)):
        target.start()
        _patchers.append(target)
    _save_counts()
    _log('installed in pid', os.getpid(), '; forced first renderer failure for:', fail_company or 'none')
