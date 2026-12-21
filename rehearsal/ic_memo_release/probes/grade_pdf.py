"""REHEARSAL probe (throwaway container, no network): grade one IC Memo with the offline grader (528b140).
argv: input deck out_dir. The input is either the saved browser page text (.txt, the grader's designed input: graded
as it is) or a PDF (its extracted text is written to <deck>.txt first). Writes <deck>.<kind>.grade.txt (the grader's
own report); prints one JSON line."""
import contextlib
import io
import json
import os
import sys

src, deck, out = sys.argv[1:4]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'grader'))
sys.path.append('/app')
import grade  # noqa: E402

if src.endswith('.txt'):
    kind, pages, txt = 'page', None, src
    text = open(src, encoding='utf-8').read()
else:
    from pypdf import PdfReader
    reader = PdfReader(src)
    kind, pages = 'pdf', len(reader.pages)
    text = '\n'.join(p.extract_text() or '' for p in reader.pages)
    txt = os.path.join(out, f'{deck}.txt')
    open(txt, 'w', encoding='utf-8').write(text)
report = io.StringIO()
with contextlib.redirect_stdout(report):
    try:
        grade.main(['grade', deck, txt])
    except SystemExit:
        pass
open(os.path.join(out, f'{deck}.{kind}.grade.txt'), 'w', encoding='utf-8').write(report.getvalue())
memo, findings, verdict = grade.grade_text(deck, text)
fails = [f'{f.check} [{f.section}] {f.detail}'[:240] for f in findings if f.severity == grade.checks.FAIL]
review = [f'{f.check} [{f.section}] {f.detail}'[:200] for f in findings if f.severity == 'REVIEW']
print(json.dumps({'deck': deck, 'input': kind, 'verdict': verdict, 'pages': pages, 'chars': len(text),
                  'evidence_entries': len(memo.evidence), 'findings': len(findings), 'fail_findings': fails,
                  'review_findings': review}))
