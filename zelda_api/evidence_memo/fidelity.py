"""Evidence fidelity for the sections the model still writes (QA flag ZELDA_IC_MEMO_EVIDENCE_RENDERER, default off).

Rules read from the records rather than from the prose (fixture rounds P9 and P10, Harborline and Pallet):

  - a source qualifier ("company estimate", "survey") is cited to the records that state it, not to every record of a
    combined reference group: "… based on a company estimate, and that staff reconcile claims by hand [S18, S22]"
    becomes "… based on a company estimate [S18], and that staff reconcile claims by hand [S22]";
  - an external check (C ref) is cited only where the clause that governs the citation names the checked figure and
    states the recorded result. The governing clause is the one the citation closes, plus the predicate shared by a
    list of cited items ("A [C2], B [C5], and C [C4] were each checked …"), never a neighbouring clause. Cited for
    anything else (a missing as-of date, a deck disclosure), the check reference is replaced by the claim's own
    record and the check's recorded outcome is stated in a sentence of its own, rendered from the records; a result
    the record does not hold is replaced by the recorded outcome. "No date stated for the figure" is about the date,
    not about every check, and a ", which was checked" clause is about the record before it; when that record states
    several figures, "which" becomes the checked one ("…[S6]; the customer count of 11 was checked …") (fixture
    round P11);
  - a check result stated for a record's figure without citing the check is cited to it, at the clause's end;
  - a count of the checks ("four of the six checked claims returned no external evidence") must match the recorded
    outcomes; otherwise the clause is replaced by the outcomes rendered from the checks;
  - "their dates differ" needs records whose periods end on different dates: a cash balance as of June 30, 2026 and
    an average burn for H1 2026 end together, so the clause is removed (both dates stay where the memo gives them);
  - one check status given for several figures ("None of these figures could be checked") is replaced by each
    figure's status from its own record, so "checked, no external evidence found" and "not checked" stay apart;
  - "the customer base is concentrated" needs a record of how the business is spread across customers; without one
    the claim is removed and the cited count stays, and what losing a customer would do to revenue is asked as a
    diligence question, not concluded;
  - fixture round P13: items that share one predicate keep every check they cite ("A [C1, S3] and B [C3, S1] were
    each checked …", "A [S4] and B [S3] were checked … [C4, C5]", "A [S4] and B [S3], which were checked …"); a check
    outcome is stated once (a repeated one is dropped, and a figure status already stated with its check is not
    rendered again); a check whose claim the paragraph never cites is not stated there; and an external-check result
    for claims no check covers is removed while the claims keep their citations.

Standard library only: the caller passes what the records say (see `check_fidelity` in __init__).
"""
import re

_REF_GROUP = re.compile(r'\s?\[((?:[SC]\d+)(?:,\s*[SC]\d+)*)\]')
# A sentence ends before a capital, or before an inline list number ("… unclear. 2. Competitive risk: …").
_SENTENCES = re.compile(r'(?<=[a-z0-9)%\]”"]{2}[.?!])\s+(?=[A-Z“"]|\d{1,2}\.\s)')
_ITEM = re.compile(r'^\s*(?:[-•]\s+|\d{1,2}\.\s+)')
_LEAD = re.compile(r'^(\s*(?:[-•]\s+|\d+\.\s+)?(?:[A-Z][^.:\[\]]{0,80}:\s+)?)')

# ---- qualifiers ------------------------------------------------------------------------------------------------
_QUALIFIERS = (
    (re.compile(r'\b(?:company|management|internal)[\s-]+estimat\w*|\bestimated\s+by\s+the\s+company\b', re.I),
     re.compile(r'\bestimat\w*', re.I)),
    (re.compile(r'\bsurvey\w*\b|\bresearch\b|\bstud(?:y|ies)\b|\bpoll\w*\b', re.I),
     re.compile(r'\bsurvey\w*|\bresearch\b|\bstud(?:y|ies)\b|\bpoll\w*', re.I)),
)


def attach_qualifiers(sentence, statements):
    """Move the records that state a qualifier to the qualifier's own clause. Returns (sentence, changed)."""
    for group in list(_REF_GROUP.finditer(sentence)):
        refs = [r.strip() for r in group.group(1).split(',')]
        cited = [r for r in refs if r in statements]
        if len(cited) < 2:
            continue
        before = sentence[:group.start()]
        for phrase, stated in _QUALIFIERS:
            m = None
            for m in phrase.finditer(before):
                pass
            if m is None:
                continue
            stating = [r for r in cited if stated.search(statements[r])]
            if not stating or len(stating) == len(cited):
                continue
            # The qualifier's clause ends at the next comma, semicolon or dash after it.
            end = re.search(r',|;|\s[—–]\s|—', before[m.end():])
            if end is None:
                continue
            at = m.end() + end.start()
            rest = [r for r in refs if r not in stating]
            new = (sentence[:at] + f' [{", ".join(stating)}]' + sentence[at:group.start()]
                   + f' [{", ".join(rest)}]' + sentence[group.end():])
            return new, True
    return sentence, False


# ---- external checks -------------------------------------------------------------------------------------------
_OUTCOME = re.compile(r'\bchecked\b|external\s+evidence|\bconfirm\w*|\bcorroborat\w*|\bverif\w*|\bconclu\w*|'
                      r'public\s+sources?|\bno\s+(?:independent|external)\b|\bcontradict\w*', re.I)
# "No/each/all … claims" quantifies the claims themselves; in "no date stated for the figure" the "no" governs the
# date, so the words between may not be a preposition or a verb (P11 Harborline dec8a603).
_UNIVERSAL = re.compile(r'\b(?:no|every|each|all|any|both|either|neither)\s+(?:of\s+(?:the|these|those)\s+)?'
                        r'(?:(?!(?:for|of|on|in|to|about|with|from|stated|given|provided|found|disclosed|is|are|was|'
                        r'were|has|have)\b)\w+\s+){0,4}(?:claims?|figures?|metrics?|checks?|numbers?)\b|'
                        r'\bchecked\s+claims\b|\b(?:none|all)\s+of\s+(?:them|the)\b', re.I)
