"""P2 prototype (offline, opt-in): renders the evidence-bearing parts of an IC Memo from the P1 fact ledger.

Rendered from the ledger: Financial Analysis, Supported Points (source attribution), Open Concerns (disclosure gaps
and extraction failures), What Would Change the Picture, the Disclosed and Missing lines of the three scenarios, Zelda
Advantage (verification outcomes) and Questions for Management (premises from the ledger only). The other sections
of the saved memo are kept as they are, so old and new can be compared side by side.

The renderer reads the ledger built WITHOUT an answer key and the saved memo's evidence list (for its reference
numbers). It never reads a key: company-specific facts in the keys cannot reach the output. The renderer itself is
zelda_api/evidence_memo/renderer.py (the app runs it behind ZELDA_IC_MEMO_EVIDENCE_RENDERER); this module
adds the saved memo's reference numbers and splices the sections into the saved memo, for `grade.py prototype`. No model calls, no network, no writes.
"""
import os
import re
import sys

# The ledger, renderer and figure parser run in the app (zelda_api/evidence_memo); the grader adds only what needs an
# answer key or a saved memo. The repository root goes last on the path, so no grader module is shadowed.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

import memo as memo_mod  # noqa: E402
from zelda_api.evidence_memo import renderer as _core  # noqa: E402

globals().update({k: v for k, v in vars(_core).items() if not k.startswith('__')})


class Refs:
    """Reference numbers: the saved memo's evidence list, extended with any record it does not list."""

    def __init__(self, memo, snapshot):
        self.evidence = memo.evidence
        self.lines, self.by_record, self.by_claim = [], {}, {}
        statements = [(ref, r) for ref, r in memo.evidence.items() if not r.is_claim]
        claims = [(ref, r) for ref, r in memo.evidence.items() if r.is_claim]
        next_s = max([int(ref[1:]) for ref, _ in statements] or [0]) + 1
        next_c = max([int(ref[1:]) for ref, _ in claims] or [0]) + 1
        for st in snapshot['statements']:
            ref = next((ref for ref, r in statements if _norm(r.quote) == _norm(st['text'])), None)
            if ref is None:
                ref, next_s = f'S{next_s}', next_s + 1
                source = f' · source stated in the deck: "{st["stated_source"]}"' if st.get('stated_source') else ''
                page = f'page {st["pages"][0]}' if st['pages'] else 'page unknown'
                self.lines.append(f'[{ref}] {st["category"]} · {page} · "{st["text"]}"{source}')
            self.by_record[st['id']] = ref
        for claim in snapshot.get('claims', []):
            ref = next((ref for ref, r in claims if r.category.strip() == claim['category']
                        and r.quote and (_norm(r.quote) in _norm(claim['sentence'])
                                         or _norm(claim['sentence']) in _norm(r.quote))), None)
            if ref is None:
                ref, next_c = f'C{next_c}', next_c + 1
                self.lines.append(f'[{ref}] {claim["category"]} · page {claim["page"]} · "{claim["sentence"]}"')
            self.by_claim[claim['id']] = (ref, claim['category'])

    def s(self, fact_or_records):
        records = fact_or_records['records'] if isinstance(fact_or_records, dict) else fact_or_records
        return sorted({self.by_record[r] for r in records}, key=lambda x: int(x[1:]))

    def group(self, refs):
        return f'[{", ".join(refs)}]' if refs else ''


def render(old_text, led, snapshot):
    """The saved memo with the ledger-rendered sections in place of the generated ones."""
    text = memo_mod.unwrap(old_text)
    memo = memo_mod.parse(text)
    renderer = Renderer(led, snapshot, Refs(memo, snapshot))
    bodies = renderer.sections()
    heading = re.compile(r'^(' + '|'.join(re.escape(s) for s in memo_mod.SECTIONS) + r')\s*$', re.M)
    marks = list(heading.finditer(text))
    out, cursor = [], 0
    for i, m in enumerate(marks):
        name = m.group(1)
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.append(text[cursor:m.end()])
        body = text[m.end():end]
        if name in bodies:
            body = '\n\n' + bodies[name] + '\n\n'
        elif name == 'Evidence cited' and renderer.refs.lines:
            tail = re.search(r'\n\s*\n(?!\[[SC]\d+\])', body.lstrip('\n'))
            listing = body.lstrip('\n')
            cut = tail.start() if tail else len(listing)
            body = '\n\n' + listing[:cut].rstrip('\n') + '\n' + '\n'.join(renderer.refs.lines) + listing[cut:]
        out.append(body)
        cursor = end
    return ''.join(out) + text[cursor:]
