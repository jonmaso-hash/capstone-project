"""Parse a rendered IC Memo (the report page's innerText) into sections, sentences and its evidence list."""
import re
from dataclasses import dataclass, field

SECTIONS = ('Executive Summary', 'Problem & Solution', 'Market Analysis', 'Team Assessment', 'Financial Analysis',
            'Risk Assessment', 'Business Model & Growth Analysis', 'Information Readiness', 'Supported Points',
            'Open Concerns', 'What Would Change the Picture', 'Upside Scenario', 'Base Scenario', 'Downside Scenario',
            'Zelda Advantage', 'Questions for Management', 'Evidence cited')
# Rendered from the records by code (score lines) or the evidence list itself: not memo prose.
NOT_PROSE = ('Information Readiness', 'Evidence cited')
QUESTIONS = 'Questions for Management'

REF_GROUP = re.compile(r'\[((?:[SC]\d+)(?:\s*(?:,|–|-|—)\s*[SC]?\d+)*)\]')
_EVIDENCE = re.compile(r'^\[(?P<ref>[SC]\d+)\]\s+(?P<cat>[^·]+?)\s+·\s+(?P<loc>[^·]*?)\s*·\s+"(?P<quote>.*?)"'
                       r'(?:\s+·\s+source stated in the deck:\s+"(?P<source>.*)")?\s*$')
_FOOTER = re.compile(r'^(?:Support \| Privacy|©|Interlink Foundry LLC is)')


@dataclass
class Record:
    ref: str
    category: str
    location: str
    quote: str
    source: str = ''

    @property
    def is_claim(self):
        return self.ref.startswith('C')


@dataclass
class Sentence:
    section: str
    text: str
    refs: list = field(default_factory=list)

    @property
    def bare(self):
        return re.sub(r'\s{2,}', ' ', REF_GROUP.sub('', self.text)).strip()

    @property
    def is_question(self):
        return (self.section == QUESTIONS or self.text.rstrip().endswith('?')
                or self.text.lstrip().startswith('A reviewer could ask'))


@dataclass
class Memo:
    order: str
    generated_year: str
    sections: dict
    evidence: dict

    def prose_sections(self):
        return {name: text for name, text in self.sections.items() if name not in NOT_PROSE}

    def sentences(self, include_not_prose=False):
        out = []
        for name, text in self.sections.items():
            if name in NOT_PROSE and not include_not_prose:
                continue
            for line in text.splitlines():
                line = re.sub(r'^\s*(?:•|-|\d+\.)\s+', '', line).strip()
                if not line:
                    continue
                for piece in split_sentences(line):
                    out.append(Sentence(name, piece, expand_refs(piece)))
        return out

    @property
    def claim_count(self):
        numbers = [int(r[1:]) for r in self.evidence if r.startswith('C')]
        return max(numbers) if numbers else 0


def expand_refs(text):
    refs = []
    for group in REF_GROUP.finditer(text):
        parts = re.split(r'\s*,\s*', group.group(1))
        for part in parts:
            span = re.split(r'\s*[–—-]\s*', part)
            if len(span) == 2:
                kind = span[0][0]
                start, end = int(span[0][1:]), int(span[1].lstrip('SC'))
                refs.extend(f'{kind}{n}' for n in range(start, end + 1))
            else:
                refs.append(part.strip())
    return list(dict.fromkeys(refs))


def split_sentences(line):
    # Sentence ends at . ! ? followed by space and a capital, quote, bracket or digit; never inside "U.S." or "e.g.".
    pieces = re.split(r'(?<!\bU\.S)(?<!\be\.g)(?<!\bi\.e)(?<=[.!?])\s+(?=[A-Z“"(\[0-9$])', line)
    out = []
    for piece in (p.strip() for p in pieces if p.strip()):
        # A reference group left on its own ("... terms? [S6, C1]") belongs to the sentence before it.
        if out and not REF_GROUP.sub('', piece).strip(' .'):
            out[-1] = f'{out[-1]} {piece}'
        else:
            out.append(piece)
    return out


def clauses(text):
    """A sentence's clauses: split at semicolons and at a dash used as a clause boundary."""
    return [c for c in re.split(r';\s+|\s+[—–]\s+|—', text) if c.strip()]


_ITEM_START = re.compile(r'^(?:•|-\s|\d+\.\s|\[[SC]\d+\]\s+[^·\[\]]{1,40}·|Disclosed:|Missing:|A reviewer could ask:|Score:|'
                         r'What this measures:|How it is calculated:|Present:|Missing or unchecked:|Next evidence|'
                         r'(?:Basics|Figures) disclosed:|Checked:|Order\s|Support \||©|Interlink Foundry)')
_TERMINAL = re.compile(r'[.?!:"”)\]]$')


def unwrap(text):
    """Rejoin a hard-wrapped dump (text extracted from the printed PDF) into one line per paragraph or item.
    A page text dump has one line per paragraph already and is returned unchanged."""
    lines = text.splitlines()
    if sum(1 for line in lines if line.strip() and not _TERMINAL.search(line.strip())) < 60:
        return text
    out = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        # A line ending in a reference group or a bracket ends a sentence only if the next line starts one: "… MRR of
        # $95,000 [C5]" wrapped before "and revenue of … were checked" is one sentence (P10 Harborline PDF).
        # Nor does one ending in a bracket before a line that opens with a citation: "… 2026 ($560,000)" wrapped before
        # "[S4] and full-year 2025 …" (P19 Pallet PDF). A legend line is an item start and stays its own.
        bracketed = out and out[-1].endswith((']', ')')) and re.match(r'[a-z]|\[[SCP]\d+(?:,\s*[SCP]\d+)*\]\s+[a-z(]',
                                                                       line)
        if out and line not in SECTIONS and out[-1] not in SECTIONS and not _ITEM_START.match(line) \
                and (not _TERMINAL.search(out[-1]) or bracketed) \
                or (out and out[-1].endswith('-') and line not in SECTIONS):
            out[-1] = out[-1] + ('' if out[-1].endswith('-') else ' ') + line
        else:
            out.append(line)
    return '\n'.join(out)


def parse(text):
    text = unwrap(text)
    order = re.search(r'Order ([0-9a-f]{8})', text)
    generated = re.search(r'Analysis generated [A-Z][a-z]{2} \d{1,2}, (\d{4})', text)
    sections, current, lines = {}, None, []
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped in SECTIONS:
            if current:
                sections[current] = '\n'.join(lines).strip()
            current, lines = stripped, []
            continue
        if current == 'Evidence cited' and _FOOTER.match(stripped):
            break
        if current:
            lines.append(raw)
    if current:
        sections[current] = '\n'.join(lines).strip()
    evidence = {}
    for line in sections.get('Evidence cited', '').splitlines():
        m = _EVIDENCE.match(line.strip())
        if m:
            evidence[m.group('ref')] = Record(m.group('ref'), m.group('cat').strip(), m.group('loc').strip(),
                                              m.group('quote'), m.group('source') or '')
    return Memo(order.group(1) if order else '', generated.group(1) if generated else '', sections, evidence)