_ANAPHOR = re.compile(r'\b(?:this|that|the|these)\s+(?:same\s+)?(?:[\w$.,]+\s+){0,2}?(?:figure|claim|number|amount|'
                      r'estimate)s?\b|\b(?:this|it)\s+was\b', re.I)
TOPICS = {
    'revenue': r'revenue|\bARR\b|\bMRR\b|recurring',
    'customers': r'customer|practices|clients|\busers\b|schools|districts',
    'employees': r'employ|headcount|\bstaff\b|full[\s-]time|people',
    'funding_raised': r'funding|seed|raised|\bround\b|capital|angel|financ\w*',
    'market_size': r'market',
}
# Where one clause ends and the next begins: a semicolon, a dash, or a comma before a conjunction.
_JOIN = re.compile(r';\s*|,\s+(?:and|but|though|although|while|whereas|so|yet|which)\s+|\s[—–]\s|—', re.I)
# A predicate shared by a list of cited items: "A [C2], B [C5], and C [C4] were each checked …", or coordinated with
# the last one: "… [C5] and both were checked …", or closing a dash-set list: "… [S4], and C [S2] — were checked …"
# (P15 Pallet c0414276).
# A comparative adverb opens the predicate too: "The pre-seed funding of $750,000 reported as closed in June 2024
# [C1] similarly could not be confirmed through external sources." (P20 Pallet c7ee5d19).
_PREDICATE = re.compile(r'^\s*(?:[—–]\s*)?(?:and\s+(?:both|all|each|they|these)\s+(?:(?:each|all)\s+)?|'
                        r'(?:each|all|both|also|then|individually|similarly|likewise|equally)\s+)?(?:were|was|are|is|'
                        r'have|has|had|could|remain|remains|returned|produced|yielded)\b', re.I)
# Text between two cited items that holds a verb is a clause of its own, not one more item of a list.
_VERB = re.compile(r'\b(?:is|are|was|were|has|have|had|states?|stated|reports?|reported|shows?|showed|says?|said|'
                   r'checked|found)\b', re.I)
# The result a clause reports, to compare with the recorded outcome. "No evidence" is read first, so "could not be
# confirmed" is not read as confirmed.
_CLAIMED = (
    ('no_evidence', re.compile(
        r'\bno\s+(?:external|independent|public)\s+(?:evidence|sources?|records?|data|confirmation)\b|'
        r'\b(?:nothing|not|never)\s+(?:(?:could|can|was|were)\s+)?(?:be\s+)?conclud\w*|\bno\s+conclusions?\b|'
        r'\bcould\s+not\s+be\s+(?:confirmed|verified|found|located|corroborated)\b|'
        r'\bnot\s+(?:been\s+)?(?:confirmed|corroborated|verified)\b|'
        r'\b(?:unverified|uncorroborated|unconfirmed|inconclusive)\b|\bnothing\s+(?:was\s+)?found\b', re.I)),
    ('contradicted', re.compile(r'\bcontradicted\b|\bconflict(?:ed|s|ing)?\s+with\b|\bdisputed\b|\bdoes\s+not\s+match\b',
                                re.I)),
    ('confirmed', re.compile(r'\b(?:was|were|been|is|are|and)\s+(?:independently\s+)?(?:confirmed|corroborated|'
                             r'verified)\b|\b(?:confirmed|corroborated|verified)\s+by\b|\bmatch(?:ed|es)\s+(?:a\s+)?public\b',
                             re.I)),
)


def _names(check, text):
    topic = TOPICS.get(check['category'], re.escape(check['category'].replace('_', ' ')))
    return bool(re.search(topic, text, re.I)) or any(v and v in text for v in check['values'])


def _refs(group):
    return [r.strip() for r in group.group(1).split(',')]


def _own_clause(span):
    last = None
    for last in _JOIN.finditer(span):
        pass
    return span[last.end():] if last else span


def _claimed(text):
    return next((name for name, rx in _CLAIMED if rx.search(text)), None)


# A relative clause ("[S6], which was checked …") is about the clause before it; when that record states more than one
# figure ("11 paying customers across 23 warehouse sites"), "which" is made explicit: "; the customer count of 11 was
# checked …" (P11 Pallet fab2dc77).
_RELATIVE = re.compile(r',\s+which\s+$', re.I)
_DATES = re.compile(r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)'
                    r'\s+\d{1,2},?\s+\d{4}\b|\b(?:19|20)\d{2}\b|\bQ[1-4]\b|\bH[12]\b', re.I)
_FIGURE = re.compile(r'\d[\d,.]*')
LABELS = {'revenue': 'revenue figure', 'customers': 'customer count', 'employees': 'employee count',
          'funding_raised': 'funding figure', 'market_size': 'market-size figure'}
_SINGULAR = {'were': 'was', 'are': 'is', 'have': 'has'}
_PLURAL = {v: k for k, v in _SINGULAR.items()}


def _relative_join(sentence, groups, i):
    """The ", which" that opens the clause citing group `i`, right after the group before it: a match or None."""
    if not i:
        return None
    span_start = groups[i - 1].end()
    joins = list(_JOIN.finditer(sentence[span_start:groups[i].start()]))
    if not joins or joins[-1].start() != 0 or not _RELATIVE.match(joins[-1].group(0)):
        return None
    return joins[-1], span_start


_AND = re.compile(r'\s*(?:and|or)\s', re.I)


