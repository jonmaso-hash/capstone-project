"""REHEARSAL probe (throwaway container, no network): PDF -> text -> the offline IC Memo grader (528b140).
argv: pdf deck out_dir. Writes <deck>.txt and <deck>.grade.txt (the grader's own report); prints one JSON line."""
import contextlib
import io
import json
import os
import sys

from pypdf import PdfReader

pdf, deck, out = sys.argv[1:4]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'grader'))
sys.path.append('/app')
import grade  # noqa: E402

reader = PdfReader(pdf)
text = '\n'.join(p.extract_text() or '' for p in reader.pages)
txt = os.path.join(out, f'{deck}.txt')
open(txt, 'w', encoding='utf-8').write(text)
report = io.StringIO()
with contextlib.redirect_stdout(report):
    try:
        grade.main(['grade', deck, txt])
    except SystemExit:
        pass
open(os.path.join(out, f'{deck}.grade.txt'), 'w', encoding='utf-8').write(report.getvalue())
memo, findings, verdict = grade.grade_text(deck, text)
fails = [f'{f.check} [{f.section}] {f.detail}'[:240] for f in findings if f.severity == grade.checks.FAIL]
print(json.dumps({'deck': deck, 'verdict': verdict, 'pages': len(reader.pages), 'chars': len(text),
                  'findings': len(findings), 'fail_findings': fails}))
