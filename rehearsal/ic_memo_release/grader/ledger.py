"""Fact ledger (P1, offline): what one order's saved extraction and verification records establish.

Input is a records snapshot (`snapshot_from_db` reads a fixture database read-only; `snapshots/*.json` are saved
copies). Output is a plain, deterministic dict:

- facts: one per figure a record states, with its metric, value, unit, period, kind (actual / target / plan),
  qualifiers, slide citation, stated source and recorded check outcome. ARR and MRR are run-rate metrics, kept apart
  from period revenue; a target never becomes an actual; a figure no check covered is "unchecked", kept apart from a
  check that ran and was inconclusive.
- statements: records with no figure (team, product, a deck's own statement of what it does not include).
- gaps: each disclosure topic the records do not cover, classed as
    confirmed       the deck itself says it is not included (a record states the absence),
    not_found       neither the records nor the deck's text layer state it (or the text names it without a figure);
                    a text-layer search alone leaves the disclosure status uncertain (P2),
    extraction_miss the fixture answer key identifies a deck statement the records do not hold,
    unknown         the deck text mentions the topic with a figure but no record covers it and no key settles it.
- uncovered_lines: deck text lines (slide titles left out) that no record holds: extraction failures, found without
  any answer key.
- calculations: a figure computed from compatible inputs with its basis shown, or, where the records do not
  establish that basis (unequal periods, run-rate vs period revenue, list price vs actual revenue, a target vs an
  actual), a neutral reconciliation question with no derived figure in it.
- qa (with an answer key): required key facts the records miss. Any is an end-to-end QA failure, whatever the memo.

The keyless ledger is zelda_api/evidence_memo/ledger.py (the app runs it); this module adds the fixture
snapshot reader, the answer-key view (extraction_miss gaps, qa) and the readable rendering.
No model calls, no network, no writes. Standard library only.
"""
import json
import os
import re
import sqlite3
import sys

# The ledger, renderer and figure parser run in the app (zelda_api/evidence_memo); the grader adds only what needs an
# answer key or a saved memo. The repository root goes last on the path, so no grader module is shadowed.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

from zelda_api.evidence_memo import ledger as _core  # noqa: E402

globals().update({k: v for k, v in vars(_core).items() if not k.startswith('__')})


# ---------------------------------------------------------------------------------------------------------------
# Snapshot: the order's records, read-only. Only the analysis document's statements, claims, check results and the
# deck's text layer are read; nothing about the buyer or the checkout.


def snapshot_from_db(db_path, order_prefix):
    db = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        row = db.execute('SELECT id, analysis_document_id FROM billing_zeldaorder WHERE replace(id, "-", "") LIKE ?',
                         (order_prefix.replace('-', '') + '%',)).fetchone()
        if not row or row[1] is None:
            raise LookupError(f'order {order_prefix} has no analysis document in {db_path}')
        doc = row[1]
        columns = {r[1] for r in db.execute('PRAGMA table_info(zelda_api_intelligenceinsight)')}
        source_col = 'stated_source' if 'stated_source' in columns else 'NULL'
        statements = []
        for sid, category, text, source in db.execute(
                f'SELECT id, category, insight_text, {source_col} FROM zelda_api_intelligenceinsight '
                'WHERE document_id = ? ORDER BY id', (doc,)):
            pages = sorted({p for (p,) in db.execute(
                'SELECT c.page_number FROM zelda_api_intelligenceinsight_source_chunks s JOIN zelda_api_documentchunk c '
                'ON c.id = s.documentchunk_id WHERE s.intelligenceinsight_id = ? AND c.page_number IS NOT NULL', (sid,))})
            statements.append(dict(id=sid, category=category or '', text=text or '', stated_source=source, pages=pages))
        claims = [dict(id=cid, category=cat or '', value=value, period_kind=kind or '', page=page, sentence=sentence or '')
                  for cid, cat, value, kind, page, sentence in db.execute(
                      'SELECT id, category, claimed_value_numeric, period_kind, page_number, source_sentence '
                      'FROM zelda_api_claimeddatapoint WHERE document_id = ? ORDER BY id', (doc,))]
        report = db.execute('SELECT details, engine_version FROM zelda_api_truthdeltareport WHERE document_id = ? '
                            'ORDER BY created_at DESC, id DESC LIMIT 1', (doc,)).fetchone()
        checks, engine, sources = [], None, {}
        if report:
            details = json.loads(report[0] or '{}')
            engine, sources = report[1], details.get('source_diagnostics', {})
            checks = sorted((dict(claim_id=r.get('claim_id'), state=r.get('zelda_state'), reason=r.get('zelda_reason'))
                             for r in details.get('comparison', [])), key=lambda c: (c['claim_id'] is None, c['claim_id']))
        deck_text = db.execute('SELECT raw_text_full FROM zelda_api_documentsource WHERE id = ?', (doc,)).fetchone()[0]
        return dict(order=row[0].replace('-', '')[:8], stated_source_recorded=source_col != 'NULL',
                    statements=statements, claims=claims, checks=checks, check_engine=engine, check_sources=sources,
                    deck_text=deck_text or '')
    finally:
        db.close()


# ---------------------------------------------------------------------------------------------------------------
# The ledger, with the answer key's view


# Footer text of the fixture decks, for tests that read the deck HTML (the app's ledger drops any running line).
_FOOTER = re.compile(r'Fictional company|^Slide \d+$|\bSlide \d+\s*$', re.I)