def _list_text(sentence, groups, items):
    """The text of the cited items `items` (group indexes of one list), from the first item's own clause."""
    first = items[0]
    start = groups[first - 1].end() if first else 0
    return (_own_clause(sentence[start:groups[first].start()]) + ' '
            + sentence[groups[first].start():groups[items[-1]].end()])


def _several_figures(text):
    return len(_FIGURE.findall(_DATES.sub(' ', text or ''))) > 1


def _scope(check):
    label = LABELS.get(check['category'], check['category'].replace('_', ' ') + ' figure')
    value = next((v for v in check['values'] if v and len(v) <= 24), None)
    return f'the {label} of {value}' if value else f'the {label}'


def govern(sentence, earlier, checks, outcomes, statements=None):
    """Each check ref the sentence cites, with a verdict read from the clause that governs it: the clause the
    citation closes (from the last clause boundary before it) plus, for a list of cited items, the predicate that
    follows the list. Text in a neighbouring clause never counts.
      keep     the clause names the checked figure and states a result that matches the recorded outcome;
      mismatch it names the figure and states a different result;
      replace  it states a result for no named figure, in a sentence citing no record;
      drop     it states no result (a missing date, a source, a deck disclosure);
      scope    as keep, in a ", which" clause after a record stating several figures (`statements` given)."""
    statements = statements or {}
    groups = list(_REF_GROUP.finditer(sentence))
    runs, run = [], []
    for i, g in enumerate(groups):
        between = sentence[groups[i - 1].end():g.start()] if i else ''
        # Items of one list: "A [C2], B [C5] …", and two coordinated items, "A [C1, S3] and B [C3, S1] were each
        # checked …" (P13 Brindle 5ea417d0).
        listed = between.lstrip().startswith(',') or _AND.match(between)
        if run and not (listed and ';' not in between and not _VERB.search(between)):
            runs.append(run)
            run = []
        run.append(i)
    if run:
        runs.append(run)
    run_of = {i: run for run in runs for i in run}
    shared = {}
    for run in runs:
        last = run[-1]
        end = groups[last + 1].start() if last + 1 < len(groups) else len(sentence)
        after = sentence[groups[last].end():end].split(';')[0]
        if _PREDICATE.match(after):
            shared.update({i: after for i in run})
    has_statement = any(r.startswith('S') for g in groups for r in _refs(g))
    verdicts = []
    for i, g in enumerate(groups):
        span = sentence[groups[i - 1].end() if i else 0:g.start()]
        universal = bool(_UNIVERSAL.search(span))
        own = _own_clause(span)
        governing = own + ' ' + shared.get(i, '')
        relative = _relative_join(sentence, groups, i)
        # An anaphor in the clauses since the last semicolon: "… [S1]. No source …; the claim was checked …, so it
        # could not be confirmed [C6]" (P13 Harborline d6d16530).
        anaphor = _ANAPHOR.search(own) or _ANAPHOR.search(span.split(';')[-1])
        naming = own + (' ' + earlier + ' ' + sentence[:g.start()] if anaphor else '')
        several = False
        listed = run_of[i - 1] if i and i - 1 not in run_of[i] else []
        if listed and ';' not in span and shared.get(i - 1) == span:
            # The predicate shared by the list before it, cited at its end: "A [S4] and B [S3] were checked but
            # nothing could be concluded [C4, C5]" names A and B (P13 Pallet f5214d11).
            governing += ' ' + shared[i - 1]
            naming += ' ' + _list_text(sentence, groups, listed)
        if relative:
            # "which" names what the clause before it names, or every item of the list before it: "A [S4] and B [S3],
            # which were checked …".
            plural = re.match(r'(?:were|are|have)\b', sentence[relative[1] + relative[0].end():])
            items = listed if listed and plural else [i - 1]
            naming += ' ' + _list_text(sentence, groups, items)
            several = any(_several_figures(statements.get(r)) for k in items for r in _refs(groups[k]))
        for r in _refs(g):
            if r not in checks:
                continue
            if universal:
                verdicts.append((r, 'keep'))
            elif not _OUTCOME.search(governing):
                verdicts.append((r, 'drop'))
            elif not _names(checks[r], naming):
                verdicts.append((r, 'drop' if has_statement else 'replace'))
            else:
                claimed = _claimed(governing)
                wrong = claimed and outcomes.get(r) and claimed != outcomes[r]
                verdicts.append((r, 'mismatch' if wrong else 'scope' if several else 'keep'))
    return verdicts


def _make_scope_explicit(sentence, checks, refs):
    """"[S6], which was checked … [C2]" -> "[S6]; the customer count of 11 was checked … [C2]"."""
    groups = list(_REF_GROUP.finditer(sentence))
    for i in reversed(range(len(groups))):
        hit = [r for r in _refs(groups[i]) if r in refs]
        found = _relative_join(sentence, groups, i) if hit else None
        if not found:
            continue
        join, at = found
        rest = sentence[at + join.end():]
        verb = re.match(r'(were|are|have|was|is|has)\b', rest)
        if verb and len(hit) == 1 and verb.group(1) in _SINGULAR:
            rest = _SINGULAR[verb.group(1)] + rest[verb.end():]
        elif verb and len(hit) > 1 and verb.group(1) in _PLURAL:
            rest = _PLURAL[verb.group(1)] + rest[verb.end():]
        sentence = sentence[:at + join.start()] + f'; {" and ".join(_scope(checks[h]) for h in hit)} ' + rest
    return sentence


# A check result stated for a record's figure without citing the check: "… 31 people full time [S3]; this figure
# was checked but no external evidence was found … , so no conclusion can be drawn." (P11 Brindle 9bc9b204).
_CHECK_WORD = re.compile(r'\b(?:was|were|been|is|are|being)\s+(?:\w+\s+){0,2}?checked\b|\bexternal\s+evidence\b', re.I)


