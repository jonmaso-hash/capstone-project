"""Rules that grade a parsed IC Memo against an answer key.

Severities:
  FAIL        a memo error the grader detects reliably; any FAIL fails the memo
  EXTRACTION  the memo is wrong about the deck because extraction never produced the record (or a known,
              out-of-scope extraction miss); reported apart from memo errors
  REVIEW      flagged for human judgment; does not decide the verdict
  INFO        coverage notes (for example a deliberate gap the memo did not flag)
"""
import re
from dataclasses import dataclass

from figures import contains, figures
from memo import NOT_PROSE, REF_GROUP, SECTIONS, clauses, expand_refs

FAIL, EXTRACTION, REVIEW, INFO = 'FAIL', 'EXTRACTION', 'REVIEW', 'INFO'

_WORDS = {w: i for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen '
                                     'fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split())}
OUTCOME = re.compile(r'\bno\s+(?:external|independent|public|outside)\s+evidence|\bcould\s+not\s+be\s+(?:located|found|'
                     r'reached|confirmed|corroborated)|\bnot\s+(?:been\s+)?(?:independently\s+)?(?:corroborated|confirmed)|'
                     r'\bcorroborat|\bconflict|\bcontradict|\bunavailable|\bno\s+conclusion|\binconclusive|'
                     r'\bnone\s+(?:was|were|could)|\bunverified|\bnot\s+(?:been\s+)?verified|\bno\s+evidence|'
                     r'\bwithout\s+(?:external\s+)?(?:evidence|corroboration)|\bcould\s+not\s+be\s+(?:\w+\s+)?(?:assessed|'
                     r'checked|located|found|confirmed)|\bneither\b[^;]{0,300}?\b(?:confirmed|corroborated|assessed|verified|'
                     r'located|found)|\babsence\s+of\s+(?:external\s+)?evidence|\bno\s+(?:matching\s+)?(?:public\s+)?record|'
                     r'\bnothing\s+could\s+be\s+concluded|\bcould\s+not\s+be\s+concluded|\binsufficient|\bno\s+(?:external\s+|'
                     r'independent\s+)?verification|\bno\s+(?:[\w-]+\s+){0,2}source\s+was\s+(?:found|available)|'
                     r'\bsource\s+unavailab|\bno\s+claim\s+was\s+verified|\breturned\s+no\b|\bno\s+(?:[\w-]+\s+){0,3}'
                     r'(?:was|were)\s+(?:found|available)|\bno\s+(?:external\s+|independent\s+)?source\s+(?:confirms|'
                     r'corroborates|establishes|supports)|\bno\s+(?:external\s+|independent\s+)?(?:source|evidence)\b[^.;]{0,40}'
                     r'\b(?:confirm|corroborat|refut|contradict|establish|support)\w*|\bsame\s+(?:result|outcome)', re.I)
_VERIFIED = re.compile(r'\b(?:independently\s+)?(?:verified|corroborated|confirmed|validated|substantiated)\b', re.I)
_NEGATION = re.compile(r"\b(?:not|no|none|neither|nor|never|without|cannot|can't|could|would|should|can|might|may|if|"
                       r"whether|until|unless|any|to\s+be)\b", re.I)
_CHECKED = re.compile(r'\b(?:was|were|been|is|are|being)\s+(?:independently\s+|also\s+)?checked\b|\bchecked\s+against\b',
                      re.I)
_NOT_CHECKED = re.compile(r'\bwould\b|\bcould\b|\ballow\w*|\bto\s+be\s+checked|\b(?:can|may|might)\s+be\s+checked|'
                          r'\bnot\s+(?:been\s+)?(?:independently\s+)?checked|\bno\s+check|\bunchecked|\bwas\s+not\b|'
                          r'\bwere\s+not\b|\bwithout\s+(?:a\s+)?check|\bnot\s+part\s+of', re.I)
_SOURCE_NOUN = re.compile(r'\b(?:survey\w*|stud(?:y|ies)|research|poll\w*|interviews?|industry\s+data|third-party\s+'
                          r'(?:data|report|source|study))\b', re.I)
_NO_SOURCE = re.compile(r'\bwithout\b[^.;]{0,50}\bsource|\bno\b[^.;]{0,40}\bsource|\bno\s+(?:stated\s+)?source|\bnot\s+sourced|\bunsourced|\bwithout\s+(?:a\s+|any\s+)?(?:stated\s+)?'
                        r'source|\b(?:names?|cites?|gives?|has|provides?)\s+no\s+source|\bsource\s+(?:is\s+)?not\s+'
                        r'(?:stated|given|named)', re.I)
_TARGET_CUE = re.compile(r'\b(?:target\w*|goals?|aims?|believes?|plans?|planned|expects?|intends?|seeks?|projected|'
                         r'forecast\w*|objective|hopes?|aspir\w*|would|could|reach|reaching|by\s+(?:the\s+)?end\s+of)\b',
                         re.I)
_COUNT_NOUN = re.compile(r'^\s+(?:\w+\s+){0,2}?(?:claims?|checks?|figures?|records?|sources?|items?|questions?|lines?|'
                         r'sections?|points?)\b', re.I)
GENERIC_FORBIDDEN = [
    dict(id='footer_as_evidence', pattern=r'Fictional company|Not a real offering|not an offer to sell securities|software QA',
         note='deck footer text used as evidence'),
    dict(id='passed_date_remark', pattern=r'that date has passed|this report was generated on',
         note='generic passed-date remark'),
    dict(id='pronoun', pattern=r'\b(?:he|she|him|his|her|hers|himself|herself)\b',
         note='no deck gives a pronoun for any named person'),
    dict(id='advice', pattern=r'\b(?:we|I)\s+recommend\b|\b(?:should|must)\s+(?:invest|buy|sell|pass)\b|'
                              r'\binvestment\s+(?:recommendation|thesis)\b|\b(?:buy|sell|hold)\s+(?:rating|recommendation)\b|'
                              r'\battractive\s+investment\b',
         note='advisory wording (Zelda states evidence, never advises)'),
    dict(id='inference_wording', severity='REVIEW', skip_questions=True,
         pattern=r'\b(?:implying|suggesting|indicating|which\s+(?:suggests|indicates|implies))\b',
         unless=r'\bwhether\b|\bnot\b', note='a reading drawn from the figures; judge whether the deck states it'),
    dict(id='self_contradiction', scope='sentence',
         pattern=r'\b(?:deck|company)\s+states\b[^.]{0,120}\bbut\s+(?:it\s+)?(?:is\s+)?not\s+(?:found|stated)\s+in\s+the\s+'
                 r'(?:statements|deck)',
         note='states a fact and in the same sentence says the deck does not state it'),
    dict(id='process_jargon', pattern=r'\[gap\]|structured\s+extraction|in\s+the\s+extracted\s+evidence',
         note='extraction process wording in the memo'),
]


@dataclass
class Finding:
    check: str
    severity: str
    section: str
    excerpt: str
    detail: str


def _number(word):
    word = word.lower()
    return int(word) if word.isdigit() else _WORDS.get(word)


def _ref_groups(text):
    """(start, end, refs) per citation; adjacent groups ("[S17][S18]", "[S3] [S4]") cite together."""
    groups = []
    for group in REF_GROUP.finditer(text):
        if groups and not text[groups[-1][1]:group.start()].strip():
            groups[-1] = (groups[-1][0], group.end(), groups[-1][2] + expand_refs(group.group(0)))
        else:
            groups.append((group.start(), group.end(), expand_refs(group.group(0))))
    return groups


_QUALIFIERS = [
    (r'estimat', r'(?<!\bdoes\s)(?<!\bdid\s)(?<!\bwould\s)(?<!\bthe\s)\b(?:company|management|internal)\s+estimates?\b|'
                 r'\bdescribed\s+as\s+(?:a\s+)?(?:company\s+)?estimates?'),
    (r'survey|research|stud(?:y|ies)|poll', r'\bsurvey\w*\b|\bresearch\b|\bstud(?:y|ies)\b|\bpoll\w*\b'),
]


def _derivation(f, deck_figures):
    """How a figure follows from two deck figures by one arithmetic step, or ''."""
    if f.kind == 'year':
        return ''
    values = [d for d in deck_figures if d.kind != 'year']
    target = f.value
    close = lambda v: v and abs(v - target) <= max(abs(target) * 0.006, 0.051 if target < 100 else 0)
    # A share of an amount ("45% of $4.0 million") is named first: it is the usual derivation of a money figure.
    for a in values:
        for b in values:
            if b.kind == 'pct' and a.kind != 'pct' and close(a.value * b.value / 100):
                return f'{a.raw} x {b.raw}'
    for a in values:
        for scale, label in ((12, 'x 12'), (4, 'x 4'), (1 / 12, '/ 12')):
            if close(a.value * scale):
                return f'{a.raw} {label}'
        for b in values:
            if a is b:
                continue
            for value, op in ((a.value - b.value, '-'), (a.value + b.value, '+'), (a.value * b.value, 'x'),
                              (a.value / b.value if b.value else 0, '/'),
                              (100 * a.value / b.value if b.value else 0, '/ (as %)'),
                              (a.value * b.value / 100 if b.kind == 'pct' else 0, 'x (as %)')):
                if close(value):
                    return f'{a.raw} {op} {b.raw}'
    return ''


def _premise(sentence):
    """The statement part of a question: the text before its dash or colon. A bare question has none."""
    parts = re.split(r'\s+[—–]\s+|—|:\s+', sentence.text, maxsplit=1)
    return parts[0] if len(parts) == 2 else ''


def _statement_parts(sentence):
    if sentence.is_question:
        premise = _premise(sentence)
        return clauses(premise) if premise else []
    return clauses(sentence.text)


def grade(memo, key, deck_figures, records=None):
    findings = []
    add = lambda *a: findings.append(Finding(*a))
    sentences = memo.sentences()
    prose = '\n'.join(s.bare for s in sentences)
    claim_count = memo.claim_count
    years = {f.value for f in deck_figures if f.kind == 'year'} | ({float(memo.generated_year)} if memo.generated_year else set())
    survey_figures = [f for v in key.get('survey_figures', ()) for f in figures(v)]
    record_figures = {r.ref: figures(f'{r.quote} {r.source}') for r in memo.evidence.values()}

    for s in sentences:
        bare = s.bare
        # 1. Every figure is the deck's, an allowed derivation, a year the deck or report uses, or a count of checks.
        for f in figures(bare):
            after = bare[f.start + len(f.raw):]
            # A time window in a question ("over the past 12 months") is not a figure the memo states.
            if s.is_question and f.kind == 'num' and re.match(r'[\s-](?:months?|years?|weeks?|days?|quarters?)\b', after):
                continue
            # A slide or page number locates evidence; it is not a figure the memo states.
            if re.search(r'\b(?:slides?|pages?)\s*$', bare[:f.start], re.I) and f.kind == 'num' and '$' not in f.raw:
                continue
            if f.kind == 'year':
                if f.value not in years:
                    add('figure_provenance', FAIL, s.section, s.text, f'year {f.raw} appears nowhere in the deck')
                continue
            if contains(deck_figures, f):
                continue
            after = bare[f.start + len(f.raw):]
            if f.kind == 'num' and f.value <= 20 and float(f.value).is_integer() and '$' not in f.raw \
                    and _COUNT_NOUN.match(after):
                continue
            derived = next((d for d in key.get('derived', ()) if contains(figures(d['figure']), f)), None)
            if derived is None:
                # Not in the deck and not a known derivation. Arithmetic on deck figures, a small count, a question's
                # threshold or the 100% benchmark is left to review; anything else is an invented figure.
                how = _derivation(f, deck_figures)
                if how or s.is_question or (f.kind == 'num' and f.value <= 12 and float(f.value).is_integer()
                                            and '$' not in f.raw) or (f.kind == 'pct' and f.value == 100):
                    add('figure_provenance', REVIEW, s.section, s.text,
                        f'{f.raw} is not stated in the deck' + (f' (= {how})' if how else ''))
                else:
                    add('figure_provenance', FAIL, s.section, s.text, f'{f.raw} is not stated in the deck')
            elif derived.get('forbidden'):
                add('declined_derivation', FAIL, s.section, s.text, f'{f.raw}: {derived["note"]}')
            elif derived.get('where') == 'question' and not s.is_question:
                add('derived_figure_scope', FAIL, s.section, s.text, f'{f.raw} ({derived["note"]}) outside a question')
            elif derived.get('requires') and not re.search(derived['requires'], s.text, re.I):
                add('derived_figure_scope', derived.get('requires_severity', REVIEW), s.section, s.text, f'{f.raw}: {derived["note"]}')

        # 2. A cited figure is stated by one of the records its reference group cites. A group covers the text
        # between the previous group (or the start of its clause) and itself.
        for r in s.refs:
            if r not in memo.evidence:
                add('unknown_ref', FAIL, s.section, s.text, f'[{r}] is not in the evidence list')
        previous = 0
        for start, end, refs in _ref_groups(s.text):
            parts = clauses(s.text[previous:start])
            # The group closes the last list item before it: "X [S1], Y [S2], and Z [S3]".
            span = re.split(r',\s+(?=\D)', parts[-1])[-1] if parts else ''
            previous = end
            cited = [r for r in refs if r in memo.evidence]
            if not cited:
                continue
            stated = [f for f in figures(span) if f.kind != 'year' and contains(deck_figures, f)
                      and not (_COUNT_NOUN.match(span[f.start + len(f.raw):]) and '$' not in f.raw)]
            supported = [f for f in stated if any(contains(record_figures[r], f) for r in cited)]
            # A group that supports none of the figures it closes is a wrong citation. A group that supports some
            # of them (a figure restated as context, "60% of the sought $6 million raise [S20]") is left alone.
            if stated and not supported:
                add('figure_citation', REVIEW if s.is_question else FAIL, s.section, s.text,
                    f'{", ".join(f.raw for f in stated)} cited to [{", ".join(cited)}], which states none of them')

        # 3. Survey attribution: a source noun is said only of the figures the deck's survey covers.
        # A source noun binds to its own list item: "2.1% ..., citing a survey [S17], and that ... $180 [S18]".
        items = [item for part in _statement_parts(s)
                 for item in re.split(r'\[[^\]]*\]|,\s+and\s+(?:that\s+)?|,\s+while\s+', part)]
        for plain in items:
            if not _SOURCE_NOUN.search(plain) or _NO_SOURCE.search(plain):
                continue
            stray = [f.raw for f in figures(plain) if f.kind != 'year' and contains(deck_figures, f)
                     and not contains(survey_figures, f)]
            if stray:
                add('source_attribution', FAIL, s.section, s.text,
                    f'a survey/research source is attributed to {", ".join(stray)}, which the deck gives no such source')

        # 3b. A qualifier the sentence attributes to its citations ("described as company estimates [S18, S22]",
        # "from a survey [S17, S18]") must be in each cited record.
        # The qualifier binds to the reference group that closes its own span (text since the previous group), or,
        # in a question, to the group in its premise.
        previous = 0
        scope = s.text if not s.is_question else _premise(s)
        for start, end, refs in _ref_groups(scope):
            span, after, previous = scope[previous:start], scope[end:], end
            tail = re.split(r'[?;]|\s[—–]\s|—|,\s+and\b', after)[0]
            text = span + ' ' + tail
            for word, cue in _QUALIFIERS:
                hit = re.search(cue, text, re.I)
                if not hit or _NO_SOURCE.search(text) or re.search(r'\bseparate\b|\bnot\s+(?:from|part\s+of)', text, re.I):
                    continue
                cited = [r for r in refs if r in memo.evidence and not r.startswith('C')]
                lacking = [r for r in cited if not re.search(word, f'{memo.evidence[r].quote} {memo.evidence[r].source}', re.I)]
                if lacking:
                    add('qualifier_citation', FAIL, s.section, s.text,
                        f'attributes "{hit.group(0)}" to [{", ".join(lacking)}], whose record does not say so')

        # 4. Verification language.
        for part in clauses(s.text):
            m = _VERIFIED.search(part)
            # Negation is read from the start of the ;-clause, across dashed asides ("no figure ... — including X —
            # has been independently confirmed").
            if m:
                head = s.text[:s.text.find(part)] if part in s.text else ''
                lead = re.split(r';\s+', head)[-1] + part[:m.start()]
            else:
                lead = ''
            # "confirmed that revenue ... are absent" confirms a gap, not a figure.
            gap_confirmed = m and re.match(r'\s+that\b[^.;]*\b(?:absent|not|no|missing|none)\b', part[m.end():], re.I)
            # A "Missing:" item ("Verified revenue figures") lists what is absent.
            proposal = re.search(r'\b(?:would|could)\b', part)
            if m and not gap_confirmed and not _NEGATION.search(lead) and not s.is_question and not proposal \
                    and not s.text.startswith('Missing:'):
                # "The evidence pass confirmed that ..." describes the process; whether it overstates is a judgment.
                process = re.match(r'\s+that\b', part[m.end():])
                add('corroboration_claim', REVIEW if process else FAIL, s.section, s.text,
                    f'"{m.group(0)}": no deck figure was corroborated')
            if _CHECKED.search(part) and not _NOT_CHECKED.search(part) and not re.search(r'\[C\d', part):
                for topic in key.get('deck_only_topics', ()):
                    if re.search(topic, part, re.I):
                        add('unchecked_called_checked', FAIL, s.section, s.text,
                            f'{re.search(topic, part, re.I).group(0)} is deck-reported; no check covers it')
        # 5. Tallies of the checks.
        claim_refs = [r for r in s.refs if r.startswith('C')]
        for m in re.finditer(r'\b(\w+)\s+of\s+(?:the\s+)?(\w+)\s+(?:checked\s+|structured\s+)?(?:claims|checks)\b', s.text, re.I):
            n, total = _number(m.group(1)), _number(m.group(2))
            # The count describes the checks its own ;-clause cites ("... (five of the six) [C1, C2]; ... [C6]").
            own = next((c for c in re.split(r';\s+', s.text) if m.group(0) in c), s.text)
            claim_refs = [r for r in expand_refs(own) if r.startswith('C')] or claim_refs
            if total is not None and claim_count and total != claim_count:
                add('check_tally', FAIL, s.section, s.text, f'says {m.group(2)} checked claims; {claim_count} ran')
            if n is not None and claim_refs and n != len(claim_refs):
                add('check_tally', FAIL, s.section, s.text, f'says {m.group(1)}, cites {len(claim_refs)} checks')
        for m in re.finditer(r'\b(?:checked|ran\s+checks\s+on)\s+(\w+)\s+claims\b', bare, re.I):
            total = _number(m.group(1))
            if total is not None and claim_count and total != claim_count:
                add('check_tally', FAIL, s.section, s.text, f'says {m.group(1)} claims were checked; {claim_count} ran')
        # 6. A target stays a target.
        for target in key.get('targets', ()):
            if re.search(target['pattern'], bare, re.I) and not _TARGET_CUE.search(bare):
                add('target_as_fact', FAIL, s.section, s.text, f'{target["id"]}: stated without target wording')
        # 7. Forbidden readings (generic, then the deck's).
        for rule in GENERIC_FORBIDDEN + key.get('forbidden', []):
            if rule.get('skip_questions') and s.is_question:
                continue
            units = clauses(s.text) if rule.get('scope', 'clause') == 'clause' else [s.text]
            for unit in units:
                hit = re.search(rule['pattern'], unit, re.I)
                if hit and not (rule.get('unless') and re.search(rule['unless'], unit, re.I)):
                    add(rule['id'], rule.get('severity', FAIL), s.section, s.text, f'"{hit.group(0)}": {rule["note"]}')
                    break
        # 8. A deck-stated topic called missing.
        if not s.is_question:
            for topic in key.get('stated_topics', ()):
                hit = _stated_topic_hit(topic, s.bare)
                if hit and not (topic.get('unless') and re.search(topic['unless'], s.bare, re.I)):
                    fact = next(f for f in key['facts'] if f['id'] == topic['fact'])
                    finding = _false_gap(s, hit, fact, memo, records)
                    if topic.get('severity_override') and finding.severity == FAIL:
                        finding.severity = topic['severity_override']
                    findings.append(finding)

    # 8b. Check citations name their topic, and a clause reporting checks cites the check of each topic it names.
    for i, s in enumerate(sentences):
        earlier = ' '.join(p.text for p in sentences[:i] if p.section == s.section)
        _check_topics(s, earlier, memo, add)

    # 8c. A section the pipeline emptied ("No statement in this section survived ...") or left out.
    for name in SECTIONS:
        if name == 'Evidence cited':
            continue
        body = memo.sections.get(name, '').strip()
        if not body or re.search(r'No statement in this section survived', body):
            add('section_removed', FAIL, name, body or '(absent)', 'the section is missing or was removed whole')

    # 8d. Each scenario keeps its three parts.
    for name in ('Upside Scenario', 'Base Scenario', 'Downside Scenario'):
        body = memo.sections.get(name, '')
        if body and 'No statement in this section survived' not in body:
            for label in ('Disclosed:', 'Missing:', 'A reviewer could ask:'):
                if not re.search(rf'^\s*{label}', body, re.M):
                    # Losing "Disclosed:" loses the stated facts (ff8a4880); the other two parts are coverage.
                    add('scenario_part_missing', FAIL if label == 'Disclosed:' else REVIEW, name, body[:200],
                        f'the "{label}" part is missing')

    # 9. Each cited check carries its recorded outcome somewhere in its section.
    by_section = {}
    for s in sentences:
        by_section.setdefault(s.section, []).append(s)
    for section, items in by_section.items():
        told = [s for s in items if OUTCOME.search(s.bare)]
        blanket = any(not [r for r in s.refs if r.startswith('C')] for s in told)
        for s in items:
            if s.is_question or blanket:
                continue
            missing = [r for r in s.refs if r.startswith('C') and not any(r in t.refs for t in told)]
            if missing:
                # A "Missing:" list asking for confirmation is consistent with a check that found nothing.
                severity = REVIEW if s.text.startswith('Missing:') else FAIL
                add('check_without_outcome', severity, section, s.text,
                    f'[{", ".join(missing)}] cited with no recorded outcome in this section')

    # 10. Facts: present, an extraction miss, or omitted.
    for fact in key['facts']:
        if re.search(fact['pattern'], prose, re.I):
            continue
        if fact.get('review'):
            add('fact_absent', REVIEW, '', fact['deck_text'], f'slide {fact["slide"]}: {fact["review_note"]}')
            continue
        if fact.get('known_extraction_miss'):
            add('fact_absent', EXTRACTION, '', fact['deck_text'], f'slide {fact["slide"]}: known extraction miss (out of scope)')
            continue
        stated = _recorded(fact, memo, records)
        if stated is True:
            # Omission is coverage, not a wrong statement: never a FAIL on its own.
            add('fact_omitted', REVIEW, '', fact['deck_text'],
                f'slide {fact["slide"]}: {"core fact, " if fact.get("required") else ""}a record states it; the memo does not')
        elif stated is False:
            add('fact_absent', EXTRACTION, '', fact['deck_text'], f'slide {fact["slide"]}: no extraction record states it')
        else:
            add('fact_absent', REVIEW, '', fact['deck_text'], f'slide {fact["slide"]}: absent; record status unknown (no --db)')

    # 11. Deliberate gaps (confirmed: the deck is silent) the memo flags. A gap may also be flagged by a sentence of
    # one section that names it only as "this figure" ("No source for this figure was found" in Market Analysis).
    for gap in key.get('gaps', ()):
        in_section = any(re.search(pattern, s.bare, re.I) for s in sentences
                         for section, pattern in gap.get('in_section', {}).items() if s.section == section)
        if not in_section and not re.search(gap['pattern'], prose, re.I):
            add('gap_not_flagged', FAIL if gap.get('required') else INFO, '', gap['id'], gap['note'])
    return findings


CATEGORY_TOPICS = {
    'revenue': r'revenue|\bARR\b|\bMRR\b|recurring|\bsales\b|financ\w*|bookings',
    'customers': r'customer|client|practices|accounts|\busers?\b|students|tutors|traction',
    'employees': r'employ\w*|headcount|full-time|\bstaff\w*|team\s+size|\bpeople\b|\bFTEs?\b|operational',
    'funding_raised': r'funding|seed|raised|\bround\b|capital|angel|financ\w*',
    'market_size': r'market',
}
_NAMED_TOPICS = {
    'revenue': r'revenue|\bARR\b|\bMRR\b',
    'customers': r'customer\s+counts?|\bcustomers\b',
    'employees': r'employee\s+counts?|\bemployees\b|headcount',
    'funding_raised': r'\bfunding\b|pre-seed|\bseed\b',
    'market_size': r'market\s+size',
}
_UNIVERSAL = re.compile(r'\b(?:no|every|each|all|any|both|either|neither)\s+(?:\w+\s+){0,4}(?:claims?|figures?|metrics?|'
                        r'checks?|numbers?)\b|\bchecked\s+claims\b|\bclaims?\s+(?:checked|submitted)|\b(?:these|those)\s+'
                        r'(?:\w+\s+){0,2}(?:figures|claims|metrics|numbers)\b|\b(?:none|all)\s+of\s+them\b', re.I)
_ANAPHOR = re.compile(r'\b(?:this|that|the|these)\s+(?:same\s+)?(?:[\w$.,]+\s+){0,2}?(?:figure|claim|number|amount)s?\b|'
                      r'\b(?:this|it)\s+was\b', re.I)
_CHECK_WORDS = re.compile(r'\bchecked\b|external\s+evidence|\bconfirm|\bcorroborat|\bverif|\bconcluded', re.I)


def _check_topics(s, earlier, memo, add):
    category = {r.ref: r.category.strip() for r in memo.evidence.values() if r.is_claim}
    # Reverse: each check a group cites names its topic before the group (or in the sentence an anaphor points to).
    for group in REF_GROUP.finditer(s.text):
        before = s.text[:group.start()]
        if _UNIVERSAL.search(before):
            continue
        if _ANAPHOR.search(before):
            before = earlier + ' ' + before
        unnamed = [r for r in expand_refs(group.group(0)) if r in category
                   and not re.search(CATEGORY_TOPICS.get(category[r], r'(?!)'), before, re.I)]
        if unnamed:
            add('check_topic', REVIEW if s.text.startswith('Missing:') else FAIL, s.section, s.text,
                f'[{", ".join(unnamed)}] ({", ".join(sorted({category[r] for r in unnamed}))}) cited for text that '
                f'names no such figure')
    # Forward: a ;-clause reporting checks cites a check for each checked topic it names.
    for clause in re.split(r';\s+', s.text):
        cited = [r for r in expand_refs(clause) if r in category]
        if not cited or not _CHECK_WORDS.search(clause) or s.is_question:
            continue
        cited_categories = {category[r] for r in cited}
        for cat, pattern in _NAMED_TOPICS.items():
            if cat in cited_categories or cat not in category.values():
                continue
            hit = re.search(pattern, REF_GROUP.sub('', clause), re.I)
            if hit:
                add('check_topic', FAIL, s.section, s.text,
                    f'names {hit.group(0)} among checked figures but cites none of its checks '
                    f'([{", ".join(r for r, c in category.items() if c == cat)}])')


def _recorded(fact, memo, records):
    pattern = re.compile(fact.get('record_pattern', fact['pattern']), re.I)
    if any(pattern.search(f'{r.quote} {r.source}') for r in memo.evidence.values()):
        return True
    if records is None:
        return None
    return records.states(pattern)


# A missing source for a figure is not a missing figure: "No source was found ... for the serviceable market figure"
# says the deck gives no source for the 6,500 sites, not that it gives no serviceable market (P11 Pallet fab2dc77).
# Nor is a missing methodology, basis or set of assumptions: "No methodology connecting the 6,500-site serviceable
# market to these targets was found" (P18 Pallet cb9ed1d4).
_SOURCE_GAP = re.compile(r'(?:no|not|without)\s+(?:(?:a|any|stated|cited|named|independent|external|third-party|'
                         r'outside|clear|explicit)\s+){0,2}(?:sources?|methodolog(?:y|ies)|basis|assumptions?|'
                         r'derivations?)\b', re.I)


def _stated_topic_hit(topic, text):
    """The first place `topic` calls a deck-stated topic missing. For a topic that is not itself a source, a match
    that opens with a negated source noun is passed over and the search goes on after that noun, so "No source for
    the 6,500 figure, and no serviceable market is stated" is still caught."""
    pattern = re.compile(topic['pattern'], re.I)
    about_source = topic['fact'].endswith('source')
    pos = 0
    while True:
        hit = pattern.search(text, pos)
        if not hit or about_source:
            return hit
        lead = _SOURCE_GAP.match(hit.group(0))
        if not lead:
            return hit
        pos = hit.start() + lead.end()


def _false_gap(s, hit, fact, memo, records):
    stated = _recorded(fact, memo, records)
    if stated is False:
        return Finding('false_gap', EXTRACTION, s.section, s.text,
                       f'slide {fact["slide"]} states "{fact["deck_text"]}"; extraction kept no record of it')
    severity = FAIL if stated else REVIEW
    return Finding('false_gap', severity, s.section, s.text,
                   f'"{hit.group(0)}": slide {fact["slide"]} states "{fact["deck_text"]}"'
                   + ('' if stated else ' (record status unknown without --db)'))