def build(snapshot, key=None):
    """The app's ledger; with a key, a gap the key shows the deck states is an extraction_miss, and qa is added."""
    ledger = _core.build(snapshot)
    if not key:
        return ledger
    texts = [f'{st["text"]} {st["stated_source"] or ""}' for st in snapshot['statements']]
    facts = [dict(id=k['id'], slide=k['slide'], deck_text=k['deck_text'], required=bool(k.get('required')),
                  known_extraction_miss=bool(k.get('known_extraction_miss')),
                  recorded=any(re.search(k.get('record_pattern', k['pattern']), t, re.I) for t in texts))
             for k in key['facts']]
    missed = [k for k in facts if not k['recorded']]
    vocab = {t[0]: t[3] for t in TOPICS}
    for gap in ledger['gaps']:
        key_miss = [f for f in missed if re.search(vocab[gap['topic']], f['deck_text'], re.I)]
        if gap['status'] != 'confirmed' and key_miss:
            topic, label = gap['topic'], gap['label']
            gap.clear()
            gap.update(topic=topic, label=label, status='extraction_miss',
                       basis='fixture answer key: the deck states it, no record holds it',
                       slides=sorted({f['slide'] for f in key_miss}), evidence='; '.join(f['deck_text'] for f in key_miss),
                       key_facts=[f['id'] for f in key_miss])
    required = [k for k in missed if k['required']]
    ledger['qa'] = dict(
        verdict='FAIL' if required else 'PASS',
        required_missed=[dict(id=k['id'], slide=k['slide'], deck_text=k['deck_text']) for k in required],
        other_missed=[dict(id=k['id'], slide=k['slide'], deck_text=k['deck_text'],
                           known_extraction_miss=k['known_extraction_miss']) for k in missed if not k['required']])
    return ledger


# ---------------------------------------------------------------------------------------------------------------
# Readable rendering


def _check_text(check):
    if check['status'] == 'unchecked':
        return 'unchecked'
    if check['status'] == 'not_run':
        return f'claim {check["claim"]}: no result recorded'
    return f'checked (claim {check["claim"]}): {check["outcome"]} [{check["state"]}/{check["reason"]}]'


def _source_text(source):
    return {'stated': lambda: f'stated: "{source["text"]}"', 'none_stated': lambda: 'none stated',
            'not_recorded': lambda: 'not recorded (older extraction)'}[source['status']]()


def render(ledger, title=''):
    out = [f'### {title or ledger["order"]}', '',
           f'Records: {ledger["records"]["statements"]} statements, {ledger["records"]["claims"]} claims, '
           f'{ledger["records"]["checks"]} check results ({ledger["records"]["check_engine"] or "no check report"}).', '',
           '| id | metric | value | unit | period | kind | qualifiers | slide | stated source | check |',
           '|---|---|---|---|---|---|---|---|---|---|']
    for f in ledger['facts']:
        detail = f' ({f["detail"]})' if f['detail'] else ''
        basis = '' if f['metric_basis'] == 'deck words' else ' (from extraction category)'
        out.append(f'| {f["id"]} | {f["metric"]}{detail}{basis} | {f["value_text"]} | {f["unit"]} | {period_text(f["period"])} '
                   f'| {f["kind"]} | {", ".join(f["qualifiers"]) or "-"} | {",".join(map(str, f["slides"])) or "?"} '
                   f'| {_source_text(f["stated_source"])} | {_check_text(f["check"])} |')
    if ledger['statements']:
        out += ['', 'Statements without a figure:', '']
        out += [f'- {s["id"]} [{s["category"]}, slide {",".join(map(str, s["slides"])) or "?"}]'
                f'{" (disclosed absence)" if s["kind"] == "disclosed_absence" else ""}: {s["text"]}'
                for s in ledger['statements']]
    out += ['', 'Disclosure gaps:', '', '| topic | status | basis | slides | deck evidence |', '|---|---|---|---|---|']
    out += [f'| {g["label"]} | {g["status"]} | {g["basis"]} | {",".join(map(str, g["slides"])) or "-"} | '
            f'{g["evidence"] or "-"} |' for g in ledger['gaps']]
    if ledger.get('uncovered_lines'):
        out += ['', 'Deck text lines no record holds (extraction failures, found without a key):', '']
        out += [f'- slide {u["slide"]}: {u["line"]}' + (' (routine: kept out of the memo)' if u.get('routine') else '')
                for u in ledger['uncovered_lines']]
    out += ['', 'Calculations:', '']
    for c in ledger['calculations']:
        if c['status'] == 'computed':
            value = _money(c['value']) if c['unit'] == 'USD' or c['unit'] == 'USD per year' else f'{c["value"]} {c["unit"]}'
            out.append(f'- {c["id"]} {c["relation"]} ({", ".join(c["inputs"])}): **{value}**; basis: {c["basis"]}')
        else:
            out.append(f'- {c["id"]} {c["relation"]} ({", ".join(c["inputs"])}): question ({c["reason"]}): '
                       f'"{c["question"]}"')
    if 'qa' in ledger:
        qa = ledger['qa']
        out += ['', f'Extraction against the answer key: **{qa["verdict"]}**'
                + (' (required facts missed: ' + '; '.join(f'slide {m["slide"]} "{m["deck_text"]}"' for m in qa['required_missed'])
                   + ')' if qa['required_missed'] else '')]
        if qa['other_missed']:
            out.append('Other key facts with no record: ' + '; '.join(
                f'slide {m["slide"]} "{m["deck_text"]}"' + (' (known, out of scope)' if m['known_extraction_miss'] else '')
                for m in qa['other_missed']))
    return '\n'.join(out) + '\n'