def _run_before(sentence, groups, i):
    """The group indexes of the list ending at group `i`: "A [S4] and B [S3]", "A [S4], B [S3], and C [S2]"."""
    run = [i]
    while run[0]:
        k = run[0]
        between = sentence[groups[k - 1].end():groups[k].start()]
        if ';' in between or _VERB.search(between) or not (between.lstrip().startswith(',') or _AND.match(between)):
            break
        run.insert(0, k - 1)
    return run


def attach_outcome(sentence, checks, claim_record, outcomes):
    """In a sentence citing no check: a clause after a record's citation that reports a check result for that record's
    figure is cited to the check, at the clause's end; a result the record does not hold is replaced by the recorded
    outcome. Returns (sentence, check ref or None, 'attached' | 'mismatch' | None)."""
    groups = list(_REF_GROUP.finditer(sentence))
    for i, g in enumerate(groups):
        end = groups[i + 1].start() if i + 1 < len(groups) else len(sentence)
        tail = sentence[g.end():end]
        if i + 1 < len(groups) or not _CHECK_WORD.search(tail) or not _claimed(tail):
            continue
        before = _own_clause(sentence[:g.start()])
        shared = _PREDICATE.match(tail)
        run = _run_before(sentence, groups, i)
        if shared and len(run) > 1:
            # A list sharing the predicate: "The revenue figures for January–September 2026 ($560,000) [S4] and
            # full-year 2025 ($310,000) [S3] were checked but could not be confirmed …" (P18 Pallet cb9ed1d4) is
            # cited to each item's check, when every item names the figure its check covers and the result is the
            # recorded one; otherwise it is left as it is.
            cs = []
            for k in run:
                text = _own_clause(sentence[:groups[k].start()]) if k == run[0] else \
                    sentence[groups[k - 1].end():groups[k].start()]
                hit = [c for c, s in claim_record.items() if c in checks and s in _refs(groups[k])
                       and _names(checks[c], text)]
                if len(hit) != 1:
                    return sentence, None, None
                cs.append(hit[0])
            if any(outcomes.get(c) and _claimed(tail) != outcomes[c] for c in cs):
                # A result the records do not hold: the figures, then the recorded outcomes.
                return (sentence[:g.end()] + '. ' + ' '.join(dict.fromkeys(checks[c]['sentence'] for c in cs)),
                        ', '.join(cs), 'mismatch')
            body = sentence.rstrip()
            stop = re.search(r'[.!]$', body)
            body = body[:stop.start()] if stop else body
            return body + f' [{", ".join(cs)}]' + (stop.group(0) if stop else ''), ', '.join(cs), 'attached'
        found = [c for c, s in claim_record.items() if c in checks and s in _refs(g)]
        found = [c for c in found if _names(checks[c], before + ' ' + tail)] if len(found) > 1 else found
        # The predicate right after the citation is about the figure the clause names: "The ARR of $840,000 as of
        # September 30, 2026 [S2] was similarly checked but could not be confirmed." (P18 Pallet cb9ed1d4).
        if len(found) != 1 or not (_ANAPHOR.search(tail) or _names(checks[found[0]], tail)
                                   or (shared and len(run) == 1 and _names(checks[found[0]], before))):
            continue
        c = found[0]
        if outcomes.get(c) and _claimed(tail) != outcomes[c]:
            return sentence[:g.end()] + '. ' + checks[c]['sentence'], c, 'mismatch'
        body = sentence.rstrip()
        stop = re.search(r'[.!]$', body)
        body = body[:stop.start()] if stop else body
        return body + f' [{c}]' + (stop.group(0) if stop else ''), c, 'attached'
    return sentence, None, None


# An external-check result for claims no check covers: "The company states a patent is pending [S25] and that
# installation … takes under two weeks [S24]. Neither the IP position nor the installation claim could be confirmed
# from external evidence …" (P13 Pallet f5214d11). The facts keep their citations; the outcome is removed.
_EXTERNAL = re.compile(r'\bexternal\s+(?:evidence|sources?|check\w*|verification|confirmation)\b|'
                       r'\bpublic\s+(?:sources?|records?)\b|\bindependent(?:ly)?\s+(?:sources?|check\w*|verif\w*|'
                       r'confirm\w*|corroborat\w*)\b|\bchecked\s+against\b|\bfrom\s+(?:an?\s+)?(?:independent|'
                       r'external|outside)\s+sources?\b', re.I)
# A result of looking ("could not be confirmed", "nothing could be concluded", "no evidence was found"), not a status
# or an absence ("neither claim was checked", "carries no independent corroboration", "no external confirmation was
# available"), which stays true of an unchecked claim.
_ATTEMPT = re.compile(r"\b(?:could|can|cannot|can't)(?:\s+not)?\s+(?:be\s+)?(?:independently\s+)?(?:confirm|verif|"
                      r"corroborat|locat|establish|substantiat|find|found)\w*|\bconclu\w*|\breturned\b|\bsearch\w*|"
                      r"\b(?:was|were)\s+(?:not\s+)?(?:found|located)\b", re.I)


def omit_unchecked_outcome(sentence, checks, claim_record, earlier):
    """In a sentence citing nothing, after a paragraph whose cited records no check covers: the clause reporting the
    result of an external check is removed (the whole sentence when it is the main clause). A sentence naming a checked
    figure, saying figures were not checked, or speaking of "these figures" (see `fix_figure_statuses`) is left.
    Returns the sentence, '' when it is removed."""
    hit = _EXTERNAL.search(sentence)
    if (not hit or not _ATTEMPT.search(sentence) or _REF_GROUP.search(sentence) or _COLLECTIVE.search(sentence)
            or _NOT_CHECKED.search(sentence) or any(_names(c, sentence) for c in checks.values())):
        return sentence
    before = [r for g in _REF_GROUP.finditer(earlier) for r in _refs(g)]
    if not before or any(r in checks or r in claim_record.values() for r in before):
        return sentence
    joins = list(_JOIN.finditer(sentence))
    start = max((j.start() for j in joins if j.end() <= hit.start()), default=None)
    if start is None:
        return ''
    end = next((j.start() for j in joins if j.start() > hit.end()), None)
    kept = (sentence[:start] + (sentence[end:] if end is not None else '')).rstrip(' ,;')
    return kept if re.search(r'[.!?]$', kept) else kept + '.'


