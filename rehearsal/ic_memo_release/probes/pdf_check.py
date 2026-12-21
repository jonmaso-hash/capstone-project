"""REHEARSAL probe (throwaway container, no network): independent checks on one printed IC Memo PDF.
argv: pdf page_txt company cited_refs_csv deck out_dir. Prints one JSON line:
  opens/pages      pypdf opens the file and counts its pages
  missing_entries  cited refs with no "[ref] ..." evidence entry in the PDF text
  unexpected       word-level differences from the rendered page text other than (a) the screen-only nav, print
                   button and footer, which print CSS hides, and (b) a space a PDF line break puts after a hyphen or dash
  grader_raw       grader verdict on the raw PDF text (informational: ligatures and wrapped lines misread)
  grader_normal    grader verdict after NFKC (ligatures) and rejoining wrapped evidence entries (informational)"""
import difflib
import json
import os
import re
import sys
import unicodedata

pdf, page_txt, company, cited_csv, deck, out = sys.argv[1:7]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'grader'))
sys.path.append('/app')
res = {'deck': deck}
try:
    from pypdf import PdfReader
    reader = PdfReader(pdf)
    raw = '\n'.join(p.extract_text() or '' for p in reader.pages)
    res.update(opens=True, pages=len(reader.pages), bytes=os.path.getsize(pdf))
except Exception as exc:  # noqa: BLE001
    print(json.dumps(dict(res, opens=False, error=f'{type(exc).__name__}: {exc}'[:300])))
    sys.exit(0)

ENTRY = re.compile(r'^\[[SCP]\d+\] ')
lines, joined, i = unicodedata.normalize('NFKC', raw).splitlines(), [], 0
while i < len(lines):
    line = lines[i]
    if ENTRY.match(line):   # an entry wrapped inside its quoted statement: join until the quotes balance
        while line.count('"') % 2 and i + 1 < len(lines) and not ENTRY.match(lines[i + 1]):
            i += 1
            line = line + ' ' + lines[i].strip()
    joined.append(line)
    i += 1
normal = '\n'.join(joined) + '\n'
open(os.path.join(out, f'{deck}.pdf.normal.txt'), 'w', encoding='utf-8').write(normal)
cited = [r for r in cited_csv.split(',') if r]
res['cited'] = len(cited)
res['missing_entries'] = [r for r in cited if not re.search(r'^\[' + re.escape(r) + r'\] \S', normal, re.M)]
res['company_in_pdf'] = company in re.sub(r'\s+', ' ', normal)


def words(text):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', text)).strip().split(' ')


SCREEN_ONLY = ('Skip to content', 'Print / Save as PDF', 'Support | Privacy')
a, b = words(open(page_txt, encoding='utf-8').read()), words(raw)
sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
allowed, unexpected = [], []
for op, i1, i2, j1, j2 in sm.get_opcodes():
    if op == 'equal':
        continue
    sa, sb = ' '.join(a[i1:i2]), ' '.join(b[j1:j2])
    if op == 'delete' and sa.startswith(SCREEN_ONLY):
        allowed.append(f'screen-only: {sa[:40]}')
    elif op == 'replace' and sb.replace('- ', '-').replace('– ', '–').replace('— ', '—') == sa:
        allowed.append(f'line break: {sb[:40]}')
    else:
        unexpected.append([op, sa[:160], sb[:160]])
res.update(page_words=len(a), pdf_words=len(b), allowed_differences=len(allowed), unexpected=unexpected[:10],
           unexpected_count=len(unexpected))

import grade  # noqa: E402
for name, text in (('grader_raw', raw), ('grader_normal', normal)):
    memo, findings, verdict = grade.grade_text(deck, text)
    res[name] = {'verdict': verdict, 'fail_findings': [f'{f.check} [{f.section}] {f.detail}'[:200]
                                                      for f in findings if f.severity == grade.checks.FAIL]}
print(json.dumps(res))