def cite_checks(line, checks, claim_record, kept_elsewhere, protected=(), outcomes=None, statements=None):
    """One line (paragraph or list item). An outcome rendered from the records (`protected`) is left as it is.
    Returns (line, changes)."""
    outcomes, statements = outcomes or {}, statements or {}
    changes, out, earlier = [], [], ''
    for sentence in _SENTENCES.split(line):
        lead = _LEAD.match(sentence).group(1) if not out or _ITEM.match(sentence) else ''
        groups = list(_REF_GROUP.finditer(sentence))
        if any(p and p in sentence for p in protected):
            out.append(sentence)
            earlier += ' ' + sentence
            continue
        if not any(r in checks for g in groups for r in _refs(g)):
            new, c, how = attach_outcome(sentence, checks, claim_record, outcomes)
            if c:
                changes.append(('check_attached' if how == 'attached' else 'check_result', c, sentence.strip()))
                kept_elsewhere.update(r.strip() for r in c.split(','))
            else:
                new = omit_unchecked_outcome(sentence, checks, claim_record, earlier)
                if new != sentence:
                    changes.append(('unchecked_outcome', '', sentence.strip()))
                    new = new or (lead.rstrip() if lead.strip() else '')
            if new:
                out.append(new)
                earlier += ' ' + new
            continue
        verdicts = govern(sentence, earlier, checks, outcomes, statements)
        scope = [r for r, v in verdicts if v == 'scope']
        if scope:
            sentence = _make_scope_explicit(sentence, checks, scope)
            changes.append(('check_scope', ', '.join(scope), sentence.strip()))
        drop = [r for r, v in verdicts if v == 'drop']
        replace = [r for r, v in verdicts if v == 'replace']
        mismatch = [r for r, v in verdicts if v == 'mismatch']
        if mismatch:
            # A result the record does not hold: the company's own statements and the recorded outcomes instead.
            quoted = [f'“{statements[r]}” [{r}]' for g in groups for r in _refs(g) if r in statements]
            cited = [r for r, _ in verdicts if r not in kept_elsewhere or r in mismatch]
            kept_elsewhere.update(cited)
            new = lead + (f'The company states {"; ".join(dict.fromkeys(quoted))}. ' if quoted else '') + ' '.join(
                checks[r]['sentence'] for r in dict.fromkeys(cited))
            changes.append(('check_result', ', '.join(mismatch), sentence.strip()))
            out.append(new)
            earlier += ' ' + new
            continue
        if not drop and not replace:
            out.append(sentence)
            earlier += ' ' + sentence
            continue
        if replace and not drop:
            # A sentence reporting a check result without naming the figure: the recorded outcome in its place, once.
            # A check whose claim this paragraph never cites is about something else and is not stated here: "… a
            # patent is pending [S25]. These product characteristics were checked … [C2]", C2 being the customer
            # count (P13 Pallet f5214d11).
            before = [r for g in _REF_GROUP.finditer(earlier) for r in _refs(g)]
            unrelated = [r for r in replace if before and claim_record.get(r)
                         and claim_record[r] not in before and r not in before]
            stated = [r for r in dict.fromkeys(replace) if r not in unrelated and r not in kept_elsewhere]
            kept_elsewhere.update(stated)
            new = lead + ' '.join(checks[r]['sentence'] for r in stated) if stated else (
                lead.rstrip() if lead.strip() else '')
            changes.append(('check_outcome' if stated else 'check_unrelated' if unrelated else 'check_repeated',
                            ', '.join(replace), sentence.strip()))
            if new:
                out.append(new)
                earlier += ' ' + new
            continue
        removed = set(drop + replace)

        def regroup(m):
            refs = [r for r in _refs(m) if r not in removed]
            return f' [{", ".join(refs)}]' if refs else ''
        new = _REF_GROUP.sub(regroup, sentence)
        if not _REF_GROUP.search(new):
            # The clause is about the claim's own record (its date, its source): cite that record.
            own = list(dict.fromkeys(claim_record[r] for r in sorted(removed) if claim_record.get(r)))
            if own:
                new = re.sub(r'([.!]?)\s*$', lambda m: f' [{", ".join(own)}]' + m.group(1), new, count=1)
        changes.append(('check_citation', ', '.join(sorted(removed)), sentence.strip()))
        stated = [r for r in dict.fromkeys(drop + replace) if r not in kept_elsewhere]
        kept_elsewhere.update(stated)
        out.append(new + ''.join(' ' + checks[r]['sentence'] for r in stated))
        earlier += ' ' + new
    return ' '.join(out), changes


def kept_checks(text, checks, outcomes=None, statements=None):
    """The check refs a section already cites where their clause states the recorded result and names the figure."""
    kept = set()
    for line in (text or '').split('\n'):
        earlier = ''
        for sentence in _SENTENCES.split(line):
            kept.update(r for r, v in govern(sentence, earlier, checks, outcomes or {}, statements)
                        if v in ('keep', 'scope'))
            earlier += ' ' + sentence
    return kept


# ---- each figure's own status ----------------------------------------------------------------------------------
_COLLECTIVE = re.compile(r'\b(?:none|all|each|any|neither|both)\s+of\s+(?:these|those|the|them)\b|'
                         r'\b(?:these|those)\s+(?:\w+\s+){0,2}(?:figures|claims|metrics|numbers)\b', re.I)
_CHECK_TALK = re.compile(r'\bcheck(?:ed)?\b|\bverif\w*|\b(?:independent|external|public)\s+(?:sources?|checks?|'
                         r'verification|evidence)\b', re.I)
_NOT_CHECKED = re.compile(r'\b(?:not|never)\s+(?:been\s+)?checked\b|\bunchecked\b|\bcould\s+not\s+be\s+checked\b|'
                          r'\bnone\s+of\b[^.;]*\b(?:could|can|were|was|has|have)\s+(?:been\s+|be\s+)?checked\b', re.I)
_WERE_CHECKED = re.compile(r'\b(?:were|was|been)\s+(?:each\s+|all\s+)?checked\b', re.I)


def fix_figure_statuses(line, figure_status):
    """A sentence giving one check status for the figures cited before it ("None of these figures could be checked")
    is replaced by each figure's status as its own record holds it, when those differ or the sentence states another.
    `figure_status(S refs, C refs already stated)` -> (set of 'checked' | 'unchecked' | 'not_run', rendered sentences,
    leaving out the stated checks). Returns (line, changes)."""
    if figure_status is None:
        return line, []
    changes, out, cited = [], [], []
    for sentence in _SENTENCES.split(line):
        if _ITEM.match(sentence):
            cited = []      # "these figures" are the figures of this list item, not of the item before it
        here = [r for g in _REF_GROUP.finditer(sentence) for r in _refs(g)]
        if not here and cited and _COLLECTIVE.search(sentence) and _CHECK_TALK.search(sentence):
            refs = [r for r in dict.fromkeys(cited) if r.startswith('S')]
            # A check outcome the item already states with its C ref is not rendered again (P13 Pallet f5214d11).
            stated = [r for r in dict.fromkeys(cited) if r.startswith('C')]
            statuses, rendered = figure_status(refs, stated)
            claimed = 'unchecked' if _NOT_CHECKED.search(sentence) else 'checked' if _WERE_CHECKED.search(sentence) else None
            if statuses and (len(statuses) > 1 or (claimed and statuses != {claimed})):
                if rendered:
                    out.append((_LEAD.match(sentence).group(1) if not out or _ITEM.match(sentence) else '') + rendered)
                changes.append(('figure_status', ', '.join(refs), sentence.strip()))
                continue
        cited += here
        out.append(sentence)
    return ' '.join(out), changes


_EITHER = re.compile(r'\b(?:either|both|neither|each)\s+(?:of\s+(?:the|these|those|them)\s+)?(?:figures?|amounts?|'
                     r'numbers?|claims?|metrics?|of\s+them)\b|\b(?:either|both|neither)\s+of\s+them\b', re.I)
_CLAUSE_START = re.compile(r'(?:;\s*|,\s*(?=(?:however|but|yet|though|although)\b)|\s+(?=(?:but|yet|though|although)\s))'
                           r'(?:(?:however|but|yet|though|although)\b,?\s*)?', re.I)


def scope_collective_outcomes(line, figure_status, checks):
    """One check result given for figures that do not share a check status: "… net loss of $2.3 million [S11]
    against … revenue of $890,000 [S3]; however, no independent evidence confirmed either figure [C4]" (P20 Harborline
    62d12f3c), C4 being the revenue check and the net loss never checked. The figures stay as stated; each cited
    check's recorded outcome follows with its C ref, and each unchecked figure is said to be unchecked with its own
    record's ref. Where every figure the sentence cites has a recorded check, the sentence stands. Returns (line,
    changes)."""
    if figure_status is None:
        return line, []
    changes, out = [], []
    for sentence in _SENTENCES.split(line):
        either = _EITHER.search(sentence)
        groups = list(_REF_GROUP.finditer(sentence))
        figures = [r for g in groups if g.end() <= (either.start() if either else 0) for r in _refs(g) if r.startswith('S')]
        cited = [r for g in groups if either and g.start() > either.start() for r in _refs(g) if r in checks]
        if not (either and figures and cited and (_CHECK_TALK.search(sentence) or _OUTCOME.search(sentence))):
            out.append(sentence)
            continue
        unchecked = [r for r in dict.fromkeys(figures) if figure_status([r])[0] and not
                     (figure_status([r])[0] & {'checked'})]
        boundary = [m for m in _CLAUSE_START.finditer(sentence, groups[0].end(), either.start())]
        if not unchecked or not boundary:
            out.append(sentence)
            continue
        head = sentence[:boundary[-1].start()].rstrip(' ,;')
        statuses = []
        for r in unchecked:
            rendered = figure_status([r])[1].strip()
            statuses.append(re.sub(r'(:\s*not checked)', rf' [{r}]\1', rendered, count=1)
                            if ': not checked' in rendered else rendered)
        new = f'{head}. ' + ' '.join([checks[c]['sentence'] for c in dict.fromkeys(cited)] + statuses)
        changes.append(('figure_scope', ', '.join(unchecked), sentence.strip()))
        out.append(new)
    return ' '.join(out), changes


# ---- concentration ---------------------------------------------------------------------------------------------
_CONCENTRATED = re.compile(r'\b(?:highly\s+|heavily\s+)?concentrated\b|'
                           r'\bconcentration\s+(?:risk\s+)?(?:is|appears|remains|looks)\s+(?:high|significant|material|'
                           r'elevated)\b', re.I)
_HELD_OPEN = re.compile(r"\b(?:not|no|whether|unclear|unknown|if|cannot|can't)\b", re.I)
_TAIL = re.compile(r',\s+(?=(?:meaning|which|indicating|suggesting|implying|making|so|leaving|showing|and)\b)', re.I)


_CUSTOMER_LOSS = re.compile(r'\b(?:loss|losing|departure|churn)\s+of\s+(?:even\s+)?(?:a\s+(?:single|few|handful\s+of)|'
                            r'one\s+or\s+two|one|two|any\s+(?:one|single)|a)\s+(?:\w+\s+)?customers?\b|'
                            r'\blos(?:e|es|ing)\s+(?:even\s+)?(?:one\s+or\s+two|one|two|a\s+(?:single|few)|'
                            r'any\s+(?:one|single))\s+(?:\w+\s+)?customers?\b', re.I)
# "could materially affect", "could have a material impact on" (P16 Pallet 957f4311), and a share of revenue: "could
# represent a material portion of the deck-reported ARR" (P18 Pallet cb9ed1d4).
_IMPACT = re.compile(r'\b(?:could|would|may|might|will|can)\s+(?:\w+\s+){0,4}?(?:affect|impact|reduce|hurt|harm|dent|'
                     r'hit|erode|threaten)\w*|'
                     r'\b(?:could|would|may|might|will|can)\s+(?:\w+\s+){0,2}?(?:represent|account\s+for|amount\s+to|'
                     r'make\s+up|wipe\s+out|eliminate)\b', re.I)
CUSTOMER_LOSS_QUESTION = 'Whether losing a customer would materially affect revenue is a question for diligence'
# What the claim says would be affected, up to the next clause: "on the deck-reported $840,000 ARR as of September 30,
# 2026 [S2]", and of a share: "a material portion of the deck-reported ARR of $840,000 … [S2]".
_AFFECTED = re.compile(r'^\s*(?:on\s+|to\s+)?(?:(?:an?|the)\s+(?:\w+\s+){0,2}?(?:portion|share|part|percentage|fraction|'
                       r'proportion|amount)\s+of\s+)?'
                       r'(?P<obj>.+?)(?=,\s+(?:and|but|which|while|so|leaving|meaning)\b|;|[.!?]?\s*$)', re.I)


def _customer_loss_question(sentence, loss, impact):
    """The diligence question for a customer-loss claim. A cited figure the claim names as affected stays in the
    question with its citation: "Whether the loss of one or two customers would materially affect the deck-reported
    $840,000 ARR as of September 30, 2026 [S2] is a question for diligence" (P16 Pallet 957f4311)."""
    refs = list(dict.fromkeys(r for g in _REF_GROUP.finditer(sentence) for r in _refs(g)))
    m = _AFFECTED.match(sentence[impact.end():])
    obj = m.group('obj').strip() if m else ''
    if obj and _REF_GROUP.search(obj) and _FIGURE.search(_REF_GROUP.sub('', obj)):
        own = {r for g in _REF_GROUP.finditer(obj) for r in _refs(g)}
        rest = [r for r in refs if r not in own]
        who = loss.group(0)
        who = ('the ' if re.match(r'(?:loss|departure|churn)\b', who, re.I) else '') + who[:1].lower() + who[1:]
        return (f'Whether {who} would materially affect {obj} is a question for diligence'
                + (f' [{", ".join(rest)}]' if rest else ''))
    return CUSTOMER_LOSS_QUESTION + (f' [{", ".join(refs)}]' if refs else '')


def omit_concentration(line, supported, statements):
    """With no record of how revenue or sites are spread across customers, a claim that the customer base is
    concentrated is removed: the reading part of the sentence, or, when the claim is the sentence's main clause, the
    sentence in favour of what its cited records state. A claim about what losing customers would do to revenue
    becomes a diligence question. A record of the spread (`supported`: the largest customer's share) establishes what
    losing that customer would mean, and a claim scoped to that customer ("the loss of the largest customer"), which
    `_CUSTOMER_LOSS` never matches, stands; a loss of unspecified customers ("one or two customers", "a customer", "any
    one customer") is still asked (P19). Returns (line, changes)."""
    if supported and not any(_IMPACT.search(line, m.end()) for m in _CUSTOMER_LOSS.finditer(line)):
        return line, []
    changes, out = [], []
    for sentence in _SENTENCES.split(line):
        loss = _CUSTOMER_LOSS.search(sentence)
        impact = _IMPACT.search(sentence, loss.end()) if loss else None
        if impact and not _HELD_OPEN.search(sentence[:loss.start()]):
            # "the loss of even one or two customers could materially affect the revenue figures" (P13 Pallet
            # f5214d11): what no record establishes is asked, not concluded.
            out.append(_LEAD.match(sentence).group(1) + _customer_loss_question(sentence, loss, impact) + '.')
            changes.append(('customer_loss', '', sentence.strip()))
            continue
        if supported:
            out.append(sentence)
            continue
        parts = _TAIL.split(sentence)
        at = next((i for i, p in enumerate(parts) if _CONCENTRATED.search(p)), None)
        if at is None or _HELD_OPEN.search(parts[at][:_CONCENTRATED.search(parts[at]).start()]):
            out.append(sentence)
            continue
        if at > 0 and not _REF_GROUP.search(parts[at]):
            new = ', '.join(parts[:at] + parts[at + 1:]).rstrip(' ,;.') + '.'
        else:
            refs = [r for g in _REF_GROUP.finditer(sentence) for r in _refs(g) if r in statements]
            quoted = '; '.join(f'“{statements[r]}” [{r}]' for r in dict.fromkeys(refs))
            new = _LEAD.match(sentence).group(1) + f'The company states {quoted}.' if quoted else ''
        changes.append(('concentration', '', sentence.strip()))
        if new:
            out.append(new)
    return ' '.join(out), changes


# ---- tallies ---------------------------------------------------------------------------------------------------
_NUMBERS = {w: i for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve'.split())}
_NUM = r'(\d+|' + '|'.join(_NUMBERS) + r')'
_TALLY = re.compile(_NUM + r'\s+(?:out\s+)?of\s+(?:the\s+)?' + _NUM + r'\s+(?:checked\s+claims|checks|claims(?:\s+checked)?)\b',
                    re.I)
_RESULT = (
    ('no_evidence', re.compile(r'no\s+(?:external|independent)\s+evidence|could\s+not\s+be\s+(?:confirmed|found)|'
                               r'\buncorroborated\b|\binconclusive\b|no\s+conclusion', re.I)),
    ('confirmed', re.compile(r'\bconfirmed\b|\bverified\b|\bcorroborated\b|\bconsistent\b', re.I)),
    ('contradicted', re.compile(r'\bcontradict\w*|\bdiffer\w*', re.I)),
)


def _number(word):
    return int(word) if word.isdigit() else _NUMBERS[word.lower()]


def fix_tallies(sentence, outcomes, rendered_all):
    """`outcomes`: C ref -> 'no_evidence' | 'confirmed' | 'contradicted'. A count that does not match them is replaced
    by `rendered_all` (every check's recorded outcome). Returns (sentence, changed)."""
    m = _TALLY.search(sentence)
    if not m or not outcomes:
        return sentence, False
    named, total = _number(m.group(1)), _number(m.group(2))
    result = next((name for name, rx in _RESULT if rx.search(sentence[m.start():])), None)
    actual = sum(1 for v in outcomes.values() if v == result) if result else None
    if total == len(outcomes) and (actual is None or named == actual):
        return sentence, False
    # A count in parentheses says which checks the sentence covers, not how many had the result: "All revenue figures
    # (three of the seven checked claims) — … were checked but no external evidence was found … [C4, C5, C6]" (P15
    # Pallet c0414276) stands when it cites that many checks, each with the result it states. "Five of the seven
    # checked claims returned no external evidence" when all seven did is still a wrong count.
    cited = {r for g in _REF_GROUP.finditer(sentence) for r in _refs(g) if r in outcomes}
    parenthetical = re.search(r'\(\s*$', sentence[:m.start()]) and re.match(r'\s*\)', sentence[m.end():])
    if parenthetical and total == len(outcomes) and len(cited) == named and \
            all(result in (None, outcomes[r]) for r in cited):
        return sentence, False
    lead = _LEAD.match(sentence).group(1)
    return lead + rendered_all, True


# ---- dates -----------------------------------------------------------------------------------------------------
_DATES_DIFFER = re.compile(r'\b(?:as-of\s+)?(?:dates|periods)\s+(?:differ|are\s+different|do\s+not\s+(?:match|align)|'
                           r"don't\s+(?:match|align)|are\s+inconsistent)\b|\bdifferent\s+(?:as-of\s+)?(?:dates|periods)\b",
                           re.I)


def fix_date_relations(line, period_ends):
    """`period_ends`: S ref -> set of 'YYYY-MM' end months of its dated figures. A clause saying the cited figures'
    dates differ is removed when they end in the same month (or no record dates them). Reads the refs of the
    sentence, else of the line before it. Returns (line, changes)."""
    changes, out = [], []
    for sentence in _SENTENCES.split(line):
        m = _DATES_DIFFER.search(sentence)
        if not m:
            out.append(sentence)
            continue
        refs = [r.strip() for g in _REF_GROUP.finditer(sentence) for r in g.group(1).split(',')]
        if not refs:
            refs = [r.strip() for s in out for g in _REF_GROUP.finditer(s) for r in g.group(1).split(',')]
        ends = set().union(*[period_ends.get(r, set()) for r in refs]) if refs else set()
        if len(ends) > 1:
            out.append(sentence)
            continue
        # Remove the comma-delimited part that says so.
        parts = re.split(r',\s+', sentence)
        keep = [p for p in parts if not _DATES_DIFFER.search(p)]
        if keep and keep[0] != parts[0]:
            keep[0] = keep[0][:1].upper() + keep[0][1:]
        new = ', '.join(keep)
        new = re.sub(r',\s+and\s+and\b', ', and', new)
        if keep and not re.search(r'[.!?]$', new):
            new = new.rstrip(',;') + '.'
        changes.append(('date_relation', ', '.join(refs), sentence.strip()))
        if keep:
            out.append(new)
    return ' '.join(out), changes


# ---- all -------------------------------------------------------------------------------------------------------
def check_fidelity(text, statements, checks, claim_record, outcomes, rendered_all, period_ends, figure_status=None,
                   concentration_supported=True):
    """`statements`: S ref -> record text. `checks`: C ref -> {'category', 'values', 'sentence'}. `claim_record`: C ref
    -> S ref of the claim's record. `outcomes`: C ref -> result. `rendered_all`: every check's outcome, rendered.
    `period_ends`: S ref -> end months. `figure_status`: S refs -> (statuses, rendered). `concentration_supported`:
    whether a record states how the business is spread across customers. Returns (text, changes)."""
    changes = []
    kept = kept_checks(text, checks, outcomes, statements)
    protected = [rendered_all] + [c['sentence'] for c in checks.values()]
    lines = []
    for line in (text or '').split('\n'):
        sentences = []
        for sentence in _SENTENCES.split(line):
            sentence, moved = attach_qualifiers(sentence, statements)
            if moved:
                changes.append(('qualifier', '', sentence.strip()))
            sentence, tallied = fix_tallies(sentence, outcomes, rendered_all)
            if tallied:
                changes.append(('tally', '', sentence.strip()))
                kept.update(outcomes)
            sentences.append(sentence)
        line = ' '.join(sentences)
        line, more = cite_checks(line, checks, claim_record, kept, protected, outcomes, statements)
        changes += more
        line, more = scope_collective_outcomes(line, figure_status, checks)
        changes += more
        line, more = fix_date_relations(line, period_ends)
        changes += more
        line, more = fix_figure_statuses(line, figure_status)
        changes += more
        line, more = omit_concentration(line, concentration_supported, statements)
        changes += more
        lines.append(line)
    return '\n'.join(lines), changes
