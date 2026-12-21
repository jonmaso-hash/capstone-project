"""
Checks on what the memo itself concludes, not on the figures it repeats.

The Interlink Foundry QA run (orders 77639357 and ee93a752, 2026-12-10) had
every fact right and still said things the deck does not:

  * the deck's "August 2026 launch", read in December 2026, became a
    "target launch date", a "planned launch" and "if the platform launches";
  * "the most likely near-term outcome is an early-stage product with limited
    initial customers, requiring a subsequent raise": a forecast, not evidence;
  * "legally compliant", "applicable regulations": topics the deck never raises;
  * "the entire investment case rests on ...": a judgment about investing;
  * "benchmarking" cited to [S3] when only [S7] says it.

`problems()` finds each of these in the generated sections. The pipeline sends
the list back to the model once (`repair_instructions`), checks again, and
`apply_fallbacks()` fixes what is still wrong without the model: a citation
gains the item that holds the word, a passed date is restated as the date the
document gives, and any other offending sentence is removed.

Sentences and citations are split by claim_context's helpers, so a citation
stays with the sentence it follows here exactly as in the other guards.
"""
import calendar
import datetime
import re
from dataclasses import dataclass
from typing import Tuple

from .deck_lines import USE_OF_FUNDS
from .claim_context import _LIST_MARKER, _REF, _asks, _sentences

# -- dates ---------------------------------------------------------------------

_MONTHS = {name.lower(): n for n, name in enumerate(calendar.month_name) if name}
_MONTHS.update({name.lower(): n for n, name in enumerate(calendar.month_abbr) if name})
_MONTHS['sept'] = 9
_MONTH_YEAR = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?[\s,'-]+((?:19|20)\d\d)\b", re.I)
_QUARTER = re.compile(r'\bQ([1-4])[\s-]*((?:19|20)\d\d)\b', re.I)


def _month_end(year, month):
    return datetime.date(year, month, calendar.monthrange(year, month)[1])


def stated_dates(text):
    """(as written, last day it covers) for every month-year or quarter in `text`."""
    found = []
    for m in _MONTH_YEAR.finditer(text or ''):
        found.append((m.group(0), _month_end(int(m.group(2)), _MONTHS[m.group(1).lower()])))
    for m in _QUARTER.finditer(text or ''):
        found.append((m.group(0), _month_end(int(m.group(2)), int(m.group(1)) * 3)))
    return found


@dataclass(frozen=True)
class PassedDate:
    ref: str
    written: str           # "August 2026", as the evidence writes it
    statement: str         # the item's statement, for a restatement
    launch: bool           # the statement is about a launch


def passed_dates(items, report_date):
    """Dates the evidence states that ended before the report was generated."""
    out = []
    for item in items:
        for written, end in stated_dates(item.statement):
            if end < report_date:
                out.append(PassedDate(item.ref, ' '.join(written.split()), item.statement,
                                      bool(re.search(r'\blaunch', item.statement, re.I))))
    return out


# Wording that puts a passed date (or the launch it dates) in the future, or
# asserts an outcome nobody checked ("pre-launch", "has not launched").
_FUTURE = re.compile(
    r'\b(?:target(?:ed|s)?|planned|plans?\s+to|upcoming|scheduled|expected|anticipated|intends?\s+to|'
    r'ahead\s+of|in\s+advance\s+of|will|is\s+to|delay(?:ed|s)?|forthcoming|pre-launch|prelaunch|'
    r'at\s+launch|not\s+(?:yet\s+)?launched|has\s+yet\s+to|if\s+(?:the\s+|it\s+|its\s+)?'
    r'(?:\w+\s+)?launch(?:es)?|launches\s+(?:in|as))\b', re.I)
_LAUNCH_OUTCOME = re.compile(
    r'\b(?:pre-launch|prelaunch|not\s+(?:yet\s+)?launched|has\s+yet\s+to\s+launch|'
    r'(?:planned|target(?:ed)?|upcoming|scheduled|expected|anticipated)\s+launch|launch\s+is\s+'
    r'(?:targeted|planned|scheduled|expected)|ahead\s+of\s+(?:the\s+|its\s+|an?\s+)?(?:\w+\s+){0,2}launch|'
    r'if\s+(?:the\s+|it\s+|its\s+)?(?:\w+\s+)?launch(?:es)?|launches\s+(?:in|as)|will\s+launch)\b', re.I)

# -- forecasts, investment judgments, topics -------------------------------------

_FORECAST = re.compile(
    r'\b(?:most\s+likely|likely\s+(?:near-term\s+)?outcome|(?:is|are)\s+likely\s+to|will\s+(?:likely|probably)|'
    r'additional\s+(?:time\s+and\s+)?capital|'
    r'could\s+(?:be\s+exhausted|attract|generate|capture)|'
    r'may\s+be\s+insufficient|runs?\s+out\s+of\s+(?:cash|money|capital)|before\s+any\s+revenue\s+is\s+generated|'
    r'limited\s+initial\s+customers|initial\s+user\s+activity|replicable\s+revenue\s+base)\b', re.I)
# A later raise the evidence never mentions ("sufficient to reach a subsequent funding
# milestone", "requiring a larger institutional round"). It is replaced by the question
# the evidence does support: what the current raise is intended to fund.
_LATER = (r'(?:subsequent|next|later|follow-on|future|larger(?:\s+institutional)?)\s+(?:\w+\s+)?'
          r'(?:raise|round|financing|funding)')
_LATER_FUNDING = re.compile(
    rf'\b(?:{_LATER}|funds\s+the\s+next|requir\w*\s+(?:a\s+|an\s+)?(?:further|additional)\s+(?:\w+\s+)?'
    r'(?:raise|round|funding|financing))\b', re.I)
# "No subsequent raise is disclosed" states a gap; it assumes nothing.
_LATER_DENIED = re.compile(rf'\b(?:no|not|nor|without)\s+(?:\w+\s+){{0,3}}?(?:an?\s+)?{_LATER}', re.I)
MILESTONE_QUESTION = 'What milestones is the current raise{cite} intended to fund?'
_LAUNCH_ASSERTED = re.compile(r'\b(?:(?:was|were|has\s+been|had\s+been|has|had)\s+launched|launched\s+(?:in|on))\b', re.I)
# The deck gives a date; it does not state that the launch happened.
_LAUNCH_ATTRIBUTED = re.compile(r'\b(?:states?|stated|says|said|claims?)\s+(?:that\s+)?(?:it\s+|the\s+\w+\s+)?'
                                r'(?:was|were|has\s+been|had\s+been)\s+launched\b', re.I)
_HEDGE_BEFORE = re.compile(r'\b(?:whether|if)\b', re.I)
_DATE_WINDOW = 60

_PRESUPPOSED_RAISE = re.compile(
    r'\b(?:before|after|until|ahead\s+of|that|the|this|reach|to)\s+(?:an?\s+)?'
    r'(?:subsequent|next|follow-on|later|larger|future)\s+(?:\w+\s+)?(?:raise|round|financing|funding)\b', re.I)
# "a pre-launch platform", "Pre-revenue, pre-launch stage": a label that asserts the
# launch did not happen. Removed when it is all a sentence says about the launch.
_LAUNCH_LABEL = re.compile(r'(?:,\s*|\s+and\s+)?\bpre-?launch\b\s*', re.I)
_INVESTMENT_CASE = re.compile(
    r'\b(?:investment\s+(?:case|thesis|opportunity|merits?)|investab\w+|entry\s+point|defensible\s+(?:[\w-]+\s+){0,2}(?:position|moat|business)|moat|'
    r'diligence\s+purposes|worth\s+(?:investing|pursuing)|attractive\s+(?:investment|opportunity)|'
    r'upside\s+potential|scale\s+of\s+the\s+opportunity|(?:low|limited|minimal|modest)\s+dilution|'
    r'(?:attractive|favou?rable|generous|cheap|rich)\s+(?:terms|valuation|entry))\b', re.I)
# A clause about what is missing ("no customer acquisition cost data") repeats a slide's
# word without stating that slide's fact: it needs no citation of that slide.
_ABSENCE = re.compile(r'\b(?:no|not|without|absent|none|neither|nor|lacks?|missing)\b', re.I)
# A topic the memo may raise only when the evidence does.
TOPICS = {
    'regulation or compliance': re.compile(r'\b(?:regulat\w*|complian\w*|compliant|legally|licens\w*|securities\s+laws?)\b', re.I),
    'incumbent competitors': re.compile(r'\b(?:incumbents?|better-funded)\b', re.I),
}

# -- citations -----------------------------------------------------------------

_WORD = re.compile(r'[a-z]{7,}')
# Words a memo uses for its own analysis: appearing in one item's statement
# does not make a sentence about them a citation of that item.
_ANALYST_WORDS = frozenset('''
    company companies states stated private public market markets customer customers revenue founder founders
    product products platform launch raise raising funds funding capital information business model models
    statement evidence extracted growth stage early round amount valuation verification intelligence
    single complete described describes investors capabilities capability working dozens various
    position positions
    through between against without towards because although however whether another several
'''.split())
# Function words of seven letters or more say nothing about which item a sentence cites: "an 18% commission ...
# [S6]" was re-cited [S6, S9] because only slide 4 says "July through September" (fixture order aee050d0).
_GROUP = re.compile(r'\[([A-Z]\d+(?:\s*[,;]\s*[A-Z]\d+)*)\]')


def _words(text):
    return set(_WORD.findall((text or '').lower()))


def distinctive_words(items):
    """word -> the one ref whose statement holds it, for words only one item uses."""
    owners = {}
    for item in items:
        for word in _words(item.statement) - _ANALYST_WORDS:
            owners.setdefault(word, set()).add(item.ref)
    return {word: next(iter(refs)) for word, refs in owners.items() if len(refs) == 1}


def _segments(sentence):
    """(text before a citation group, refs in it, group match) for each group in order."""
    start = 0
    for group in _GROUP.finditer(sentence):
        refs = tuple(r.strip() for r in re.split(r'[,;]', group.group(1)))
        yield sentence[start:group.start()], refs, group
        start = group.end()


_MARKER_ONLY = re.compile(r'^\s*(?:[-•*·–]|\d+[.)]?|Q\d+[:.)]?)\s*$')


def _content_sentences(text):
    """Sentences line by line, without empty ones or a bare list marker ("1.")."""
    for line in (text or '').split('\n'):
        for sentence, _ in _sentences(line):
            if sentence.strip() and not _MARKER_ONLY.match(sentence):
                yield sentence


def _clause_around(text, word):
    """The clause (between ; : — or parentheses) that holds the first mention of `word`. Commas do not
    end it: in "no market size, revenue potential, or customer acquisition cost data" the "no" covers
    the whole list."""
    at = text.lower().find(word)
    if at < 0:
        return ''
    stops = r'[;:—()]'
    start = max((m.end() for m in re.finditer(stops, text[:at])), default=0)
    end = next((at + m.start() for m in re.finditer(stops, text[at:])), len(text))
    return text[start:end]


def _measured_as_of(text, written):
    """Every mention of the date dates a reported figure ("9 full-time employees as of September 2026", fixture
    order 6a0f2931): when it was counted, not a milestone or a planned event."""
    first, year = written.split()[0], written.split()[-1]
    spans = [m.start() for m in re.finditer(rf'\b{re.escape(first[:3])}\w*\.?[\s,\'-]+{year}\b', text, re.I)]
    return bool(spans) and all(re.search(r'\bas\s+(?:of|at)\s+(?:\w+\s+)?$', text[max(0, a - 20):a], re.I)
                               for a in spans)


def _near(text, written):
    """The text within _DATE_WINDOW characters of each mention of `written`, or ''."""
    first, year = written.split()[0], written.split()[-1]
    spans = [m.span() for m in re.finditer(rf'\b{re.escape(first[:3])}\w*\.?[\s,\'-]+{year}\b', text, re.I)]
    return ' … '.join(text[max(0, a - _DATE_WINDOW):b + _DATE_WINDOW] for a, b in spans)


def _asserts_launch(text):
    """ "the platform was launched in August 2026", but not "whether it was launched". """
    if _LAUNCH_ATTRIBUTED.search(text):
        return True
    for m in _LAUNCH_ASSERTED.finditer(text):
        if not _HEDGE_BEFORE.search(text[max(0, m.start() - 40):m.start()]):
            return True
    return False


def _mentions(sentence, written):
    """The sentence names the same month (or quarter) and year as `written`."""
    first, year = written.split()[0], written.split()[-1]
    return year in sentence and re.search(rf'\b{re.escape(first[:3])}', sentence, re.I) is not None


# -- roles and checking -------------------------------------------------------

_FOUNDER_WORD = re.compile(r'\b(?:co-?)?found(?:er|ers|ing\s+team)\b', re.I)
_ROLE_REPLACEMENTS = ((re.compile(r'\bco-?founders\b', re.I), 'executives'),
                      (re.compile(r'\bco-?founder\b', re.I), 'executive'),
                      (re.compile(r'\bfounders\b', re.I), 'executives'),
                      (re.compile(r'\bfounder\b', re.I), 'executive'),
                      (re.compile(r'\bfounding\s+team\b', re.I), 'leadership team'))
_CHECKED = re.compile(r'\b(?:checked|could\s+not\s+be\s+(?:confirmed|verified)|'
                      # "an audit already confirmed the revenue, net loss and gross margin" is completed verification
                      r'(?:audit(?:ed|ors?|s)?|CPA)\b[^.;]{0,40}?\b(?:confirmed|verified|corroborated|established)|'
                      r'none\s+of\s+(?:which|these|them)\s+could\s+be\s+(?:confirmed|verified|established)|'
                      r'independently\s+(?:verified|confirmed)|INSUFFICIENT|no\s+external\s+evidence|'
                      r'nothing\s+could\s+be\s+concluded|uncorroborated)\b', re.I)
# Proposed diligence is not completed verification: "Audited or CPA-reviewed financial statements ... would
# independently establish or challenge the revenue, net loss, and gross margin figures ..., which remain
# uncorroborated" (fixture order f27dcb62) recommends a check; it does not say one ran.
_PROPOSED = re.compile(r'\b(?:would|could|should|might|will|can)\s+(?!not\b)(?:\w+\s+){0,2}?'
                       r'(?:establish|verify|confirm|corroborate|challenge|test|validate|substantiate|support|allow|enable|permit)\b', re.I)


def _clauses(text):
    out = []
    for part in text.split(';'):
        dashes = re.findall(r'\s[—–]\s|—', part)
        out.extend(re.split(r'\s[—–]\s|—', part) if len(dashes) == 1 else [part])
    return out


def _proposed(clause):
    bare = _REF.sub('', clause)
    m = _PROPOSED.search(bare)
    # "No external evidence could establish ..." reports a check that ran (FixtureCa16ca2Tests).
    return bool(m) and not re.search(r'\b(?:no|none|nothing|neither)\b[^,;]{0,60}$', bare[:m.start()], re.I)


# "was not checked" says the opposite and is what a deck-reported figure should say.
_DENIED_CHECK_SUBJECT = (r'\b(?:neither|none)\b(?:\s+(?:of\s+)?[\w-]+){0,4}?\s+(?:was|were|has\s+been|have\s+been|is|are)\s+'
                         r'(?:ever\s+)?(?:independently\s+|externally\s+|separately\s+)?checked\b|'
                         r'\bno\s+(?:external\s+|independent\s+)?check\s+(?:was|has\s+been)\s+(?:run|made|performed|done)\b')
_DECK_LABEL = re.compile(r'\b(?:deck|self|company)[- ]reported\b|\b(?:the\s+)?(?:company|deck)\s+states?\b', re.I)
# "were not independently checked [S12][S13]" (fixture order cc33a860) says not checked too.
# "neither figure was checked against an external source" (fixture order ff8a4880, of [S12] and [S16]) says it too.
_NOT_CHECKED = re.compile(r'\b(?:not|never)\s+(?:been\s+)?(?:independently\s+|externally\s+|separately\s+)?'
                          r'(?:checked|verified)\b|\bunchecked\b|' + _DENIED_CHECK_SUBJECT, re.I)
# Only "checked" is denied outright. "not independently verified [C6]" is true of a check that found nothing.
_DENIES_CHECK = re.compile(r'\b(?:not|never)\s+(?:been\s+)?(?:independently\s+|externally\s+|separately\s+)?checked\b|'
                           r'\bunchecked\b|' + _DENIED_CHECK_SUBJECT, re.I)
# Money, a percentage or a grouped count -- never a bare year, which a claim about another figure shares.
_FIGURE_TOKEN = re.compile(r'[$€£]\d[\d,.]*(?:\s*(?:million|billion|thousand|[kmb]\b))?|\d[\d,.]*\s*%|'
                           r'\b\d{1,3}(?:,\d{3})+\b', re.I)


def _cited_refs(sentence):
    return [r.strip() for group in _GROUP.finditer(sentence) for r in re.split(r'[,;]', group.group(1))]


def _names_a_person(bare, match, items):
    """The founder word is a role given to someone: "co-founder(s)", or a person a Team item names."""
    if re.match(r'co-?', match.group(0), re.I):
        return True
    from .deck_lines import FOUNDER_LINE
    names = {m.group('name') for item in items for m in [FOUNDER_LINE.match(item.statement or '')] if m}
    return any(name in bare for name in names)


def _founder_disclosed(sentence, items):
    """True when the founder wording is backed: a cited item, or (uncited) any item, says founder."""
    statements = {item.ref: item.statement or '' for item in items}
    cited = [r for r in _cited_refs(sentence) if r in statements]
    pool = [statements[r] for r in cited] if cited else statements.values()
    return any(_FOUNDER_WORD.search(text) for text in pool)


def _unchecked_refs(sentence, items):
    """Cited statement items whose figure no claim item carries: never checked against another source."""
    by_ref = {item.ref: item for item in items}
    claimed = [item.statement or '' for item in items if item.kind == 'claim']
    out = []
    for ref in _cited_refs(sentence):
        item = by_ref.get(ref)
        if item is None or item.kind != 'statement':
            continue
        figures = {f.group(0).strip() for f in _FIGURE_TOKEN.finditer(item.statement or '')}
        if not figures:
            continue
        if item.statement in claimed or any(f in text for f in figures for text in claimed):
            continue
        out.append(ref)
    return out


def _denied_but_checked(clause, items):
    """Refs a clause says were not checked although a check record covers them: a claim ref, or a statement whose
    figure a claim carries. A clause that also says something was checked is left alone: which refs each half
    governs cannot be read off it."""
    bare = _REF.sub('', clause)
    if not _DENIES_CHECK.search(bare) or _CHECKED.search(_NOT_CHECKED.sub('', bare)) or _proposed(clause):
        return []
    by_ref = {item.ref: item for item in items}
    unchecked = set(_unchecked_refs(clause, items))
    out = []
    for ref in _cited_refs(clause):
        item = by_ref.get(ref)
        if item is None or ref in unchecked or ref in out:
            continue
        if item.kind == 'claim' or (item.kind == 'statement' and _FIGURE_TOKEN.search(item.statement or '')):
            out.append(ref)
    return out


def fix_roles(sentence):
    for pattern, word in _ROLE_REPLACEMENTS:
        sentence = pattern.sub(lambda m, w=word: w.capitalize() if m.group(0)[0].isupper() else w, sentence)
    return sentence


# Figures no source check covers: a deck states them, nothing compares them.
# Named beside check wording only when a claim item states that metric
# (QA order 83dc3b10: "gross margin, net loss ... were checked but could not be
# confirmed [C1, C3, C4]" -- no claim was ever made for either).
UNCHECKED_TOPICS = {
    'gross margin': re.compile(r'\bgross\s+margins?\b', re.I),
    'net loss': re.compile(r'\bnet\s+loss(?:es)?\b', re.I),
    'cash on hand': re.compile(r'\bcash\s+(?:on\s+hand|balance|position)\b', re.I),
    'burn': re.compile(r'\bburn(?:\s+rate)?\b', re.I),
    'churn': re.compile(r'\bchurn\b', re.I),
    'pricing': re.compile(r'\b(?:pricing|subscription\s+price|(?:setup|set-up|implementation|onboarding)\s+fees?)\b', re.I),
    'patents': re.compile(r'\bpatents?\b', re.I),
}


def _unchecked_topics(clause, items):
    """Metrics the clause names that no claim item states."""
    claimed = ' '.join(item.statement or '' for item in items if item.kind == 'claim')
    return [name for name, pattern in UNCHECKED_TOPICS.items()
            if pattern.search(clause) and not pattern.search(claimed)]


# A gap the memo states. Each topic: (how a sentence names it, how an item states it).
# The topic sits before these ("Customer count: Not disclosed") ...
_GAP = re.compile(r'\b(?:not\s+(?:been\s+)?(?:disclosed|stated|found|provided|given|available|extracted)|undisclosed|'
                  r'(?:is|are|remains?)\s+(?:entirely\s+)?(?:absent|missing|unknown)|entirely\s+absent)\b', re.I)
# ... and after these ("neither cash on hand nor burn rate is disclosed").
_GAP_BEFORE = re.compile(r'\b(?:neither|no)\b', re.I)
_GAP_CLAUSE = re.compile(r';|\.\s|,?\s+\b(?:but|while|whereas|although)\b', re.I)
GAP_TOPICS = {
    'customer count': (re.compile(r'\b(?:customer|client|user|practice)\s+count\b|\bnumber\s+of\s+(?:active\s+)?'
                                  r'(?:paying\s+)?(?:customers|clients|users|practices)\b', re.I),
                       lambda i: i.kind == 'statement' and i.category in ('Traction', 'Reach', 'Contracts')
                       and re.search(r'\d', i.statement) and '%' not in i.statement
                       and re.search(r'\b(?:customers?|clients?|practices|users?|subscribers?|accounts?|'
                                     r'hospitals?|clinics?|patients?|students?|contracts?)\b', i.statement, re.I)),
    # "No market segmentation, growth rate, or serviceable addressable market figure was found" beside "Serviceable
    # market: roughly 6,500 mid-size 3PL sites in the U.S." (QA deck Pallet Ledger, slide 5; fixture order 3648aabe).
    'serviceable market': (re.compile(r'\bserviceable\s+(?:addressable\s+)?market\b|\bSAM\b', re.I),
                           lambda i: i.kind == 'statement' and re.search(r'\d', i.statement)
                           and re.search(r'\bserviceable\s+(?:addressable\s+)?market\b|\bSAM\b', i.statement, re.I)),
    'burn rate': (re.compile(r'\bburn(?:\s+rate)?\b', re.I),
                  lambda i: re.search(r'\bburn\b', i.statement, re.I) and re.search(r'\d', i.statement)),
    'cash on hand': (re.compile(r'\bcash(?:\s+on\s+hand|\s+balance|\s+position)\b', re.I),
                     lambda i: re.search(r'\bcash\s+(?:on\s+hand|balance|position)\b', i.statement, re.I)
                     and re.search(r'\d', i.statement)),
    'churn': (re.compile(r'\bchurn\b', re.I), lambda i: re.search(r'\bchurn\b.*\d\s*%', i.statement, re.I)),
    'retention': (re.compile(r'\bretention\s+rate|\bnet\s+revenue\s+retention\b', re.I),
                  lambda i: re.search(r'\bretention\b.*\d\s*%', i.statement, re.I)),
    'gross margin': (re.compile(r'\bgross\s+margin\b', re.I),
                     lambda i: re.search(r'\bgross\s+margin\b.*\d\s*%', i.statement, re.I)),
    'net loss': (re.compile(r'\bnet\s+loss\b', re.I), lambda i: re.search(r'\bnet\s+loss\b', i.statement, re.I)),
    'setup fee': (re.compile(r'\b(?:setup|set-up|implementation|onboarding)\s+fees?\b', re.I),
                  lambda i: re.search(r'\b(?:setup|set-up|implementation|onboarding)\s+fee', i.statement, re.I)),
    # A prose deck states these in sentences (QA deck Brindle Bay), and the memo called each one
    # undisclosed once extraction missed it: "Use of proceeds: Not disclosed" beside slide 10's "About
    # half of the round will go to district sales", "Pricing: Not disclosed" beside an 18% commission.
    'use of funds': (re.compile(r'\buse\s+of\s+(?:funds|proceeds)\b|\ballocation\s+of\s+(?:the\s+)?'
                                r'(?:raise|round|proceeds)\b', re.I),
                     lambda i: i.kind == 'statement' and i.category == 'Funding' and USE_OF_FUNDS.search(i.statement)),
    'pricing': (re.compile(r'\b(?:pricing|price\s+points?|take\s+rate|commission(?:\s+rate)?)\b', re.I),
                lambda i: i.kind == 'statement' and i.category == 'Revenue'
                and re.search(r'\bper\b|\bcommission\b|\btake\s+rate\b|\bsubscription\b|\bfee\b',
                              i.statement, re.I) and re.search(r'\d', i.statement)),
    'problem': (re.compile(r'\bproblem\s+statement\b|\bproblem\s+(?:the\s+company\s+)?(?:addresses|solves)\b', re.I),
                lambda i: i.kind == 'statement' and i.category == 'Problem'),
    'product description': (re.compile(r'\bproduct\s+description\b|\bdescription\s+of\s+the\s+product\b', re.I),
                            lambda i: i.kind == 'statement' and i.category == 'Product'),
    'signed contracts': (re.compile(r'\bcontract\s+count\b|\bnumber\s+of\s+(?:signed\s+|existing\s+)?'
                                    r'(?:[a-z-]+\s+)?contracts\b|\b(?:signed|existing)\s+(?:[a-z-]+\s+)?contracts?\b', re.I),
                         lambda i: i.kind == 'statement' and i.category == 'Contracts'),
    'gross bookings': (re.compile(r'\b(?:gross\s+)?bookings\b|\bGMV\b', re.I),
                       lambda i: i.kind == 'statement' and i.category == 'Bookings'),
    # "sales headcount plans are not disclosed" beside "9 full-time employees" (fixture order d01220fd): hiring plans
    # and a function's own headcount are not the company headcount the deck states.
    'headcount': (re.compile(r'(?<!\bsales\s)(?<!\bmarketing\s)(?<!\bengineering\s)(?<!\btarget\s)(?<!\bplanned\s)'
                             r'(?<!\bfuture\s)(?<!\bhiring\s)\b(?:headcount|employee\s+count|number\s+of\s+employees)\b'
                             r'(?!\s+(?:plans?|targets?|growth|forecasts?|projections?|budgets?|additions?|expansion|by\s+function))',
                             re.I),
                  lambda i: i.category in ('Team', 'employees') and re.search(r'\d', i.statement)
                  and re.search(r'\b(?:employ\w*|people|staff|full[- ]time)\b', i.statement, re.I)),
}


def _stated_beside(topic, owner, sentence, items):
    """
    The customer-count gap is true where the deck states a different count and the sentence gives it:
    "The deck states 9,800 students served since launch [S10] but no paying-customer count". Students
    served, tutors and signed contracts are not paying customers (QA deck Brindle Bay).
    """
    item = next((i for i in items if i.ref == owner), None)
    if topic != 'customer count' or item is None or item.category not in _OTHER_COUNTS:
        return False
    figures = re.findall(r'\d[\d,]*', item.statement or '')
    return any(f in sentence for f in figures if len(f) > 1) or owner in _cited_refs(sentence)


_OTHER_COUNTS = ('Reach', 'Supply', 'Contracts')


_LATER_FIGURE = re.compile(r'\b(?:after|since|subsequent|later|more\s+recent|newer|updated|current(?:ly)?|'
                           r'as\s+of\s+the\s+report\s+date|beyond|closer\s+to|nearer(?:\s+to)?|report\s+date)\b', re.I)


_GAP_VERB = re.compile(r'(?<!-)(?<!,\s)\b(?:disclosed|stated|given|provided|found)\b(?!\s+(?:commercial|figures?|terms?|'
                       r'structure|price|amounts?|metrics?)\b)', re.I)


_CONFIRMATION_OF = re.compile(r'(?:\b(?:independent|independently|external|third-party|public)\s+)?\b(?:confirmation|'
                              r'verification|corroboration|validation|substantiation|audit)\s+(?:of|for)\b', re.I)


# "No source or methodology connecting the serviceable market estimate to the stated pricing … was found" (fixture
# round P13, Pallet f5214d11): a missing source or method for a figure is not a missing figure. QA flag only
# (`source_gaps`, ZELDA_IC_MEMO_EVIDENCE_RENDERER), so the flag-off memo is unchanged.
_SOURCE_HEAD = re.compile(r'\s*(?:[\w-]+\s+){0,2}?(?:sources?|methodolog(?:y|ies)|basis|derivation|attribution)\b', re.I)
_SOURCE_OF = re.compile(r'(?:\b(?:independent|external|third-party|outside|stated|cited|named|its|a|any|the)\s+)?\b'
                        r'(?:sources?|methodolog(?:y|ies)|basis|derivation)\s+(?:of|for|behind)\b', re.I)
_SOURCE_OWNED = re.compile(r"['’]s\s+(?:stated\s+|cited\s+)?(?:sources?|methodology|basis|derivation)\b", re.I)


def _false_gaps(bare, items, source_gaps=False):
    """(topic, ref) for each topic the sentence calls undisclosed that an item states. `source_gaps`: a missing
    source or methodology for a figure is not read as the figure missing (QA flag)."""
    out = []
    for clause in _GAP_CLAUSE.split(bare):
        if not clause:
            continue
        after = _GAP.search(clause)
        # The verb is a predicate, not an adjective: "deck-stated figures", "a specific, stated commercial structure"
        # (fixture order d01220fd) say nothing is missing.
        verb = _GAP_VERB.search(clause)
        before = _GAP_BEFORE.search(clause[:verb.start()]) if verb else None
        if source_gaps and before and _SOURCE_HEAD.match(clause[before.end():]):
            # The "no" governs the source. A later "no … stated" in the clause is read on its own: "No source is given
            # for the 6,500 sites, and no serviceable market is given".
            later = _GAP_BEFORE.search(clause, verb.end())
            later_verb = _GAP_VERB.search(clause, later.end()) if later else None
            before, verb = (later, later_verb) if later_verb else (None, verb)
        # "no explanation for how the net revenue figure, gross bookings and the stated commission relate" (fixture
        # order 390ea2dd): the "no" governs the explanation, not the figures it names.
        # "No external evidence was found for ... customer count, employee count" (fixture order d01220fd): the "no"
        # governs the confirmation, not the figures the deck states.
        if before and re.match(r'\s*(?:[\w-]+\s+){0,2}?(?:explanation|reason|reconciliation|breakdown|clarification|'
                               r'evidence|confirmation|corroboration|verification|validation|substantiation|support|'
                               r'match)(?:e?s)?\b', clause[before.end():], re.I):
            before = None
        # "requires no new hardware and installs ... [S22], and that ... a setup fee ... [S10, S11]": a "no" whose
        # phrase runs past a citation governs something the cited records state, not a gap.
        if before and verb and _REF.search(clause[before.end():verb.start()]):
            before = None
        # "no burn rate or cash on hand is disclosed, ... given the net loss [S13]": only what the
        # "no" governs, up to its verb, is called missing (QA order 90e85449).
        scopes = ([clause[:after.start()]] if after else []) + ([clause[before.end():verb.start()]] if before else [])
        # A later figure is missing, not the dated one: "no cash balance dated after June 30, 2026 is
        # provided", "Cash position after June 2026 is unknown" (QA order 182b9ed7).
        scopes = [sc for sc in scopes if not _LATER_FIGURE.search(sc)]
        # "Independent confirmation of customer count and revenue figures is absent [C2, C5]" (fixture order
        # e3cb954c): the confirmation is missing, not the figure the deck states.
        scopes = [sc[:c.start()] if (c := _CONFIRMATION_OF.search(sc)) else sc for sc in scopes]
        if source_gaps:
            # "The source of the serviceable market figure is not stated", "the market figure's source is not given".
            scopes = [sc[:c.start()] if (c := _SOURCE_OF.search(sc)) else sc for sc in scopes
                      if not _SOURCE_OWNED.search(sc)]
        if not scopes:
            continue
        # "No net loss figure for the January–September 2026 period is stated" beside "2025 net loss: $1.2 million"
        # (fixture order c4b8a5fa): a gap for a year no stating item covers is a true gap.
        years = {y for scope in scopes for y in re.findall(r'\b(?:19|20)\d{2}\b', scope)}
        for topic, (named, stated) in GAP_TOPICS.items():
            if not any(named.search(scope) for scope in scopes):
                continue
            owner = next((i.ref for i in items if i.statement and stated(i)
                          and (not years or years & set(re.findall(r'\b(?:19|20)\d{2}\b', i.statement)))), None)
            if owner:
                out.append((topic, owner))
    return out


_ITEM_DATE = re.compile(r'\b(?:(?:January|February|March|April|May|June|July|August|September|October|November|'
                        r'December)\s+(?:\d{1,2},\s+)?\d{4}|[HQ][1-4]\s+\d{4}|(?:fiscal|FY|calendar)\s*\d{4})\b', re.I)
# "neither of which carries a stated date" said of "Net revenue for calendar 2025 was $1.1 million"
# (QA deck Brindle Bay): the same finding as "undated".
_UNDATED = re.compile(r'\bundated\b|\b(?:carr(?:y|ies)|has|have|with)\s+no\s+(?:stated\s+)?(?:date|period)\b|'
                      r'\bneither(?:\s+of\s+(?:which|them|these|the\s+two)|\s+figure)?\s+(?:carries|has|gives|states)\s+a\s+'
                      r'(?:stated\s+)?(?:date|period)\b|\bwithout\s+a\s+(?:stated\s+)?(?:date|period)\b|\bnot\s+dated\b', re.I)

# A conclusion about unit economics needs an item that measures them (QA order bcc42cff:
# "the unit economics are favourable at the stated price points" from prices alone).
_GOOD = r'(?:favou?rable|attractive|strong|healthy|positive|sound|compelling|viable|proven)'
_UNIT_ECONOMICS = re.compile(rf'\bunit\s+economics\s+(?:(?:are|is|look|looks|appear|appears|seem|seems|would\s+be|'
                             rf'could\s+be|may\s+be|remain)\s+)?{_GOOD}\b|\b{_GOOD}\s+unit\s+economics\b', re.I)
_ESTABLISHES_UNIT_ECONOMICS = re.compile(r'\bCAC\b|customer\s+acquisition\s+cost|\bLTV\b|lifetime\s+value|'
                                         r'\bpayback\b|contribution\s+margin', re.I)


def _clause_of(text, at):
    """The ;-clause of `text` around position `at`."""
    start = text.rfind(';', 0, at) + 1
    end = text.find(';', at)
    return text[start:end if end >= 0 else len(text)]


_SCENARIO_LABEL = re.compile(r'(?:[-•*]\s+|\d+\.\s+)?(?:Disclosed|Missing|A\s+reviewer\s+could\s+ask):\s*', re.I)


def _drop_clause(sentence, word):
    """The sentence without the ;-clause holding `word`, or None when that clause is all it says."""
    parts = re.split(r'(;\s*)', sentence)
    clauses = parts[0::2]
    hit = next((i for i, c in enumerate(clauses) if word.lower() in _REF.sub('', c).lower()), None)
    if hit is None or len(clauses) == 1:
        return None
    kept = [c.strip() for i, c in enumerate(clauses) if i != hit]
    out = '; '.join(kept).rstrip(' ;')
    # "Disclosed: <growth clause>; the company separately states ..." keeps "Disclosed:" (fixture order ff8a4880).
    label = _SCENARIO_LABEL.match(clauses[hit].strip()) if hit == 0 else None
    if label:
        lead = sentence[:len(sentence) - len(sentence.lstrip())]
        return lead + label.group(0) + out[:1].upper() + out[1:]
    if sentence.rstrip()[-1:] in '.?!' and out[-1:] not in '.?!':
        out += '.'
    lead = sentence[:len(sentence) - len(sentence.lstrip())]
    return lead + out[:1].upper() + out[1:]


# Reader-facing text names no pipeline field, status code or score.
_JARGON = re.compile(r'\bas_of\b|\bno_claims\b|\bconfidence\s+(?:rating|score|level)\b|\bconfidence\s+of\s+\d+|'
                     r'\b(?:a|its)\s+confidence\s+(?:of\s+)?\d+', re.I)
# Status codes are reworded in place (strip_process_wording), not removed with their sentence.
# "pending" stays pending: a patent the deck calls pending is never granted.
_PATENT_GRANTED = re.compile(r'\b(?:patented|(?:granted|issued)\s+patents?|patents?\s+(?:(?:were|was|has\s+been|have\s+been)\s+)?'
                             r'(?:granted|issued))\b', re.I)

# Words that tie no sentence to one item.
_GENERIC = frozenset(
    'about after also average based been before company companies confirmation deck each estimate estimated '
    'evidence from have independent independently into more only other over same slide stated states than '
    'that their them they this total under which with year years approximately figure figures'.split())
_TOKEN = re.compile(r"[a-z][a-z'-]{2,}|[$€£]?\d[\d,.]*%?")
_SHORT = frozenset('the and for but not any are was has its our per who how why all can may one two new'.split())


def _tokens(text):
    out = set()
    for token in _TOKEN.findall((text or '').lower()):
        if token[0].isalpha():
            if token not in _GENERIC and token not in _SHORT:
                # "site count" names "23 warehouse sites" (fixture order 33c39b90): a plural and its singular are
                # one word.
                if len(token) > 4 and token.endswith('s') and not token.endswith(('ss', 'us', 'is')):
                    token = token[:-1]
                out.add(token[:5])
        else:
            out.add(token.rstrip('.,').lstrip('$€£'))
    return out


# "every financial and funding claim [C1, C3, C4, C5]": a set cited as a set.
_SUMMARY_CITATION = re.compile(r'\b(?:every|all|each|these|those|metrics|figures|claims|counts|numbers|statements)\b', re.I)


# A sentence about what the one before it named.
_REFERS_BACK = re.compile(r'\b(?:compared|comparison|versus|vs\.?|both|these|those|either|neither|'
                          r'the\s+(?:two|monthly|annual|first|second|latter|former|other)\s+(?:figures?|counts?|numbers?)|'
                          r'the\s+(?:figure|number|count)|this\s+(?:figure|number|count))\b', re.I)


_FIGURE = re.compile(r'(?<![\d.])\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?|(?<![\d.])\d+(?:\.\d+)?')


def _figures(text):
    """Figures with their separators removed ("140 000+" and "140,000+" are one figure); a bare year is a date."""
    out = set()
    for raw in _FIGURE.findall(text or ''):
        if re.fullmatch(r'(?:19|20)\d{2}', raw):
            continue
        out.add('#' + re.sub(r'[ ,]', '', raw))
    return out


def _support(item, text):
    """What `text` says that the item's statement also says: words, and figures however written."""
    said = _REF.sub('', text)
    words = {t for t in _tokens(item.statement) if t[:1].isalpha()} & {t for t in _tokens(said) if t[:1].isalpha()}
    return words | (_figures(item.statement) & _figures(said))


def _strong(support):
    """A figure, or two words: one shared word ("independent", "practice") is not support."""
    return len(support) >= 2 or any(t.startswith('#') for t in support)


def _stray_refs(sentence, items, context_before=''):
    """(ref, group text) for a cited item that shares nothing with the text it is cited for."""
    by_ref = {item.ref: item for item in items if item.kind in ('statement', 'claim')}
    claims = [item for item in items if item.kind == 'claim']
    out = []
    for segment, refs, group in _segments(sentence):
        if len(refs) < 2:
            continue
        if _SUMMARY_CITATION.search(segment):
            if _PRONOUN_THESE.search(segment) and not _SUMMARY_NOUN.search(segment):
                out.extend(_weak_statement_refs(refs, by_ref, sentence, group))
            continue
        # A checked claim the text names by topic ("Revenue, ARR, and customer count were checked ... [C2, C4, C5,
        # C6]") is cited for its recorded result, whatever words its statement uses (fixture order eae50a85).
        named = _broadly_named_checks(segment, [c for c in claims if c.ref in refs]) & set(refs)
        refs = [r for r in refs if r not in named]
        if not refs or (named and len(refs) < 1):
            continue
        # The whole sentence: "overstated compared with the page-99 count [S2, S3]" compares
        # two items the sentence named earlier.
        said = _tokens(_REF.sub('', f'{context_before} {sentence}' if _REFERS_BACK.search(sentence) else sentence))
        # An item's category names what it is about too ("product", "funding raised").
        strays = [r for r in refs if r in by_ref
                  and not (_tokens(f'{by_ref[r].statement} {(by_ref[r].category or "").replace("_", " ")}') & said)]
        # Only where another cited item plainly states what this sentence says: a
        # vague back-reference ("before the number can be evaluated [C2, C3]") is left.
        own = _tokens(_REF.sub('', sentence))
        anchored = any(_tokens(by_ref[r].statement) & own for r in refs if r in by_ref and r not in strays)
        # Beside a named check, only an item sharing nothing at all with the text is stray.
        anchored = anchored or bool(named)
        if strays and anchored and (len(strays) < len(refs) or named):
            out.extend((r, group.group(0)) for r in strays)
            continue
        # Per claim: the text this group closes. An item that shares at most one word with it,
        # beside an item that plainly states it, is not cited for it ("connects to Dentrix and
        # Eaglesoft practice-management systems [S19, S23]": S19 only shares "practice";
        # "proceeds allocated to compliance [S18, S20]": S18 only shares a prefix; QA 8728873d).
        if _REFERS_BACK.search(sentence):
            continue
        support = {r: _support(by_ref[r], segment) for r in refs if r in by_ref}
        if any(_strong(s) for s in support.values()):
            # "the stated burn rate and the June 30, 2026 cash balance [S12, S13]" (fixture order 55c34f77): one
            # shared word is support when it names the item's own metric.
            weak = [r for r, s in support.items() if not _strong(s) and not _names_its_metric(by_ref[r], segment)]
            if weak and len(weak) < len(refs):
                out.extend((r, group.group(0)) for r in weak)
    return out


# "how are these reflected in ..." points at what the sentence named; "every financial claim", "these figures" and
# "those funds" name a set the citations belong to.
_PRONOUN_THESE = re.compile(r'\b(?:these|those)\b(?=\s+(?:are|were|is|was|have|has|had|\w+ed|\w+ing)\b|\s*[,.?;)]|\s*$)',
                            re.I)
_SUMMARY_NOUN = re.compile(r'\b(?:every|all|each|metrics|figures|claims|counts|numbers|statements)\b', re.I)


def _weak_statement_refs(refs, by_ref, text, group):
    """A "these"/"both" sentence points across itself, so each cited statement is held to the whole text: one that
    shares at most a word with it, beside one that plainly states it, is not cited for it ("how are these reflected
    in the stated 1.4% monthly logo churn ... [S17, S8]", fixture order 03593351: S8 is the $299 price)."""
    support = {r: _support(by_ref[r], text) for r in refs if r in by_ref and by_ref[r].kind == 'statement'}
    if not any(_strong(v) for v in support.values()):
        return []
    weak = [r for r, v in support.items() if not _strong(v) and not _names_its_metric(by_ref[r], text)]
    return [(r, group.group(0)) for r in weak] if weak and len(weak) < len(refs) else []


_COUNTED_UNIT = re.compile(r'\b\d[\d,]*\s+(?:[\w-]+\s+){0,2}?(?P<unit>site|seat|user|location|store|practice|clinic|'
                           r'facility|school|account|customer|client|warehouse)s?\b', re.I)


def _names_its_metric(item, text):
    bare = _REF.sub('', text)
    if any(p.search(item.statement or '') and p.search(bare) for p in UNCHECKED_TOPICS.values()):
        return True
    statement = item.statement or ''
    # "the basis for the ARR figure ... [S13, S2, S6, S10]" names slide 4's "Annual recurring revenue (ARR): $840,000"
    # by its abbreviation, and "site count" names "11 paying customers across 23 warehouse sites" by its unit
    # (fixture order 33c39b90: the fallback dropped both).
    label = re.match(r'\s*([^:]{2,80}):', statement)
    if label and any(re.search(rf'\b{a}\b', bare) for a in re.findall(r'\(([A-Z]{2,6})\)', label.group(1))):
        return True
    return any(re.search(rf'\b{u}\s+counts?\b|\bnumber\s+of\s+(?:[\w-]+\s+)?{u}s\b', bare, re.I)
               for u in {m.group('unit').lower() for m in _COUNTED_UNIT.finditer(statement)})


def _drop_ref(sentence, ref, group_text):
    """The sentence with `ref` taken out of its citation group (the first group that still holds it)."""
    for group in _GROUP.finditer(sentence):
        refs = [r.strip() for r in re.split(r'[,;]', group.group(1))]
        if ref in refs and len(refs) > 1:
            refs.remove(ref)
            return sentence[:group.start()] + f'[{", ".join(refs)}]' + sentence[group.end():]
    return sentence


# Pronouns no deck item establishes: the person is named instead.
_PRONOUN = re.compile(r'\b(?:she|he|her|hers|him|his|herself|himself)\b', re.I)
_OBJECT_FOLLOWS = re.compile(r'\s*(?:[.,;:)\]\[]|$|(?:as|at|to|in|on|for|from|with|and|or|but|by|of|is|was|has)\b)', re.I)


def fix_pronouns(text, items):
    """The text with he/she/his/her replaced by the person's name when no item uses that pronoun."""
    if not isinstance(text, str):
        return text
    evidence = ' '.join(item.statement or '' for item in items)
    if _PRONOUN.search(evidence):
        return text
    from .deck_lines import FOUNDER_LINE
    names = [m.group('name') for item in items for m in [FOUNDER_LINE.match(item.statement or '')] if m]
    if not names:
        return text

    def person_before(at):
        best = None
        for name in names:
            position = text.rfind(name, 0, at)
            if position >= 0 and (best is None or position > best[0]):
                best = (position, name)
        return best[1] if best else None

    out, last = [], 0
    for m in _PRONOUN.finditer(text):
        name = person_before(m.start())
        if not name:
            continue
        word = m.group(0).lower()
        if word in ('his', 'hers') or (word == 'her' and not _OBJECT_FOLLOWS.match(text, m.end())):
            new = f"{name}'s"
        else:
            new = name
        out.append(text[last:m.start()] + new)
        last = m.end()
    return ''.join(out) + text[last:]


# Process wording a reader cannot use: what the pipeline extracted, gap markers.
_PROCESS_WORDING = (
    (re.compile(r'\b(?:was|were|has\s+been|have\s+been)\s+extracted\s+from\s+the\s+(?:document|deck)\b', re.I),
     'appears in the deck'),
    # "no risk statement was extracted;" (QA order 8bdfaf78)
    (re.compile(r'\b(?:were|have\s+been)\s+extracted\b(?!\s+(?:from|in|figures?))', re.I), 'appear in the deck'),
    (re.compile(r'\b(?:was|has\s+been)\s+extracted\b(?!\s+(?:from|in|figures?))', re.I), 'appears in the deck'),
    (re.compile(r'\b(?:in|from|within)\s+the\s+extracted\s+(?:evidence|material|data|text)\b', re.I),
     lambda m: m.group(0).split()[0] + ' the deck'),
    (re.compile(r'\bthe\s+extracted\s+(?:evidence|material|data)\b', re.I), 'the deck'),
    # "No risk statement extracted:" (QA order 39243d97)
    (re.compile(r'\s+extracted\b(?=\s*[:;,.)\]]|\s*$)', re.I), ' in the deck'),
    # "The structured extraction did surface ..." (QA order 39243d97)
    (re.compile(r'\b(?:the|this)\s+(?:structured\s+)?extraction(?:\s+(?:pass|step|process))?\b', re.I),
     'this review'),
    (re.compile(r'\s*\[gaps?\]', re.I), ''),
    # "as noted in this review gaps" (fixture order 47679f4c): commentary about the review, not the deck.
    (re.compile(r',?\s*as\s+(?:noted|listed|flagged|shown|recorded)\s+in\s+(?:this|the)\s+(?:review|extraction|evidence)'
                r'(?:[\'’]s)?(?:\s+gaps?)?\b', re.I), ''),
    (re.compile(r',\s*gaps?\]', re.I), ']'),
    (re.compile(r'\s*\(gaps?\)', re.I), ''),
    (re.compile(r'\b(?:carr(?:y|ies)|ha(?:ve|s)|returned?)\s+(?:an?\s+|the\s+)?INSUFFICIENT\s+(?:status|results?|verdicts?)'),
     'could not be confirmed'),
    (re.compile(r'\bINSUFFICIENT\b'), 'unconfirmed'),
    (re.compile(r'\bSELF_REPORTED\b'), 'deck-reported'),
    (re.compile(r'\bCONTRADICTED\b'), 'contradicted'),
)


_MONEY_FIGURE = re.compile(r'[$€£]\s?(\d[\d,]*(?:\.\d+)?)')


def add_missing_financials(text, items):
    """
    The financial summary with a bullet for each deck Financials item (cash, burn, net loss) whose
    figure it never gives, worded as the deck dates it. QA order 8728873d left out "Average monthly
    burn: $210,000 in H1 2026" while citing it elsewhere.
    """
    if not isinstance(text, str) or not text.strip():
        return text
    flat = text.replace(',', '')
    marker = next((m.group(1) for m in re.finditer(r'^\s*([•\-*])\s', text, re.M)), '•')
    added = []
    for item in items:
        if item.kind != 'statement' or (item.category or '') != 'Financials':
            continue
        figures = [f.replace(',', '') for f in _MONEY_FIGURE.findall(item.statement or '')]
        if not figures or any(re.search(rf'(?<![\d.]){re.escape(f)}(?![\d])', flat) for f in figures):
            continue
        label, _, rest = (item.statement or '').partition(':')
        if not rest.strip():
            label, rest = 'Financial figure', item.statement
        added.append(f'{marker} {label.strip()}: deck-reported {rest.strip()} [{item.ref}].')
    # A raise with no stated price terms (Harborline slide 10: "Seeking $6 million Series A, priced round"; Pallet
    # slide 11: "Raising $4.0 million seed round on a SAFE"): the gap is stated beside what the deck does say.
    raise_item = next((i for i in items if i.kind == 'statement' and _RAISE_STATED.search(i.statement or '')), None)
    if (raise_item and not any(_VALUATION_WORDS.search(i.statement or '') for i in items if i.kind == 'statement')
            and not _VALUATION_WORDS.search(text)):
        terms = ('a valuation cap or discount' if re.search(r'\bSAFE\b', raise_item.statement) else
                 'a pre-money valuation')
        added.append(f'{marker} Valuation: The deck states \u201c{raise_item.statement.strip().rstrip(".")}\u201d '
                     f'[{raise_item.ref}] but does not state {terms}.')
    return text.rstrip() + '\n' + '\n'.join(added) if added else text


_RAISE_STATED = re.compile(r'\b(?:raising|seeking|raise)\b(?:[^.]|\.(?=\d))*\b(?:round|series\s+[a-z]|seed|SAFE|note)\b', re.I)
_VALUATION_WORDS = re.compile(r'\bvaluation|\bpre-money\b|\bpost-money\b|\bvaluation\s+cap\b|\bcap\s+of\b', re.I)
# A competitor is named when a record says whom the company competes with.
_NAMES_COMPETITOR = re.compile(r'\b(?:compete[sd]?\s+with|competitors?\s+(?:include|are|such\s+as)|versus|vs\.?)\s+[A-Z]')
_COMPETITION = re.compile(r'\bcompet\w*|\bincumbents?\b|\brivals?\b', re.I)


# -- What Would Change the Picture: the recommendation, then the evidence from the records -------------------------
# The model writes the diligence recommendation; what the deck states, omits and had checked is rendered from the
# records for each figure the section names (fixture orders 9d03c36d: "the revenue, net loss, gross margin, and burn
# figures the deck reports ... [S2]" where no burn is stated and S2 is ARR; 03593351: "every material financial and
# traction figure in the deck was checked ... [C2]" where four figures were never checked).
def _is_revenue(i):
    s = i.statement or ''
    return (bool(re.search(r'\brevenues?\b', s, re.I)) and not re.search(r'\b(?:ARR|MRR)\b|recurring|retention', s, re.I)
            and bool(_MONEY_VALUE.search(s)))


_PICTURE_TOPICS = (
    # (name, how the memo names it, which record states it)
    ('revenue', r'(?<!recurring )\brevenues?\b(?!\s+retention)', _is_revenue),
    ('ARR', r'\bARR\b|annual\s+recurring', lambda i: re.search(r'\bARR\b|annual\s+recurring', i.statement or '', re.I)),
    ('MRR', r'\bMRR\b|monthly\s+recurring', lambda i: re.search(r'\bMRR\b|monthly\s+recurring', i.statement or '', re.I)),
    ('net loss', r'\bnet\s+loss', lambda i: re.search(r'\bnet\s+loss', i.statement or '', re.I)),
    ('gross margin', r'\bgross\s+margin', lambda i: re.search(r'\bgross\s+margin', i.statement or '', re.I)),
    ('cash on hand', r'\bcash\s+(?:on\s+hand|balance|position)|\bbalance\s+sheet',
     lambda i: re.search(r'\bcash\b(?!\s+flow)', i.statement or '', re.I) and _MONEY_VALUE.search(i.statement or '')),
    ('burn', r'\bburn', lambda i: re.search(r'\bburn', i.statement or '', re.I)),
    ('runway', r'\brunway\b', lambda i: re.search(r'\brunway\b', i.statement or '', re.I)),
    ('customer count', r'\b(?:customer|client|practice)\s+count|\bnumber\s+of\s+(?:paying\s+)?(?:customers|clients|practices)',
     lambda i: (i.category or '').lower() in ('customers', 'traction') and re.search(
         r'\b(?:customers?|clients?|practices|accounts?)\b', i.statement or '', re.I) and re.search(r'\d', i.statement or '')
     and '%' not in (i.statement or '')),
    ('employee count', r'\bemployee\s+count|\bheadcount|\bteam\s+size',
     lambda i: re.search(r'\b(?:employees?|FTEs?|full-time)\b', i.statement or '', re.I) and re.search(r'\d', i.statement or '')),
    ('market size', r'\bmarket\s+size|\baddressable\s+market|\bTAM\b',
     lambda i: (i.category or '').lower() in ('market', 'market_size') and _MONEY_VALUE.search(i.statement or '')),
    ('prior funding', r'\bprior\s+funding|\bfunding\s+(?:raised|to\s+date)|\bpre-seed',
     lambda i: (i.category or '').lower() == 'funding_raised' or ((i.category or '').lower() == 'funding' and re.search(
         r'\b(?:closed|raised)\b', i.statement or '', re.I) and not re.search(r'\b(?:raising|seeking)\b', i.statement or '', re.I))),
    ('churn', r'\bchurn', lambda i: re.search(r'\bchurn', i.statement or '', re.I)),
)
_SCOPE_TOPICS = {
    'financial': {'revenue', 'ARR', 'MRR', 'net loss', 'gross margin', 'cash on hand', 'burn', 'prior funding'},
    'traction': {'revenue', 'ARR', 'MRR', 'customer count', 'churn'},
    'operating': {'customer count', 'employee count'}, 'operational': {'customer count', 'employee count'},
    'commercial': {'revenue', 'ARR', 'MRR', 'customer count'},
}
# What the model asserts about the evidence as it stands (checked, reported, missing); this is rendered from the
# records instead. What evidence *would* do ("would corroborate or contradict") is the recommendation and stays.
_STATE_VERB = r'(?:was|were|is|are|has\s+been|have\s+been|had\s+been|remains?|remained)'
_EVIDENCE_ASSERTION = re.compile(
    rf'\b{_STATE_VERB}\s+(?:not\s+)?(?:(?:independently|externally|publicly|ever|currently|entirely|still|largely|wholly|'
    r'completely)\s+){0,2}(?:checked|corroborated|uncorroborated|'
    r'verified|unverified|confirmed|unconfirmed|undisclosed|absent|missing|omitted|unavailable|impossible|unassessable|'
    r'unknown|not\s+(?:disclosed|stated|provided))\b|'
    r'\bno\s+external\s+evidence|\bconfirm\s+or\s+contradict\s+it\b|'
    r'\b(?:the\s+)?(?:deck|company)\s+(?:reports|states|discloses|gives|provides|cites|omits|(?:explicitly|also)\s+omits)\b|'
    r'\bdeck-reported\b|\b(?:are|is)\s+uncorroborated\b', re.I)
_UNIVERSAL_FIGURES = re.compile(r'\b(?:every|all|each|any|none\s+of\s+the)\b(?P<scope>(?:\s+[\w-]+){0,6}?)\s+'
                                r'(?:figures?|claims?|metrics?|numbers?)\b', re.I)
_ASSERTING_CLAUSE = (
    re.compile(r'\s+(?:that|which)?\s*(?:the\s+)?(?:deck|company)\s+(?:reports|states|discloses|gives|provides|cites)\b', re.I),
    re.compile(r'\s+(?:that|which)\s+(?:is|are|remains?)\s+(?:currently\s+)?[^,;.]*', re.I),
    re.compile(r',?\s+and\s+(?:are|is|were|was|remain\w*|ha(?:s|ve)\s+been)\s+[^,;.]*', re.I),
    re.compile(r',\s+(?:as|since|because|given\s+that|which|where|while|though|although|leaving)\s+[^.;]*', re.I),
)


def _drop_trailing_aside(sentence):
    """An unpaired dash opens a trailing aside; one that asserts something about the evidence goes."""
    dashes = [m for m in re.finditer(r'\s+[—–]\s+', sentence)]
    if len(dashes) % 2 == 1:
        last = dashes[-1]
        tail = re.match(r'[^.;]*', sentence[last.end():]).group(0)
        if _EVIDENCE_ASSERTION.search(tail):
            return sentence[:last.start()] + sentence[last.end() + len(tail):]
    return sentence
_ADJECTIVAL_REPORTED = re.compile(r'\bdeck-reported\s+(?!(?:and|or|but|nor|figures?\s+only)\b)(?=[a-z$])', re.I)
_RECOMMENDS = re.compile(r'\b(?:would|could|should|will|might)\b', re.I)


def _recommendation(text):
    """The model's recommendation without what it asserts about the evidence."""
    kept = []
    for sentence in re.split(r'(?<=[.!?])\s+(?=[A-Z])', _REF.sub('', text).strip()):
        sentence = re.sub(r'\s+([.,;])', r'\1', sentence).strip()
        # "figures that are currently entirely deck-reported and could not be verified, and would ..." (fixture order
        # 22f96ee4): the clause goes whole. Dropping the word first left "currently entirely and could not be verified".
        # "the deck-reported revenue" names a figure and asserts nothing about the evidence.
        for pattern in _ASSERTING_CLAUSE:
            sentence = pattern.sub(lambda m: '' if _EVIDENCE_ASSERTION.search(_ADJECTIVAL_REPORTED.sub('', m.group(0)))
                                   else m.group(0), sentence)
        sentence = re.sub(r'\bdeck-reported\s+', '', sentence, flags=re.I)
        sentence = re.sub(r',\s*,\s*', ' ', sentence)        # an aside between commas went whole
        sentence = _drop_trailing_aside(sentence)
        sentence = re.sub(r'\s+([.,;])', r'\1', re.sub(r'\s{2,}', ' ', sentence)).strip()
        sentence = re.sub(r'[,;]\s*(?=[.!?]?$)', '', sentence)
        if sentence and _RECOMMENDS.search(sentence) and not _EVIDENCE_ASSERTION.search(sentence):
            kept.append(sentence if sentence[-1] in '.!?' else sentence + '.')
    return ' '.join(kept)


def _quote(i):
    return f'“{i.statement.strip().rstrip(".")}” [{i.ref}]'


_RENDERED = re.compile(r'^(?:The\s+deck\s+(?:also\s+)?states\s+\u201c|It\s+does\s+not\s+state\b|'
                       r'.*?\bchecked\s+against\s+public\s+sources:|.*?\b(?:was|were)\s+not\s+checked\s+against\s+'
                       r'public\s+sources\.)')


def render_evidence_picture(text, items):
    if not isinstance(text, str) or not text.strip() or not _EVIDENCE_ASSERTION.search(_REF.sub('', text)):
        return text
    # Already rendered: the recommendation asserts nothing and the rest is the records' own sentences.
    sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', text.strip())
    if any(_RENDERED.match(x) for x in sentences) and not any(
            _EVIDENCE_ASSERTION.search(_REF.sub('', x)) for x in sentences if not _RENDERED.match(x)):
        return text
    statements = [i for i in items if i.kind == 'statement' and (i.category or '').lower() not in ('targets', 'target')
                  and not re.match(r'\s*(?:goal|target|plan)\b', i.statement or '', re.I)]
    claims = [i for i in items if i.kind == 'claim']
    bare = _REF.sub('', text)
    named = [(n, pred, pat) for n, pat, pred in _PICTURE_TOPICS if re.search(pat, bare, re.I)]
    scoped = set()
    for u in _UNIVERSAL_FIGURES.finditer(bare):
        words = {w.lower() for w in u.group('scope').split()}
        hits = [t for w, ts in _SCOPE_TOPICS.items() if w in words for t in ts]
        scoped |= set(hits) if hits else {n for n, _, _ in _PICTURE_TOPICS}
    out = [_recommendation(text)]
    stated, missing = [], []
    for name, pred, _ in named:
        found = [i for i in statements if pred(i)]
        stated.extend(i for i in found if i not in stated)
    for name, pred, pat in named:
        # "This deck does not include our current cash balance or monthly burn" [S13] already says it.
        if not any(pred(i) for i in statements) and not any(re.search(pat, i.statement or '', re.I) for i in stated):
            missing.append(name)
    if stated:
        out.append(f'The deck states {_join_words([_quote(i) for i in stated], "and")}.')
    if missing:
        out.append(f'It does not state {_join_words(missing, "or")}.')
    preds = dict((n, pred) for n, _, pred in _PICTURE_TOPICS)
    topics = [n for n, _, _ in named] + [n for n, _, _ in _PICTURE_TOPICS if n in scoped and n not in {x[0] for x in named}]
    checked = [c for c in claims if any(preds[t](c) for t in topics)]
    for outcome in ('inconclusive', 'source_unavailable', 'conflicting', 'corroborated'):
        group = [c for c in checked if check_outcome(c) == outcome]
        if group:
            labels = _join_words([_check_label(c) for c in group], 'and')
            verb = 'was' if len(group) == 1 else 'were'
            out.append(f'{labels[:1].upper()}{labels[1:]} {verb} checked against public sources: '
                       f'{_OUTCOME_PHRASE[outcome]}.')
    if scoped and checked:
        claimed = ' '.join(c.statement or '' for c in claims)
        unchecked = [i for i in statements if any(preds[t](i) for t in scoped) and (i.statement or '') not in claimed
                     and i not in stated]
        if unchecked:
            verb = 'was' if len(unchecked) == 1 else 'were'
            out.append(f'The deck also states {_join_words([_quote(i) for i in unchecked], "and")}; '
                       f'{"this" if len(unchecked) == 1 else "these"} {verb} not checked.')
    return ' '.join(x for x in out if x)


# "The deck states ... “2025 net loss: $1.2 million” [S13], and “Gross margin: 71% for January–September 2026” [S12].
# Revenue of $560,000 [C4], revenue of $310,000 [C5], and ARR of $840,000 [C6] were checked ..." (fixture order 33c39b90)
# leaves the reader to infer that the margin and the loss were not checked. Each cited figure no check covers is said to
# be unchecked, whatever the draft says about verification.
# "“Raising $4.0 million seed round on a SAFE” [S8] were not checked" (fixture order 3648aabe): the raise is named as
# a phrase, "the stated $4.0 million SAFE raise".
_RAISE_STATEMENT = re.compile(r'^\s*(?:raising|seeking|raise:?)\s+(?P<amount>\$[\d.,]+\s*(?:million|billion|[MBK])?)'
                              r'(?P<rest>.*)$', re.I)
_RAISE_INSTRUMENT = re.compile(r'\b(?:SAFE|convertible\s+notes?|priced\s+round|Series\s+[A-Z]|pre-seed|seed)\b', re.I)


def _figure_label(item):
    statement = (item.statement or '').strip()
    raise_ = _RAISE_STATEMENT.match(statement)
    if raise_:
        instrument = _RAISE_INSTRUMENT.findall(raise_.group('rest'))
        kind = instrument[-1] if instrument else ''
        kind = kind if re.match(r'[A-Z]{2}|Series', kind) else kind.lower()
        return f'the stated {raise_.group("amount").strip()} {kind + " " if kind else ""}raise'
    label = re.match(r'\s*([^:]{2,60}):', statement)
    if label:
        words = label.group(1).strip()
        return words if re.match(r'[A-Z]{2}|\d', words) else words[:1].lower() + words[1:]
    topic = next((name for name, pattern in UNCHECKED_TOPICS.items() if pattern.search(statement)), None)
    return topic or f'“{statement.rstrip(".")}”'


def _outcome_sentences(checks):
    """Each check with its recorded outcome, grouped by outcome."""
    out = []
    for outcome in ('corroborated', 'conflicting', 'source_unavailable', 'inconclusive'):
        group = [c for c in checks if check_outcome(c) == outcome]
        if group:
            labels = _join_words([_check_label(c) for c in group], 'and')
            out.append(f'{labels[:1].upper()}{labels[1:]} {"was" if len(group) == 1 else "were"} checked against public '
                       f'sources: {_OUTCOME_PHRASE[outcome]}.')
    return out


def _unchecked_sentence(unchecked):
    labels = _join_words([f'{_figure_label(i)} [{i.ref}]' for i in unchecked], 'and')
    # A capital opens the sentence, so it is never read as the end of the check sentence before it.
    lead = labels if labels.startswith('the ') else f'the {labels}'
    return f'{lead[:1].upper()}{lead[1:]} {"was" if len(unchecked) == 1 else "were"} not checked against public sources.'


def _checks_for(item, claims):
    """The checks run on a deck figure: the claims stating one of its figures."""
    figures = _figures(item.statement or '')
    return [c for c in claims if figures & _figures(c.statement or '')] if figures else []


# "Disclosed: The company states $560,000 in revenue for January–September 2026 [S4], a 2025 net loss of $1.2 million
# [S13], 11 paying customers across 23 sites [S6], and a gross margin of 71% [S12]; all figures are deck-reported and
# unchecked" (fixture order 1d217604): the revenue and the customer count were checked [C4, C2]. A status said of every
# cited figure at once is rendered per figure from the records: each check with its recorded outcome, labelled by what
# it checked ("customer count of 11", not the site count beside it), and the figures no check covers as unchecked.
_BLANKET_STATUS = re.compile(
    r'(?:[;,]\s*(?:and\s+)?|\.\s+|\s+[—–]\s+)(?:(?:all|each|both|every\s+one)\s+(?:of\s+(?:these|the|them)\s+)?'
    r'(?:(?:figures?|claims?|numbers?|metrics?|statements?)\s+)?|(?:these|those|the)\s+(?:figures|claims|numbers|metrics)\s+)'
    r'(?:are|were|is|remain)\s+(?:(?:deck|self|company)[- ]reported\s+(?:and\s+)?)?'
    r'(?:unchecked|not\s+(?:been\s+)?checked)\b[^.;]*', re.I)


def _render_figure_checks(sentence, items):
    m = _BLANKET_STATUS.search(sentence)
    if not m:
        return sentence
    claims = [i for i in items if i.kind == 'claim']
    by_ref = {i.ref: i for i in items if i.kind == 'statement'}
    cited = [by_ref[r] for r in dict.fromkeys(_all_refs(sentence[:m.start()])) if r in by_ref]
    checked = {}
    for i in cited:
        for c in _checks_for(i, claims):
            checked.setdefault(c.ref, c)
    if not checked:
        return sentence
    unchecked = [i for i in cited if _figures(i.statement or '') and not _checks_for(i, claims)]
    out = [sentence[:m.start()].rstrip().rstrip(',;') + '.'] + _outcome_sentences(checked.values())
    if unchecked:
        out.append(_unchecked_sentence(unchecked))
    rest = sentence[m.end():].lstrip(' .;')
    return ' '.join(out + ([rest[:1].upper() + rest[1:]] if rest.strip() else []))


# "no external evidence was found for any of the financial or traction claims that were checked [C1, C4, C5, C6]"
# (fixture order 1d217604): the repair kept "traction" and dropped the customer-count check [C2], and the tally then
# said "four of the seven". A summary of checks that names a topic and cites none of that topic's checks gets them
# from the records: "traction" is the customer count. Nothing is taken away here: "any financial claim [C1, C2, ...]"
# is the validator's, which calls [C2] stray, and "financial" alone adds no customer check.
_SUMMARY_QUANTIFIER = re.compile(r'\b(?:any|all|every|each|none|no)\b', re.I)
# The topic names the claims ("financial or traction claims"), not something else ("the figures on which the entire
# traction narrative rests, all of which lack any external evidence [C4, C5, C6]", fixture order 997863e9).
_CLAIM_NOUN = r'(?:claims?|figures?|metrics?|numbers?)'


def _names_claims(word):
    return re.compile(rf'\b{word}(?:\s+(?:and|or)\s+[\w-]+)?\s+{_CLAIM_NOUN}\b|'
                      rf'\b[\w-]+\s+(?:and|or)\s+{word}\s+{_CLAIM_NOUN}\b', re.I)


_TOPIC_CHECKS = ((_names_claims('financials?'), ('revenue', 'funding_raised')),
                 (_names_claims('traction'), ('customers',)))


def _cite_named_checks(sentence, items):
    claims = [i for i in items if i.kind == 'claim']
    if not claims:
        return sentence
    by_ref = {c.ref: c for c in claims}
    out, start = [], 0
    for segment, refs, group in _segments(sentence):
        clause = re.split(r';\s+|\.\s+|\s+[—–]\s+|\(', segment)[-1]
        bare = _REF.sub('', clause)
        if not refs or not all(r in by_ref for r in refs) or not _SUMMARY_QUANTIFIER.search(bare) \
                or not _OUTCOME_WORDS.search(bare) or not re.search(r'\b(?:claims?|figures?|metrics?|numbers?)\b', bare, re.I):
            continue
        cited = {by_ref[r].category for r in refs}
        add = [c.ref for pattern, cats in _TOPIC_CHECKS if pattern.search(bare) and not cited & set(cats)
               for c in claims if c.category in cats and c.ref not in refs]
        if add:
            keep = set(refs) | set(add)
            out.append(sentence[start:group.start()] + f'[{", ".join(c.ref for c in claims if c.ref in keep)}]')
            start = group.end()
    return ''.join(out) + sentence[start:]


def state_unchecked_figures(text, items):
    if not isinstance(text, str) or not text.strip():
        return text
    claims = [i for i in items if i.kind == 'claim']
    if not claims:
        return text
    checked = set().union(*(_figures(c.statement or '') for c in claims))
    by_ref = {i.ref: i for i in items if i.kind == 'statement'}
    said = [s for s in re.split(r'(?<=[.!?])\s+', text) if re.search(r'\bnot\s+(?:been\s+)?checked\b|\bno\s+check\b|'
                                                                   r'\bunchecked\b', s, re.I)]
    # "they would allow an independent check of the stated ARR, revenue, and gross margin figures [C4, C6, S12]"
    # (fixture order 3648aabe): the ARR and revenue checks ran. A check cited where no sentence gives its outcome gets
    # the recorded one; the recommendation itself stays.
    told = [s for s in re.split(r'(?<=[.!?])\s+', text) if _OUTCOME_TOLD.search(s)]
    claim_by_ref = {c.ref: c for c in claims}
    pending = [claim_by_ref[r] for r in dict.fromkeys(_all_refs(text)) if r in claim_by_ref
               and not any(re.search(rf'\b{r}\b', s) for s in told)]
    unchecked = []
    for ref in _all_refs(text):
        item = by_ref.get(ref)
        if item is None or item in unchecked or any(f'{ref}]' in s or f'{ref},' in s for s in said):
            continue
        figures = _figures(item.statement or '')
        # The raise is a figure no check covers: "Raising $4.0 million seed round on a SAFE" (fixture order 3648aabe).
        if (figures or _RAISE_STATEMENT.match(item.statement or '')) and not figures & checked:
            unchecked.append(item)
    if not unchecked and not pending:
        return text
    return ' '.join([text.rstrip()] + _outcome_sentences(pending) + ([_unchecked_sentence(unchecked)] if unchecked else []))


_OUTCOME_TOLD = re.compile(r'\bno\s+(?:external|independent|public)\s+evidence\b|\bcorroborat\w*|\bconflict\w*|'
                           r'\bcontradict\w*|\bcould\s+not\s+be\s+reached\b|\bno\s+conclusion\b|\binconclusive\b|'
                           r'\bchecked\s+against\s+public\s+sources\b', re.I)


def add_competitor_gap(text, items):
    """The market analysis says the deck names no competitor when it states a market and no record names one
    (Harborline, Pallet, Fernway)."""
    if not isinstance(text, str) or not text.strip() or re.search(r'\bcompetitors?\b', text, re.I):
        return text
    statements = [i for i in items if i.kind == 'statement']
    # Only where the deck states its market: the gap belongs beside what it says about it.
    if not any((i.category or '') == 'Market' for i in statements):
        return text
    if any(_NAMES_COMPETITOR.search(i.statement or '') or (i.category or '').lower().startswith('compet')
           for i in statements):
        return text
    ref = next((i for i in statements if _COMPETITION.search(i.statement or '')), None)
    sentence = (f'The deck refers to \u201c{ref.statement.strip().rstrip(".")}\u201d [{ref.ref}] but names no competitor.'
                if ref else 'The deck does not name any competitors.')
    return text.rstrip() + ' ' + sentence


# Characterisations no item makes: "connects to two widely used practice-management systems [S23]"
# where slide 3 says only "Connects to Dentrix and Eaglesoft" (QA order 182b9ed7).
_CHARACTERISATION = re.compile(
    r'\b(?:widely[- ](?:used|adopted|deployed)|industry[- ]standard|market[- ]leading|best[- ]in[- ]class|'
    r'well[- ]known|most\s+popular|popular|dominant|leading(?!\s+(?:to|up)\b))\s+(?=[a-z])', re.I)
# A total no item states: "the $750,000 total raised to date [S7]" where slide 10 states one
# $750,000 pre-seed round (QA order 90e85449).
_MONEY = r'[$€£]\d[\d,.]*(?:\s*(?:million|billion|thousand|[kmb]\b))?'
_CUMULATIVE = re.compile(
    rf'(?P<fig>{_MONEY})\s+(?:in\s+)?(?:total|cumulative)\s+(?:funding\s+)?(?:raised|funding)'
    rf'(?:\s+(?:to\s+date|so\s+far))?|(?P<fig2>{_MONEY})\s+raised\s+(?:to\s+date|so\s+far|in\s+total)\b', re.I)
_STATES_TOTAL = re.compile(r'\b(?:total|to\s+date|cumulative(?:ly)?|in\s+aggregate|so\s+far|overall)\b', re.I)
_ROUND = re.compile(r'\b(pre-seed|seed|series\s+[a-z]\b|angel|bridge|friends\s+(?:&|and)\s+family)', re.I)


# Growth read off two bases: "ARR of $840,000 as of September 30, 2026 alongside 2025 full-year revenue
# of $310,000 [S2, S3], showing a deck-reported increase in annual revenue" (QA order 039c76e1).
_RUN_RATE = re.compile(r'\b(?:ARR|MRR)\b|(?:annual|monthly)\s+recurring\s+revenue', re.I)
_GROWTH = r'(?:increase[sd]?|growth|grew|grow(?:s|ing)?|rise|rose|rising|higher|up\s+from|expan\w+)'
_GROWTH_PHRASE = re.compile(r',?\s*(?:showing|indicating|suggesting|reflecting|demonstrating|implying|'
                            r'which\s+(?:shows|indicates|suggests|reflects|implies|demonstrates))\s+'
                            # A contrasting clause after the reading is its own statement and stays (fixture order
                            # 22f96ee4: "..., showing year-on-year growth ..., though neither figure was confirmed").
                            rf'[^.;]*?\b{_GROWTH}\b(?:(?!,\s*(?:but|though|although|while|whereas|yet)\b)[^.;])*', re.I)
# "which the company presents as evidence of expansion within existing accounts [S16]" where slide 4
# states only "Net revenue retention: 118% (trailing 12 months)" (QA order 039c76e1).
_ATTRIBUTION = re.compile(r',?\s*which\s+(?:the\s+(?:company|deck)|it|they)\s+(?:presents?|describes?|cites?|frames?|positions?|'
                          r'characteri[sz]es?|offers?|uses?)\s+as\s+(?P<what>[^.;]*)', re.I)
_ATTRIBUTION_FILLER = {'evidence', 'existing', 'within', 'company', 'support', 'proof', 'indication', 'beyond'}


# An interpretation attributed to the company that its record does not state: "a 118% net revenue retention rate over
# the trailing 12 months [S16], which the company states indicates expansion within existing customers" where slide 4
# states only "Net revenue retention: 118% (trailing 12 months)" (fixture order 2e86bcad). The figure stays; the
# reading goes unless the cited record states it, and for a retention figure the memo says what is not stated.
_SAYS = r'(?:states?|says?|claims?|notes?|reports?|believes?|asserts?|argues?|contends?|maintains?)'
_READS = (r'(?:indicates?|shows?|suggests?|reflects?|demonstrates?|means?|signals?|points?\s+to|confirms?|proves?|'
          r'evidences?|is\s+(?:evidence|proof|a\s+sign)\s+of|stems?\s+from|is\s+driven\s+by|was\s+driven\s+by)')
_ATTRIBUTED_READING = re.compile(
    rf'(?P<open>,?\s*(?:which|this|that)\s+(?:(?:the\s+)?(?:company|deck|founders?|management|team)|it|they)\s+{_SAYS}\s+'
    rf'(?:(?:that\s+)?(?:it|this|the\s+(?:figure|metric|rate))\s+)?'
    rf'|(?P<open2>,?\s*(?:and\s+|;\s*)?(?:the\s+)?(?:company|deck|founders?|management)\s+{_SAYS}\s+(?:that\s+)?'
    rf'(?:this|it|the\s+(?:figure|metric|rate))\s+))'
    rf'(?P<verb>{_READS})\s+(?P<what>(?:(?!,\s*(?:though|but|although|while|whereas|yet)\b)[^.;])*)', re.I)
_READING_FILLER = {'within', 'existing', 'their', 'there', 'these', 'those', 'which', 'company', 'customers',
                   'customer', 'figure', 'growth', 'strong', 'healthy', 'significant', 'continued'}
_RETENTION = re.compile(r'\bretention\b|\bNRR\b|\bNDR\b|\bchurn\b', re.I)
UNSTATED_DRIVER = 'the deck does not state what drove it'
# The gap and the question for a retention or churn figure (fixture order 1d217604): "The deck does not explain what
# drove retention." and "What drove the reported 118% NRR [S16]?"
_RATE_ABBREVIATION = {'net revenue retention': 'NRR', 'net dollar retention': 'NDR', 'gross revenue retention': 'GRR',
                      'gross dollar retention': 'GDR'}
_DRIVER_GAP = re.compile(r'The\s+deck\s+does\s+not\s+explain\s+what\s+drove\s+(?:retention|churn)\.', re.I)


def _rate_word(item):
    return 'churn' if re.search(r'\bchurn\b', item.statement or '', re.I) else 'retention'


def driver_gap(item):
    return f'The deck does not explain what drove {_rate_word(item)}.'


def _reported_rate(item):
    """"118% NRR" from "Net revenue retention: 118% (trailing 12 months)"."""
    statement = item.statement or ''
    figure = re.search(r'\d[\d.,]*\s*%', statement)
    label = re.match(r'\s*([^:]{2,60}):', statement)
    name = (label.group(1).strip() if label else _rate_word(item)).lower()
    name = _RATE_ABBREVIATION.get(name, name)
    monthly = ' monthly' if re.search(r'\bper\s+month\b|\bmonthly\b', statement, re.I) else ''
    # The record's window goes with the rate; the trailing-window guard adds it otherwise, and a second pass differs.
    window = re.search(r'\btrailing\s+\d+\s+months\b', statement, re.I)
    window = f' over the {window.group(0).lower()}' if window else ''
    return f'{figure.group(0).replace(" ", "")}{monthly} {name}{window}' if figure else name


def _with_driver_gap(sentence, item):
    gap = driver_gap(item)
    if gap in sentence:
        return sentence
    body = re.sub(r'\s+([,.;])', r'\1', sentence).rstrip().rstrip(',;')
    return f'{body}{"" if body.endswith((".", "!", "?")) else "."} {gap}'


def _reading_words(text):
    return {w.lower()[:5] for w in re.findall(r'[A-Za-z]{5,}', text or '')} - {w[:5] for w in _READING_FILLER}


def _drop_unstated_interpretation(sentence, items):
    """A reading the company is said to give, kept only where the cited record states it."""
    by_ref = {i.ref: i for i in items}
    rate = None
    for m in reversed(list(_ATTRIBUTED_READING.finditer(sentence))):
        clause_refs = _cited_refs(m.group(0))
        cited = [by_ref[r] for r in (clause_refs or _cited_refs(sentence[:m.start()])[-3:]) if r in by_ref]
        if not cited:
            cited = [by_ref[r] for r in _cited_refs(sentence) if r in by_ref]
        said = ' '.join(i.statement or '' for i in cited)
        wanted = _reading_words(_REF.sub('', m.group('what')))
        if not cited or (wanted and wanted <= _reading_words(said)):
            continue
        keep = (' [' + ', '.join(clause_refs) + ']') if clause_refs else ''
        rate = next((i for i in cited if _RETENTION.search(i.statement or '')), rate)
        sentence = sentence[:m.start()] + keep + sentence[m.end():]
    if rate is not None:
        sentence = _with_driver_gap(sentence, rate)
    return re.sub(r'\s+([,.;])', r'\1', sentence) if sentence else sentence


# "The company states net revenue retention of 118% over the trailing 12 months [S16], which would imply existing
# customers are expanding their site counts or contract values, though the mechanism is not described in the deck", and
# "... 23 warehouse sites [S6], meaning an average of roughly 2.1 sites per customer, though the statements extracted
# from the deck do not describe how customers expand to additional sites or what drives that expansion" (fixture order
# 33c39b90): slide 4 gives a retention rate and two totals, not that customers add sites or contract value. A reading or
# contrast clause that assumes such a mechanism goes, with what follows it; the figure stays, and for a retention
# figure the memo says the deck does not state what drove it. A record that states the mechanism keeps the clause.
_MECHANISM = re.compile(r'\bexpan\w+|\bupsell\w*|\bland[- ]and[- ]expand\b|'
                        r'\badd(?:s|ed|ing)?\s+(?:(?:additional|more|new|further)\s+)?'
                        r'(?:sites?|locations?|seats?|users?|licen[cs]es?|facilities|warehouses?)\b|'
                        r'\b(?:site|seat|location|user)\s+additions?\b|\bcontract[- ]values?\b|'
                        r'\badditional\s+(?:sites?|locations?|seats?|users?|facilities|warehouses?)\b', re.I)
_READING_OPENS = re.compile(r'(?:which|that|this|meaning|implying|suggesting|indicating|reflecting|signalling|signaling|'
                            r'pointing|though|although|but|while|whereas|yet)\b', re.I)
_CONTRAST_OPENS = re.compile(r'(?:though|although|but|while|whereas|yet)\b', re.I)
# A gap clause keeps a mechanism it only lists as absent ("but no expansion revenue, upsell, or net revenue retention
# figures are disclosed"; "though no explicit land-and-expand motion is described": Harborline and Pallet stored memos)
# and loses one it takes as happening ("how customers expand to additional sites", "what drives that expansion").
_PRESUPPOSED_MECHANISM = re.compile(
    r'\bhow\s+(?:[\w-]+\s+){0,3}?(?:expan\w+|add(?:s|ed|ing)?|grow\w*|upsell\w*)\b|'
    r'\b(?:driv\w+|drove|behind|source|cause|mechanism|pace)\s+(?:(?:of|for|behind)\s+)?(?:that|this|the|such|their)\s+'
    r'(?:[\w-]+\s+)?(?:expansion|growth|upsell\w*)\b|\b(?:that|this|such)\s+expansion\b|'
    # "do not describe the mechanism driving expansion within existing accounts" (fixture order 1d217604)
    r'\b(?:driv\w+|drove|behind|explain\w*|caus\w+|fuel\w*)\s+(?:[\w-]+\s+)?(?:expansion|upsell\w*)\b', re.I)
# "... [S16] — what is driving expansion within existing accounts, and has any customer churned ...?" (fixture order
# 1d217604): the question takes the expansion as given. It asks what drove the reported rate instead.
_ASKED_MECHANISM = re.compile(
    r'\b(?:what|which\s+factors?)\s+(?:(?:is|are|was|were|has\s+been|have\s+been)\s+)?(?:driving|drove|drives|drive|'
    r'behind|causing|caused|explains?|explaining)\s+(?:[\w-]+\s+){0,2}?(?:expansion|upsell\w*|site\s+additions?)\b'
    r'[^,?;—–]*|\bhow\s+(?:are|do|did|have)\s+(?:existing\s+)?(?:customers|accounts|clients)\s+(?:been\s+)?'
    r'(?:expand\w*|add\w*\s+(?:sites?|locations?|seats?))[^,?;—–]*', re.I)
_GAP_NEGATION = re.compile(r"\b(?:not|no|neither|nor|without|never)\b|n't\b", re.I)


def _ask_without_mechanism(sentence, items):
    by_ref = {i.ref: i for i in items}
    rate = next((by_ref[r] for r in _all_refs(sentence) if r in by_ref and _RETENTION.search(by_ref[r].statement or '')),
                None)
    m = _ASKED_MECHANISM.search(sentence)
    if not m or rate is None:
        return sentence
    ask = f'what drove the reported {_reported_rate(rate)}'
    if m.group(0)[:1].isupper():
        ask = ask[:1].upper() + ask[1:]
    return sentence[:m.start()] + ask + sentence[m.end():]


def _drop_unstated_mechanism(sentence, items):
    if not _MECHANISM.search(sentence) or re.match(r'\s*(?:[-•*]\s+)?Missing\s*:', sentence):
        return sentence
    if any(i.kind == 'statement' and _RECORD_STATES_EXPANSION.search(i.statement or '') for i in items):
        return sentence
    if _asks(sentence):
        return _ask_without_mechanism(sentence, items)
    pieces = re.split(r'(,\s+|;\s+|\s+[—–]\s+)', sentence)
    for k in range(2, len(pieces), 2):
        clause = pieces[k]
        if not _MECHANISM.search(clause) or _cited_refs(''.join(pieces[k:])):
            continue
        # The clause opening the reading: the nearest opener at or before it ("but no expansion revenue, upsell, or
        # net revenue retention figures are disclosed" is one gap clause split by its list commas).
        start = next((j for j in range(k, 1, -2) if _READING_OPENS.match(pieces[j])), None)
        if start is None or _cited_refs(''.join(pieces[start:k])):
            continue
        run = ''.join(pieces[start:k + 1])
        if _CONTRAST_OPENS.match(pieces[start]) and _GAP_NEGATION.search(run) and not _PRESUPPOSED_MECHANISM.search(run):
            continue
        # A bare opener left before it goes too ("[S16], which, but the driver of that expansion ..."); a clause with
        # its own content stays ("meaning an average of roughly 2.1 sites per customer").
        while start >= 4 and re.fullmatch(r'\s*(?:which|that|though|although|but|while|whereas|yet)\s*', pieces[start - 2],
                                          re.I):
            start -= 2
        head = ''.join(pieces[:start - 1]).rstrip()
        by_ref = {i.ref: i for i in items}
        rate = next((by_ref[r] for r in _cited_refs(head) if r in by_ref and _RETENTION.search(by_ref[r].statement or '')),
                    None)
        end = re.search(r'[.!?]\s*$', sentence)
        head += end.group(0).strip() if end else ''
        return _with_driver_gap(head, rate) if rate is not None else head
    return sentence


def ask_unstated_drivers(questions, sections, items):
    """Where the memo says the deck does not state what drove a retention figure, management is asked, without a
    premise about what did (fixture order 2e86bcad)."""
    if not isinstance(questions, str):
        return questions
    by_ref = {i.ref: i for i in items}
    asked = []
    for key, text in sections.items():
        if key == 'questions_for_management' or not isinstance(text, str):
            continue
        for line in text.split('\n'):
            previous = ''
            for s in re.split(r'(?<=[.!?])\s+', line):
                if UNSTATED_DRIVER in s or _DRIVER_GAP.search(s):
                    refs = _all_refs(s.split(UNSTATED_DRIVER)[0]) if UNSTATED_DRIVER in s else _all_refs(previous)
                    for ref in refs:
                        if ref in by_ref and _RETENTION.search(by_ref[ref].statement or '') and ref not in asked:
                            asked.append(ref)
                previous = s
    out = questions.rstrip()
    for ref in asked:
        if any(f'[{ref}' in line or f' {ref}]' in line or f' {ref},' in line
               for line in out.split('\n') if re.search(r'\b(?:drove|drives?|driv(?:en|ers?)|account(?:s|ed)?\s+for)\b', line, re.I)):
            continue
        out += f'\n- What drove the reported {_reported_rate(by_ref[ref])} [{ref}]?'
    return out


# -- a figure's record drives its label, scope, arithmetic and check outcome (fixture order 997863e9) -----------------

# "Revenue (annual): The company states ARR of $840,000 as of September 30, 2026 [S2]": an ARR is a run rate at a
# date, not revenue for a year (slide 4).
_LINE_LABEL = re.compile(r'^(?P<lead>\s*(?:[-•*]\s+|\d+[.)]\s+)?)(?P<label>[A-Za-z][^:\[\]\n]{1,40}?):(?=\s)')
_ANNUAL_REVENUE = re.compile(rf'\b(?:annual(?:i[sz]ed)?|yearly)\s+revenue\s+(?:of\s+)?(?=(?P<fig>{_MONEY}))', re.I)


def _run_rate_kind(statement):
    return 'MRR' if re.search(r'\bMRR\b|monthly\s+recurring', statement or '', re.I) else \
        'ARR' if re.search(r'\bARR\b|annual\s+recurring', statement or '', re.I) else None


def _label_run_rate(line, items):
    by_ref = {i.ref: i for i in items if i.kind == 'statement'}
    m = _LINE_LABEL.match(line)
    if m and re.search(r'\brevenue\b', m.group('label'), re.I) and not _RUN_RATE.search(m.group('label')):
        money = [by_ref[r] for r in _all_refs(line) if r in by_ref and re.search(r'[$€£]\d', by_ref[r].statement or '')]
        kinds = {_run_rate_kind(i.statement) for i in money}
        if money and len(kinds) == 1 and None not in kinds:
            line = m.group('lead') + kinds.pop() + ':' + line[m.end():]

    def inline(a):
        tokens = _figure_tokens(a.group('fig'))
        owner = _figure_owner(tokens[0], items, set(_all_refs(line))) if tokens else None
        kind = _run_rate_kind(owner[0].statement) if owner else None
        return f'{kind} of ' if kind else a.group(0)
    return _ANNUAL_REVENUE.sub(inline, line)


# "the addressable market is $4.1 billion [S1]" where slide 5 reads "U.S. warehouse management software market: $4.1
# billion" and gives the serviceable market separately: the scope is the record's own.
_MARKET_SCOPE = re.compile(r'\b(?:(?P<det>the|an?|its)\s+)?(?:total\s+)?(?:serviceable\s+)?(?:addressable|obtainable)\s+'
                           r'market(?:\s+(?:size|opportunity))?(?:\s*\((?:TAM|SAM|SOM)\))?|'
                           r'\b(?:(?P<det2>the|an?|its)\s+)?(?:TAM|SAM|SOM)\b', re.I)


def _scope_market(text, items):
    markets = [i for i in items if i.kind == 'statement' and (i.category or '') == 'Market']
    if not markets:
        return text

    def fix(m):
        if re.search(r'addressable|obtainable|serviceable|\bTAM\b|\bSAM\b|\bSOM\b', m.group(0), re.I) is None:
            return m.group(0)
        near = text[m.end():m.end() + 90]
        fig = re.search(_MONEY, near) or re.search(_MONEY + r'(?=[^.]{0,30}$)', text[max(0, m.start() - 90):m.start()])
        if not fig:
            return m.group(0)
        tokens = _figure_tokens(fig.group(0))
        owner = next((i for i in markets if tokens and tokens[0] in _figure_tokens(i.statement or '')), None)
        term = re.search(r'addressable|obtainable|serviceable|\bTAM\b|\bSAM\b|\bSOM\b', m.group(0), re.I).group(0)
        if owner is None or re.search(rf'\b{re.escape(term)}\b', owner.statement or '', re.I):
            return m.group(0)
        # Only a record that names its market: an unlabelled "$3.2 billion" says nothing about scope (records extracted
        # before fixture order 997863e9).
        label = re.match(r'\s*([^:$€£]{3,80}?)\s*:', owner.statement or '')
        if not label or not re.search(r'\bmarket\b', label.group(1), re.I):
            return m.group(0)
        det = (m.group('det') or m.group('det2') or '').lower()
        det = 'its ' if det == 'its' else 'the ' if det else ''
        out = f'{det}{label.group(1).strip()}'
        return out[:1].upper() + out[1:] if m.group(0)[:1].isupper() else out
    return _MARKET_SCOPE.sub(fix, text)


# "The stated ARR of $840,000 ... [S2] and the stated annual subscription of $6,000 per site [S10] imply a site count
# consistent with the 23 sites stated [S6]": $840,000 at $6,000 a site is 140 sites (slides 4 and 6). A consistency
# claim across an amount, a per-unit price and a unit count is computed from the records; one that does not hold is
# replaced by the three figures as stated, and management is asked how they relate.
_PER_UNIT = re.compile(r'\bper\s+(?:[\w-]+\s+){0,2}?(?P<unit>site|seat|user|location|licen[cs]e|store|practice|unit|account|'
                       r'facility|clinic|school|student)s?\b', re.I)
# Agreement asserted, not a figure computed: "212 dental practices would imply approximately $63,388 MRR" is arithmetic
# the reconciliation question already uses (Harborline, stored memo of fixture 20261215T132319).
_CONSISTENT = re.compile(r'\b(?:consistent|in\s+line|align(?:s|ed)?|match(?:es|ed)?|correspond(?:s|ing)?|'
                         r'reconciles?\s+(?:with|to))\b', re.I)
_INCONSISTENT = re.compile(r'\binconsistent\b|\bnot\s+(?:consistent|in\s+line|aligned|match\w*|reconcile\w*)\b|'
                           r'\b(?:does|do|did)\s+not\s+(?:match|align|reconcile|correspond|add\s+up)\b|\bexceeds?\b|'
                           r'\bmismatch\w*|\bgap\s+between\b|\bdiffer\w*', re.I)
UNRELATED_FIGURES = 'how these figures relate is not stated in the deck'


def _money_value(text):
    m = re.search(r'[$€£](\d[\d,]*(?:\.\d+)?)\s*(million|billion|thousand|[kmb])?\b', text or '', re.I)
    if not m:
        return None
    scale = {'million': 1e6, 'm': 1e6, 'billion': 1e9, 'b': 1e9, 'thousand': 1e3, 'k': 1e3}.get((m.group(2) or '').lower(), 1)
    return float(m.group(1).replace(',', '')) * scale


def _unit_economics(cited):
    """(amount record, price record, count record, holds) for three cited records, or None."""
    price = next((i for i in cited if _PER_UNIT.search(i.statement or '') and _money_value(i.statement)), None)
    if price is None:
        return None
    unit = _PER_UNIT.search(price.statement).group('unit').lower()
    amount = next((i for i in cited if i is not price and _run_rate_kind(i.statement) and _money_value(i.statement)), None)
    count = None
    for i in cited:
        n = re.search(rf'(\d[\d,]*)\s+(?:[\w-]+\s+){{0,2}}?{unit}s?\b', i.statement or '', re.I)
        if i not in (price, amount) and n and not re.search(r'[$€£]\d', i.statement or ''):
            count = (i, int(n.group(1).replace(',', '')))
            break
    if amount is None or count is None:
        return None
    annual = _money_value(amount.statement) * (12 if _run_rate_kind(amount.statement) == 'MRR' else 1)
    per = _money_value(price.statement) * (12 if re.search(r'\bper\s+month\b|\bmonthly\b|/\s*mo', price.statement, re.I) else 1)
    expected = count[1] * per
    return amount, price, count[0], abs(annual - expected) <= 0.1 * max(annual, expected)


def _check_unit_economics(sentence, items):
    if not _CONSISTENT.search(sentence) and not _INCONSISTENT.search(sentence):
        return sentence
    by_ref = {i.ref: i for i in items if i.kind == 'statement'}
    cited = [by_ref[r] for r in _all_refs(sentence) if r in by_ref]
    found = _unit_economics(cited)
    if found is None:
        return sentence
    amount, price, count, holds = found
    claims_mismatch = bool(_INCONSISTENT.search(sentence))
    if holds != claims_mismatch:
        return sentence
    lead = _LEAD_LABEL.match(sentence).group(0)
    lead = lead if re.match(r'\s*(?:\d+[.)]|[-•*·–])', lead) else re.match(r'\s*(?:\d+[.)]\s+|[-•*·–]\s+)?', sentence).group(0)
    end = '?' if sentence.rstrip().endswith('?') else '.'
    return (f'{lead}The company states {_quote(amount)}, {_quote(price)} and {_quote(count)}; {UNRELATED_FIGURES}'
            f'{end}')


def ask_figure_relation(questions, sections, items):
    """Management is asked how figures relate where the memo says the deck does not state it."""
    if not isinstance(questions, str):
        return questions
    by_ref = {i.ref: i for i in items if i.kind == 'statement'}
    out = questions.rstrip()
    for key, text in sections.items():
        if key == 'questions_for_management' or not isinstance(text, str):
            continue
        for sentence in re.split(r'(?<=[.!?])\s+', text):
            if UNRELATED_FIGURES not in sentence:
                continue
            found = _unit_economics([by_ref[r] for r in _all_refs(sentence) if r in by_ref])
            if not found:
                continue
            amount, price, count, _ = found
            refs = [amount.ref, price.ref, count.ref]
            if any(all(f'{r}]' in line or f'{r},' in line for r in refs) for line in out.split('\n')):
                continue
            unit = _PER_UNIT.search(price.statement).group('unit').lower()
            out += (f'\n- How do {_quote(amount)}, {_quote(price)} and {_quote(count)} relate, and does every {unit} pay '
                    f'the same subscription?')
    return out


# "... and what is the basis for the ARR figure given that 23 sites at $6,000 per year implies a materially lower
# run-rate [S13, S2, S6, S10]?" (fixture order 33c39b90): a count at a list price is a total only if every unit pays that
# price, which slide 6 does not say. The part of a question that multiplies them asks instead how the three figures
# relate, each quoted with its own reference; the question's other parts keep the references left over.
_SUBQUESTION = re.compile(r',?\s+and\s+(?=(?:what|how|why|when|where|which|who|can|could|does|do|did|is|are|was|were|'
                          r'will|would|has|have)\b)', re.I)
_ASK_LEAD = re.compile(r'^\s*(?:[-•*]\s+|\d+[.)]\s+)?(?:A\s+reviewer\s+(?:could|might|would|may)\s+ask:\s*)?', re.I)


def relation_question(amount, price, count):
    unit = _PER_UNIT.search(price.statement).group('unit').lower()
    return (f'how do {_quote(amount)}, {_quote(count)} and {_quote(price)} relate, including whether every {unit} is '
            f'billed at that price')


def _ask_relation_neutrally(sentence, items):
    if not _asks(sentence) or not sentence.rstrip().endswith('?'):
        return sentence
    statements = [i for i in items if i.kind == 'statement']
    by_ref = {i.ref: i for i in statements}
    said = _figures(_REF.sub('', sentence))
    cited = [by_ref[r] for r in _all_refs(sentence) if r in by_ref]
    found = _unit_economics(cited + [i for i in statements if i not in cited and _figures(i.statement or '') & said])
    if not found:
        return sentence
    amount, price, count, _ = found
    unit = _PER_UNIT.search(price.statement).group('unit').lower()
    premise = re.compile(rf'\b\d[\d,]*\s+(?:[\w-]+\s+){{0,2}}?{unit}s?\s+(?:at|times|×|x)\s+[$€£]\d', re.I)
    lead = _ASK_LEAD.match(sentence).group(0)
    body = sentence[len(lead):].rstrip()[:-1]
    trailing = re.search(r'\s*((?:\[[^\]]+\]\s*)+)$', body)
    refs = _all_refs(trailing.group(1)) if trailing else []
    body = body[:trailing.start()] if trailing else body
    parts = _SUBQUESTION.split(body)
    hit = [n for n, part in enumerate(parts) if premise.search(_REF.sub('', part))]
    if not hit:
        return sentence
    for n in hit:
        refs += [r for r in _all_refs(parts[n]) if r not in refs]
    triple = {amount.ref, price.ref, count.ref}
    left = [r for r in refs if r not in triple]
    kept = [n for n in range(len(parts)) if n not in hit]
    out = []
    for n, part in enumerate(parts):
        if n in hit:
            if n == hit[0]:
                out.append(relation_question(amount, price, count))
            continue
        part = part.strip()
        if n == kept[-1] and left:
            part += f' [{", ".join(left)}]'
        out.append(part)
    text = ', and '.join(out)
    return f'{lead}{text[:1].upper()}{text[1:]}?'


# "... confirm or challenge the ARR, gross margin, and net loss figures ..., all of which lack any external evidence
# [C4, C5, C6]": gross margin and net loss were never checked, and [C4]/[C5] are the revenue checks. A check group
# closing a clause that names unchecked metrics is rendered from the records: each check with its recorded outcome,
# and the unchecked metrics stated as unchecked.
_OUTCOME_WORDS = re.compile(r'\b(?:external|independent(?:ly)?|public)\s+(?:evidence|sources?|corroboration|confirmation|'
                            r'verification|checks?)\b|\bcorroborat\w*|\bverif\w*|\bchecked\b|\bunconfirmed\b', re.I)


def _scope_check_outcomes(sentence, items):
    claims = {i.ref: i for i in items if i.kind == 'claim'}
    statements = [i for i in items if i.kind == 'statement']
    if not claims:
        return sentence
    for segment, refs, group in reversed(list(_segments(sentence))):
        cited = [claims[r] for r in refs if r in claims]
        if not cited or len(cited) != len(refs):
            continue
        commas = list(re.finditer(r',\s+', segment))
        if not commas:
            continue
        tail = segment[commas[-1].end():]
        # Only a clause that refers back to the metrics listed before it ("..., all of which lack any external
        # evidence"); a "Missing:" list naming corroboration as one missing item is not a check outcome.
        if not re.match(r'(?:(?:all|each|both|none|any|most|several)\s+of\s+(?:which|them|these|those)|which)\b', tail, re.I):
            continue
        if not _OUTCOME_WORDS.search(tail) or re.search(r'\bnot\s+(?:been\s+)?checked\b|\bunchecked\b', tail, re.I):
            continue
        topics = [t for t in _unchecked_topics(_REF.sub('', segment), items)
                  if any(UNCHECKED_TOPICS[t].search(i.statement or '') for i in statements)]
        if not topics:
            continue
        rendered = []
        for outcome in ('inconclusive', 'source_unavailable', 'conflicting', 'corroborated'):
            group_ = [c for c in cited if check_outcome(c) == outcome]
            if group_:
                labels = _join_words([_check_label(c) for c in group_], 'and')
                rendered.append(f'{labels[:1].upper()}{labels[1:]} {"was" if len(group_) == 1 else "were"} checked against '
                                f'public sources: {_OUTCOME_PHRASE[outcome]}.')
        # In the evidence picture's own form, which render_evidence_picture keeps as rendered.
        unchecked = [i for t in topics for i in statements if UNCHECKED_TOPICS[t].search(i.statement or '')]
        unchecked = list(dict.fromkeys(unchecked))
        rendered.append(f'The deck also states {_join_words([_quote(i) for i in unchecked], "and")}; '
                        f'{"this was" if len(unchecked) == 1 else "these were"} not checked.')
        start = group.start() - len(segment)
        head = sentence[:start + commas[-1].start()].rstrip()
        after = sentence[group.end():]
        if after.strip() in ('', '.'):
            sentence = f'{head}. {" ".join(rendered)}'
        else:
            sentence = f'{head}{after} {" ".join(rendered)}'
    return sentence


# Expansion read off a snapshot: "the stated average of 23 sites across 11 customers [S6] is consistent
# with expansion beyond initial deployments" where slide 4 gives one count and no earlier one (QA order 039c76e1).
_EXPANSION_INFERENCE = re.compile(
    r'\s*\b(?:(?:is|are|was|were|appears?|seems?)\s+)?(?:consistent\s+with|indicative\s+of|suggest(?:s|ing)?|indicat(?:es|ing)|'
    r'point(?:s|ing)?\s+to|evidence\s+of|reflect(?:s|ing)?|show(?:s|ing)?|demonstrat(?:es|ing))\s+'
    r'(?:[\w-]+\s+){0,3}?expan\w+\b[^,;.]*', re.I)
# What makes expansion stated: the word itself, or an earlier count to compare with.
_STATES_EXPANSION = re.compile(r'\bexpan\w+|\badded\b|\bup\s+from\b|\bfrom\s+\d[\d,]*\s+to\s+\d|'
                               r'\binitial(?:ly)?\s+deploy|net\s+(?:revenue|dollar)\s+retention|\bNRR\b|\bNDR\b', re.I)


def _strip_expansion_inference(sentence, items):
    """The sentence without expansion read off figures that do not state it; the cited figure stays, in the
    deck's own words."""
    if not _EXPANSION_INFERENCE.search(sentence):
        return sentence
    by_ref = {i.ref: i for i in items}
    pieces = re.split(r'(,\s+|;\s+)', sentence)
    for k in range(0, len(pieces), 2):
        clause = pieces[k]
        m = _EXPANSION_INFERENCE.search(clause)
        if not m:
            continue
        cited = [by_ref[r] for r in _cited_refs(clause) if r in by_ref]
        backing = cited or [by_ref[r] for r in _cited_refs(sentence) if r in by_ref]
        # A retention rate states revenue from existing customers, not added sites: "indicating multi-site expansion"
        # needs a record that names the unit (fixture order 2e86bcad).
        unit = next((u for u in _UNIT_WORDS if re.search(rf'\b{u}s?\b|\b(?:multi|single)-{u}', m.group(0), re.I)), None)
        if any(_STATES_EXPANSION.search(i.statement or '') and (not unit or re.search(rf'\b{unit}s?\b', i.statement or '', re.I))
               for i in backing):
            continue
        if cited:
            lead = re.match(r'\s*(?:and|but|while|with)\s+', clause, re.I)
            stated = '; '.join(f'{i.statement} [{i.ref}]' for i in cited)
            end = re.search(r'[.!?]\s*$', clause)
            pieces[k] = (lead.group(0) if lead else '') + 'the company states ' + stated + (end.group(0) if end else '')
            if k == 0:
                pieces[k] = pieces[k][:1].upper() + pieces[k][1:]
        else:
            pieces[k] = clause[:m.start()] + clause[m.end():]
    return re.sub(r'[,;]\s*(?=[.!?]|$)', '', ''.join(pieces))


# "a 71% gross margin for the same period [S12]" after a trailing-12-month figure, where slide 6 states
# "Gross margin: 71% for January–September 2026" (fixture order 087c4257).
_MONTH = (r'(?:January|February|March|April|May|June|July|August|September|October|November|December|'
          r'Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)')
_ITEM_PERIOD = re.compile(rf'{_MONTH}\s*[–—-]\s*{_MONTH}\s+\d{{4}}|(?:fiscal|FY)\s*\d{{4}}|[HQ][1-4]\s+\d{{4}}|'
                          rf'trailing\s+\d+\s+months|{_MONTH}\s+\d{{1,2}},\s+\d{{4}}|{_MONTH}\s+\d{{4}}|\b(?:19|20)\d\d\b', re.I)
_SAME_PERIOD = re.compile(r'\b(for|over|in|during)\s+the\s+same\s+(?:period|timeframe|time\s+frame)\s*(?=\[([^\]]+)\])', re.I)
# "connects to Dentrix and Eaglesoft [S23], which defines the addressable practice base in terms of
# practice-management system compatibility" (fixture order 27d3c1bc): slide 3 says only what it connects to.
_ADDRESSABLE = re.compile(r',?\s*which\s+(?:defines|determines|sets|limits|establishes|represents|constitutes|'
                          r'shapes|bounds)\s+(?:the\s+|its\s+)?(?:total\s+|serviceable\s+)?addressable\b[^.;]*', re.I)


def _name_the_period(text, items):
    by_ref = {i.ref: i for i in items}

    def period(m):
        cited = [by_ref[r.strip()] for r in m.group(2).split(',') if r.strip() in by_ref]
        stated = next((p.group(0) for i in cited for p in [_ITEM_PERIOD.search(i.statement or '')] if p), None)
        return f'{m.group(1)} {stated} ' if stated else m.group(0)
    return _SAME_PERIOD.sub(period, text)


def _mixed_bases(sentence, items):
    """A run-rate item and a period-revenue item cited in one sentence."""
    cited = [i for i in items if i.ref in set(_cited_refs(sentence))]
    run_rate = [i for i in cited if _RUN_RATE.search(i.statement or '')]
    period = [i for i in cited if re.search(r'\brevenue\b(?!\s+(?:retention|churn|share|multiple))', i.statement or '', re.I)
              and not _RUN_RATE.search(i.statement or '')]
    return bool(run_rate and period)


def _period_kind(statement):
    s = statement or ''
    if re.search(r'\bQ[1-4]\b|\bquarter', s, re.I):
        return 'quarter'
    if re.search(r'\bH[12]\b|\bhalf\b', s, re.I):
        return 'half'
    if re.search(rf'{_MONTH}\s*[–—-]\s*{_MONTH}|\bnine\s+months|\bmonths\s+ended', s, re.I):
        return 'months'
    if re.search(r'\b(?:19|20)\d\d\b', s):
        return 'year'
    return None


_GROWTH_FROM_TO = re.compile(r'\b(revenue|sales|bookings)\s+(?:growth|grew|increas\w+|rose|rising)\s+from\s+'
                             r'(?P<a>(?:[^.;]|\.(?=\d))*?)\s+to\s+(?=(?:an?\s+)?(?:deck-reported\s+)?[$€£]\d)', re.I)


_PERIOD_MONTHS = {'quarter': 3, 'half': 6, 'months': 9, 'year': 12}


def _unequal_periods(sentence, items):
    """Two cited period-revenue items whose periods differ in length, where the arithmetic does not establish growth:
    $410,000 for a quarter after $1.1 million for a year (answer key D1). $560,000 in nine months after $310,000 for
    a year is more revenue in less time and stays (PalletBasisTests)."""
    cited = [i for i in items if i.ref in set(_cited_refs(sentence)) and
             re.search(r'\brevenue\b', i.statement or '', re.I) and not _RUN_RATE.search(i.statement or '')]
    # The revenue sentence of the record: slide 4's [S9] states $2.4 million of bookings before $410,000 of net
    # revenue (fixture order a7b4e6eb), and its first figure is not the revenue.
    parts = [(_revenue_part(i.statement), i.statement) for i in cited]
    dated = [(_PERIOD_MONTHS[k], _money(part)) for part, whole in parts
             for k in [_period_kind(part) or _period_kind(whole)] if k]
    dated = [(m, v) for m, v in dated if v]
    if len({m for m, _ in dated}) < 2:
        return False
    # Nine months of $560,000 "up from" a year of $310,000 (fixture order 22f96ee4) is still a comparison across
    # periods the deck does not reconcile: both figures stay, with their periods, and no growth is read off them.
    return True


def _revenue_part(statement):
    parts = [p for p in re.split(r'(?<=[.;])\s+', statement or '') if re.search(r'\brevenue\b', p, re.I)]
    return parts[0] if parts else (statement or '')


def _clause_figure(text, last=False):
    figs = [m.group(0) for m in _CITABLE_FIGURE.finditer(_REF.sub('', text))
            if re.match(r'[$€£]', m.group(0)) and _figure_tokens(m.group(0))]
    return (figs[-1] if last else figs[0]) if figs else None


def _from_to_comparable(sentence, m, items):
    """Whether "revenue grew from A [Sa] to B [Sb]" compares like with like, read from the records that state A and
    B: one metric, one scope (net or gross) and periods of one length. None when a figure has no single owner.
    A shorter period with more revenue than a longer one is still growth (PalletBasisTests)."""
    a, b = _clause_figure(m.group('a'), last=True), _clause_figure(sentence[m.end():])
    if not a or not b:
        return None
    cited = set(_all_refs(sentence))
    owners = [_figure_owner(_figure_tokens(f)[0], items, cited) for f in (a, b)]
    if not all(owners):
        return None
    (ia, pa), (ib, pb) = owners
    if _metric_of(pa) != _metric_of(pb) or not _metric_of(pa):
        return False
    scope = [re.search(r'\b(net|gross)\b', p, re.I) for p in (pa, pb)]
    if all(scope) and scope[0].group(1).lower() != scope[1].group(1).lower():
        return False
    ka, kb = _period_kind(pa) or _period_kind(ia.statement), _period_kind(pb) or _period_kind(ib.statement)
    if not ka or not kb or ka == kb:
        return True
    va, vb = _money(pa), _money(pb)
    if not va or not vb:
        return False
    return False                    # periods of different length are not compared (fixture order 22f96ee4)


# "which cover different periods and cannot be directly compared as a growth rate" (fixture order ff8a4880) denies
# the reading; a negation earlier in the same comma-free stretch governs the growth word.
_DENIAL_BEFORE = re.compile(r"\b(?:not|cannot|can't|never|no|neither|nor|without)\b[^,;:.—–]*$", re.I)


def _asserted_growth(text):
    """The first growth word the text asserts, skipping one a negation before it denies."""
    for g in re.finditer(rf'\b{_GROWTH}\b', text, re.I):
        if not _DENIAL_BEFORE.search(text[:g.start()]):
            return g
    return None


_UP_FROM = re.compile(r',?\s+(?:(?:up|down)\s+(?:sharply\s+|significantly\s+)?from|(?:an?\s+)?(?:increase|rise|decline)\s+'
                      r'from|compared\s+(?:with|to))\s+(?=(?:(?:the|a|its)\s+)?(?:[\w–-]+\s+){0,4}?(?:revenue|sales)\b|[$€£]\d)',
                      re.I)


def _drop_growth_phrases(sentence):
    """Growth readings removed. One that runs past a citation into the next list item ("... 11 customers suggesting
    multi-site expansion [S6], and ARR of $840,000 ... [S2]", fixture order c4b8a5fa) ends before that citation, which
    stays with the fact it cites; the next item is read on its own."""
    pos = 0
    while True:
        m = _GROWTH_PHRASE.search(sentence, pos)
        if not m:
            return sentence
        end = m.end()
        span = sentence[m.start():m.end()]
        listed = re.search(r'(?:\s*\[[^\]]*\])+(?=,\s+and\s+\S)', span)
        if listed and re.search(rf'\b{_GROWTH}\b', span[:listed.start()], re.I):
            end = m.start() + listed.start()
        sentence = sentence[:m.start()] + sentence[end:]
        pos = m.start()


def _trim_growth(sentence, items):
    # "net revenue grew from $1.1 million for full-year 2025 [S2] to $410,000 in a single quarter (Q3 2026) [S9]"
    # (fixture order a7b4e6eb): the whole clause, citations included, is read before growth is asserted.
    for m in reversed(list(_GROWTH_FROM_TO.finditer(sentence))):
        if _from_to_comparable(sentence, m, items) is False:
            sentence = f'{sentence[:m.start()]}{m.group(1)} of {m.group("a")} and {sentence[m.end():]}'
    if _mixed_bases(sentence, items):
        sentence = _drop_growth_phrases(sentence)
    if _unequal_periods(sentence, items):
        # "revenue growth from $310,000 in 2025 to $560,000 in the first nine months of 2026" compares a year with
        # nine months (fixture order cc33a860): the two stated figures, no growth.
        sentence = _GROWTH_FROM_TO.sub(lambda m: f'{m.group(1)} of {m.group("a")} and ', sentence)
        sentence = _drop_growth_phrases(sentence)
        # "$560,000, up from 2025 full-year revenue of $310,000 [S4, S3]" lists the two figures.
        sentence = _UP_FROM.sub(' and ', sentence)
    return sentence


# -- figures of different metrics or periods ---------------------------------------------------------------------
# Brindle Bay's Upside set "gross bookings of $2.4 million in Q3 2026 against calendar 2025 net revenue of $1.1
# million [S9, S2]" and then spoke of "the bookings growth" (fixture order 47679f4c): a quarter of bookings is not
# comparable with a year of net revenue, and no record states bookings growth. A comparison needs one metric and
# periods of one length; otherwise the figures stay as separate cited facts.
_SET_AGAINST = re.compile(r'\s+(?:against|versus|vs\.?|compared\s+(?:with|to))\s+', re.I)
_METRIC_GROWTH = re.compile(
    r'\b(?:(?P<lead>the|its|this|that)\s+)?(?:(?P<said>stated|reported|deck[- ]reported|disclosed)\s+)?'
    r'(?:(?P<metric>(?:gross\s+)?bookings|(?:net\s+)?revenue|sales)\s+(?:growth|increase|trajectory)'
    r'|(?:growth|increase)\s+in\s+(?:the\s+)?(?P<metric2>(?:gross\s+)?bookings|(?:net\s+)?revenue|sales)'
    r'|(?:growing|rising|increasing)\s+(?P<metric3>(?:gross\s+)?bookings|(?:net\s+)?revenue|sales))\b', re.I)


def _figure_owner(token, items, cited=()):
    """(item, the sentence of its statement that holds the figure) for the statement that states it. A figure several
    records state ($410,000 in [S1] and in slide 4's [S9], fixture order 87f3f4ff) resolves to the cited record; if
    still several, they must agree on metric and period length, or the figure has no single owner."""
    owners = []
    for i in items:
        if i.kind != 'statement':
            continue
        for part in re.split(r'(?<=[.;])\s+', i.statement or ''):
            if token in _figure_tokens(part):
                owners.append((i, part))
    if len({o[0].ref for o in owners}) > 1 and cited:
        owners = [o for o in owners if o[0].ref in cited] or owners
    if len({o[0].ref for o in owners}) == 1:
        return owners[0]
    if owners and len({(_metric_of(p), _period_kind(p) or _period_kind(i.statement)) for i, p in owners}) == 1:
        return owners[0]
    return None


def _metric_of(part):
    return ('bookings' if re.search(r'\bbookings\b', part, re.I) else
            'revenue' if re.search(r'\brevenue\b', part, re.I) else None)


def _separate_unlike_figures(sentence, items):
    for m in reversed(list(_SET_AGAINST.finditer(sentence))):
        # The amounts set against each other, not a date's day ("as of September 30, 2026 [S2] against", fixture order
        # c4b8a5fa).
        left = [t for t in _CITABLE_FIGURE.finditer(sentence[:m.start()])
                if _figure_tokens(t.group(0)) and re.match(r'[$€£]', t.group(0))]
        right = [t for t in _CITABLE_FIGURE.finditer(sentence, m.end())
                 if _figure_tokens(t.group(0)) and re.match(r'[$€£]', t.group(0))]
        if not left or not right or not re.match(r'[$€£]', left[-1].group(0)) or not re.match(r'[$€£]', right[0].group(0)):
            continue
        cited = set(_all_refs(sentence))
        a = _figure_owner(_figure_tokens(left[-1].group(0))[0], items, cited)
        b = _figure_owner(_figure_tokens(right[0].group(0))[0], items, cited)
        if not a or not b:
            continue
        # Bookings and revenue only: a net loss set against revenue for one year is a ratio, not a growth reading.
        if not (_metric_of(a[1]) and _metric_of(b[1])):
            continue
        # ARR is a run rate at a date, not revenue earned over a period: "ARR of $840,000 as of September 30, 2026 [S2]
        # against 2025 revenue of $310,000 [S3]" (fixture order c4b8a5fa). A growth claim between them still goes to
        # the repair (Fixture7090e1cTests); only figures set side by side are separated here.
        same_metric = (_metric_of(a[1]) == _metric_of(b[1])
                       and bool(_RUN_RATE.search(a[1])) == bool(_RUN_RATE.search(b[1])))
        same_length = _period_kind(a[1]) == _period_kind(b[1])
        if same_metric and same_length:
            continue
        group = re.compile(r'\s*\[[^\]]+\](?:\s*\[[^\]]+\])*').search(sentence, right[0].end())
        between = sentence[m.end():group.start()] if group else ''
        refs = _all_refs(group.group(0)) if group else []
        if group and set(refs) == {a[0].ref, b[0].ref} and a[0].ref != b[0].ref and not re.search(r'[;\[]', between):
            sentence = (f'{sentence[:m.start()]} [{a[0].ref}] and {sentence[m.end():group.start()]} [{b[0].ref}]'
                        f'{sentence[group.end():]}')
        else:
            sentence = f'{sentence[:m.start()]} and {sentence[m.end():]}'
    return _drop_unstated_growth(sentence, items)


def _drop_unstated_growth(sentence, items):
    """"the bookings growth" with no record stating growth and no two records of that metric for periods of one
    length: the stated bookings."""
    def fix(m):
        named = m.group('metric') or m.group('metric2') or m.group('metric3')
        metric = 'bookings' if 'booking' in named.lower() else 'revenue'
        # A growth the text points at ("the stated revenue growth", "its revenue growth"); a bare phrase is read as
        # before, and a mechanism ("Growth in revenue is a function of the number of sites") is not a premise.
        pointed = bool(m.group('lead') or m.group('said'))
        if not pointed and not (m.group('metric') and re.search(r'\sgrowth$', m.group(0), re.I)):
            return m.group(0)
        own = [i for i in items if i.kind == 'statement' and re.search(rf'\b{metric}\b', i.statement or '', re.I)]
        if any(re.search(rf'\b{_GROWTH}\b', i.statement or '', re.I) for i in own):
            return m.group(0)
        # Revenue earned over a period: not an ARR run rate and not a retention rate, which share the word (fixture
        # order 2e86bcad: ARR "as of" a date counted as a second year of revenue beside 2025's, so "the stated revenue
        # growth" stood).
        own = [i for i in own if not _RUN_RATE.search(i.statement or '') and not _RETENTION.search(i.statement or '')
               and re.search(r'[$€£]\d', i.statement or '')]
        kinds = [_period_kind(i.statement) for i in own if _period_kind(i.statement)]
        if any(kinds.count(k) >= 2 for k in set(kinds)):
            return m.group(0)
        lead = (m.group('lead') or '').lower()
        lead = {'the': 'the ', 'its': 'its ', 'this': 'the ', 'that': 'the '}.get(lead, '')
        if m.group(0)[:1].isupper():
            lead = lead[:1].upper() + lead[1:]
        dated = [(i, _amount_and_period(i.statement)) for i in own]
        dated = [(i, d) for i, d in dated if d]
        if metric == 'revenue' and dated and pointed and not _cited_refs(sentence[m.end():m.end() + 2]):
            # "the stated revenue growth" where the deck gives revenue for separately dated periods: those figures.
            figures = '; '.join(f'{amount} for {period} [{i.ref}]' for i, (amount, period) in dated)
            noun = 'figures' if len(dated) > 1 else 'figure'
            said = 'stated ' if lead.lower() != 'its ' else ''
            lead = lead or ('The ' if m.group(0)[:1].isupper() else 'the ')
            return f'{lead}{said}revenue {noun} ({figures})'
        return f'{lead}stated {named}' if lead else f'stated {named}'
    return _METRIC_GROWTH.sub(fix, sentence)


def _amount_and_period(statement):
    """("$310,000", "full-year 2025") from "2025 revenue: $310,000", or None."""
    amount = re.search(_MONEY, statement or '')
    period = _ITEM_PERIOD.search(statement or '')
    if not amount or not period or re.search(r'\bas\s+of\b', statement, re.I):
        return None
    label = period.group(0)
    return amount.group(0), f'full-year {label}' if re.fullmatch(r'(?:19|20)\d\d', label) else label


# -- absence topics the records contradict --------------------------------------------------------------------
# "The statements extracted from the deck do not include a traction statement or risk statement, ..., leaving growth
# trajectory and identified business risks unaddressed" when slide 4 states bookings, revenue, students and tutors
# (fixture order 47679f4c): the traction absence goes, the supported risk-statement gap stays.
_TRACTION_TOPIC = re.compile(r'(?:an?\s+)?traction\s+(?:statement|summary|data|figures?|metrics?|section)s?', re.I)
_TRACTION_EFFECT = re.compile(r'(?:the\s+)?(?:company[\'’]s\s+)?(?:growth\s+trajectory|traction)(?:\s+and\s+|\s*,\s*)', re.I)
_TRACTION_CATEGORIES = ('Traction', 'Bookings', 'Reach', 'Supply', 'Contracts')
_ABSENCE_WORDS = re.compile(r'\b(?:no|not|without|absent|missing|lacks?|omits?)\b', re.I)


_TOPIC_ABSENT = re.compile(r'(?:\bdo(?:es)?\s+not\s+(?:include|contain|provide|disclose|state|present)|\bno\b|\bwithout\b|'
                           r'\blacks?\b|\bmissing\b|\babsence\s+of\b|\bomits?\b)\s+(?:[\w-]+\s+){0,3}?$', re.I)


def _drop_false_topic_gaps(sentence, items):
    m = _TRACTION_TOPIC.search(sentence)
    if not m or not _TOPIC_ABSENT.search(sentence[:m.start()]):
        return sentence
    if not any(i.kind == 'statement' and i.category in _TRACTION_CATEGORIES and re.search(r'\d', i.statement or '')
               for i in items):
        return sentence
    after = re.match(r'\s*(?:,\s*|\s+or\s+|\s+and\s+|\s+nor\s+)', sentence[m.end():])
    before = re.search(r'(?:,\s*|\s+or\s+|\s+and\s+|\s+nor\s+)$', sentence[:m.start()])
    if after:
        rest = sentence[m.end() + after.end():]
        article = re.match(r'(?:an?\s+)', m.group(0))
        if article and not re.match(r'(?:an?|the)\s', rest):
            rest = ('an ' if re.match(r'[aeiou]', rest, re.I) else 'a ') + rest
        sentence = sentence[:m.start()] + rest
    elif before:
        sentence = sentence[:before.start()] + sentence[m.end():]
    else:
        return ''          # the sentence said only that traction was missing
    effect = re.search(r'\bleaving\b', sentence)
    if effect:
        sentence = sentence[:effect.end()] + ' ' + _TRACTION_EFFECT.sub('', sentence[effect.end():].lstrip(), count=1)
    return sentence


# -- a growth mechanism the deck does not state ----------------------------------------------------------------------
# "The stated multi-site customer structure (23 sites, 11 customers) [S6] and the per-site subscription model [S10]
# together define a path to ARR growth through site additions within existing accounts" (fixture order 9d03c36d):
# slide 4 gives one count, slide 6 a price. The cited facts stay; the mechanism becomes an open question unless a
# record states it.
_GROWTH_VERB = (r'(?:defines?|creates?|provides?|offers?|opens?|establish(?:es)?|forms?|supports?|enables?|'
                r'underpins?|impl(?:y|ies)|suggests?|gives?|points?\s+to|sets?\s+up|positions?)')
_GROWTH_PATH = re.compile(
    rf'\s*\b(?:together\s+)?{_GROWTH_VERB}\b(?:\s+(?:the\s+company|it|investors))?\s+'
    r'(?:(?:a|an|the)\s+(?:[\w-]+\s+){0,2}?(?:path|route|pathway|mechanism|engine|lever|avenue|opportunity|runway|room)'
    r'\s+(?:to|for)|to)\s+(?P<what>[^.;]*?\b(?:growth|grow|expan\w+|upsell\w*|additions?|adding)\b[^.;]*)', re.I)
_STATES_MECHANISM = re.compile(r'\bexpan\w+|\badded\b|\badd(?:s|ing)?\s+(?:new\s+)?(?:sites?|seats?|locations?|users?)\b|'
                               r'\bup\s+from\b|\bfrom\s+\d[\d,]*\s+to\s+\d|land[- ]and[- ]expand|\bupsell', re.I)
_LEAD_LABEL = re.compile(r'^\s*(?:[-•*]\s+|\d+[.)]\s+)?(?:(?:Disclosed|Missing|Upside|Base|Downside)\s*:\s+)?')


def _frame_growth_mechanism(sentence, items):
    m = _GROWTH_PATH.search(sentence)
    if not m or _asks(sentence):
        return sentence
    if any(i.kind == 'statement' and _STATES_MECHANISM.search(i.statement or '') for i in items):
        return sentence
    by_ref = {i.ref: i for i in items}
    cited = [by_ref[r] for r in _all_refs(sentence[:m.start()]) if r in by_ref and by_ref[r].kind == 'statement']
    lead = _LEAD_LABEL.match(sentence).group(0)
    what = re.sub(r'\s*(?:\[[^\]]*\]\s*)+', ' ', m.group('what')).strip().rstrip('.,;')
    question = f'The deck does not establish {what}; that is a question for management.'
    if not cited:
        rest = (sentence[:m.start()] + sentence[m.end():]).strip()
        return f'{rest} {question}' if re.search(r'\w', _REF.sub('', rest[len(lead):])) else f'{lead}{question}'
    facts = '; '.join(f'\u201c{i.statement.strip().rstrip(".")}\u201d [{i.ref}]' for i in cited)
    return f'{lead}The company states {facts}. {question}'


# -- a qualifier shared out across references ------------------------------------------------------------------------
# "lose an average of $48,000 a year to unbilled procedures, and that front-desk staff reconcile claims by hand —
# both figures described as company estimates [S18, S22]" (fixture order 03593351): only slide 2's $48,000 line says
# "company estimate". Each reference goes to the part it supports; the qualifier only with the record that states it.
_SHARED_QUALIFIER = re.compile(
    r'(?:\s+[—–-]\s+|,\s+)(?:both|all|each|the\s+two|these)(?:\s+(?:figures|statements|claims|numbers|points))?\s+'
    r'(?:(?:are|were|is)\s+)?(?:described|characteri[sz]ed|presented|stated|labell?ed|given|identified)\s+as\s+'
    r'(?:the\s+)?(?P<who>company(?:\'s|\u2019s)?\s+(?:own\s+)?)?(?P<q>estimates?|projections?|targets?|forecasts?)\s*'
    r'(?P<g>(?:\[[^\]]+\]\s*)+)', re.I)


def _attribute_qualifier(sentence, items):
    m = _SHARED_QUALIFIER.search(sentence)
    if not m:
        return sentence
    by_ref = {i.ref: i for i in items}
    refs = [r for r in _all_refs(m.group('g')) if r in by_ref]
    stem = m.group('q').lower()[:6]
    has = [r for r in refs if stem in (by_ref[r].statement or '').lower()]
    if not has or len(has) == len(refs):
        return sentence
    head, tail = sentence[:m.start()], sentence[m.end():]
    seps = list(re.finditer(r',?\s+and\s+that\s+|;\s+|,\s+and\s+(?=the\s+company|it\s)', head))
    bounds = [0] + [x.start() for x in seps] + [len(head)]
    parts = [head[bounds[k]:bounds[k + 1]] for k in range(len(bounds) - 1)]
    assigned = {k: [] for k in range(len(parts))}
    for r in refs:
        score = [len(_support(by_ref[r], re.sub(r'^,?\s+and\s+that\s+|^;\s+', '', part))) for part in parts]
        assigned[max(range(len(parts)), key=lambda k: score[k])].append(r)
    noun = re.sub(r's$', '', m.group('q').lower())
    who = 'company ' if m.group('who') else ''
    out = []
    for k, part in enumerate(parts):
        own = assigned[k]
        qual = f', described as a {who}{noun}' if any(r in has for r in own) else ''
        out.append(f'{part.rstrip()}{qual} [{", ".join(own)}]' if own else part)
    end = tail if tail.strip() else '.'
    return ''.join(out) + (end if end.lstrip()[:1] in '.!?' else ' ' + end.lstrip())


# -- a check sentence without its check -----------------------------------------------------------------------------
# "• ARR: The company states $840,000 ARR as of September 30, 2026 [S2]. This figure was checked against an external
# source but nothing could be concluded." (fixture order 1ea948ff): the check is the one recorded for the figure the
# sentence before states; its outcome is rendered from the record, with its reference.
_CHECK_REFERENT = re.compile(r'^\s*(?:(?:this|the|that)\s+(?:figure|claim|number|amount|count|metric|statement)|it)\b', re.I)


def _attach_check_refs(line, items):
    claims = [i for i in items if i.kind == 'claim']
    if not claims or not _CHECKED.search(line):
        return line
    by_ref = {i.ref: i for i in items}
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z])', line)
    for k in range(1, len(parts)):
        sentence, bare = parts[k], _REF.sub('', parts[k])
        if (not _CHECK_REFERENT.search(bare) or not _CHECKED.search(bare) or _NOT_CHECKED.search(bare)
                or _proposed(sentence) or _asks(sentence) or any(r in by_ref and by_ref[r].kind == 'claim'
                                                                  for r in _all_refs(sentence))):
            continue
        cited = [by_ref[r] for r in _all_refs(parts[k - 1]) if r in by_ref and by_ref[r].kind == 'statement']
        match = [c for c in claims if any((c.statement or '').strip() == (i.statement or '').strip() or
                                          set(_figure_tokens(c.statement or '')) & set(_figure_tokens(i.statement or ''))
                                          for i in cited)]
        if len(match) != 1:
            continue
        parts[k] = (f'This figure was checked against public sources: {_OUTCOME_PHRASE[check_outcome(match[0])]} '
                    f'[{match[0].ref}].')
    return ' '.join(parts)


# -- prose inside a citation bracket ----------------------------------------------------------------------------------
# "no ... churn rate is disclosed [S16 states net revenue retention but not its components]" (fixture order
# 1ea948ff): the bracket holds the reference; what the record says goes in the sentence, cited where it is said.
_PROSE_GROUP = re.compile(r'\s*\[(?P<ref>[SC]\d+)\s*[:—–-]?\s*(?P<verb>states?|shows?|gives?|reports?|lists?|notes?|says?)\s+'
                          r'(?P<prose>[^\]]+)\]', re.I)


def _prose_out_of_brackets(sentence):
    def fix(m):
        prose = m.group('prose').strip()
        cut = re.search(r'\s+(?:but|while|although|though|without)\b|,\s', prose)
        head, tail = (prose[:cut.start()], prose[cut.start():]) if cut else (prose, '')
        verb = m.group('verb').lower()
        verb = verb if verb.endswith('s') else ('says' if verb == 'say' else verb + 's')
        return f'; the deck {verb} {head} [{m.group("ref")}]{tail}'
    return _PROSE_GROUP.sub(fix, sentence)


# -- a premise no record states -----------------------------------------------------------------------------------
# "How does the 1.4% monthly logo churn rate ... translate into dollar-based net revenue retention, given that
# practices vary by size and subscription tier [S17, S8]?" (fixture order 55c34f77): slide 5 states one price, "$299
# per practice per month"; no record states tiers. The premise goes, and so does a citation only it used.
_VARY_PREMISE = re.compile(r',?\s*(?:given\s+that|since|as|because)\s+(?P<who>[^,?\[]*?)\s+var(?:y|ies)\s+(?:widely\s+)?'
                           r'(?:by|in)\s+(?P<dims>[^?\[]*?)(?=\s*\[|\?|$)', re.I)


def _drop_unstated_premise(sentence, items):
    m = _VARY_PREMISE.search(sentence)
    if not m:
        return sentence
    evidence = ' '.join((i.statement or '').lower() for i in items)
    dims = [w for w in re.findall(r'[a-z]+', m.group('dims').lower())
            if w not in ('and', 'or', 'the', 'their', 'subscription', 'plan', 'plans', 'by', 'in')]
    if not dims or all(re.search(rf'\b{re.escape(w[:5])}', evidence) for w in dims):
        return sentence
    premise = m.group(0)
    out = sentence[:m.start()] + sentence[m.end():]
    by_ref = {i.ref: i for i in items}
    for group in list(_GROUP.finditer(out)):
        refs = [r.strip() for r in re.split(r'[,;]', group.group(1))]
        drop = [r for r in refs if r in by_ref and _support(by_ref[r], premise) - _support(by_ref[r], out)
                and not _strong(_support(by_ref[r], out[:group.start()]))]
        keep = [r for r in refs if r not in drop]
        if drop and keep:
            out = out[:group.start()] + f'[{", ".join(keep)}]' + out[group.end():]
    return out


# -- a check citation the text does not name ----------------------------------------------------------------------
# "Missing: Independently established financials, current cash balance, burn rate, customer acquisition cost, and the
# basis for the $4.1 billion market size estimate [C2, C7]" (fixture order 0f26f991): [C7] checked the market size
# the text names; [C2] checked the customer count, which the text does not name.
def _drop_unnamed_checks(sentence, items):
    claims = {i.ref: i for i in items if i.kind == 'claim'}
    if len(claims) < 2:
        return sentence
    # "[C1][C2][C4][C5][C6]" is one group: read one way, the rule gave a different answer once a later pass merged them
    # (fixture order c4b8a5fa, Downside). Unchanged groups keep their form.
    merged = re.sub(r'\]\s*\[', ', ', sentence)
    if merged != sentence:
        out = _drop_unnamed_checks(merged, items)
        return sentence if out == merged else out
    out, shift = sentence, 0
    for segment, refs, group in list(_segments(sentence)):
        cited = [r for r in refs if r in claims]
        if len(cited) < 2 and not (cited and len(refs) > len(cited)):
            continue
        bare = _REF.sub('', segment)
        # "1. No external validation of any financial figure: Revenue, ARR, and customer count figures were checked
        # [C1–C6]" (fixture order 52478ad9): a heading before the colon is a label; when the statement after it names
        # its checks, those are the ones it covers.
        label = re.match(r'\s*(?:\d+[.)]\s*|[-•*·–]\s*)?(?:Disclosed:\s*|Missing:\s*)?[^:;\[\]]{3,90}?:\s+(?=\S)', bare)
        if label and _named_checks(bare[label.end():], [claims[r] for r in cited]):
            bare = bare[label.end():]
        # "All claims checked ... — including funding raised, customer count, revenue, and MRR — ... [C1..C6]"
        # (fixture order ed7ae99c): the list gives examples of a set the sentence names as a whole.
        if _QUANTIFIED_CLAIMS.search(bare) and re.search(r'\b(?:including|such\s+as|e\.g\.|for\s+example)\b', bare, re.I) \
                or re.search(r'\b(?:all|every|each)\s+(?:the\s+)?(?:claims?|checks?)\s+(?:that\s+(?:was|were)\s+)?'
                             r'(?:checked|submitted)\b', bare, re.I):
            continue
        # "revenue figures" names every revenue check, MRR and ARR included (fixture order e3cb954c, [C2, C5]); "any of
        # the key financial or customer metrics [C1, C2, C4, C5, C6]" (replay of fixture order ff8a4880): the financial
        # figures are the revenue and funding checks; "traction" and "operational" name customers (and headcount).
        named = _broadly_named_checks(bare, [claims[r] for r in cited])
        unnamed = [r for r in cited if r not in named
                   and not (_figures(claims[r].statement) & _figures(bare))]
        if not named or not unnamed:
            continue
        keep = [r for r in refs if r not in unnamed]
        new = f'[{", ".join(keep)}]'
        a, b = group.start() + shift, group.end() + shift
        out = out[:a] + new + out[b:]
        shift += len(new) - (b - a)
    return out


# -- check wording governs only its own predication ---------------------------------------------------------------
# "... as the deck's core revenue claims remain uncorroborated [C2, C3] and gross margin, cash balance, and monthly burn
# are deck-reported figures that the company itself states are absent from the deck [S13]" (fixture order dcdee771):
# "uncorroborated" governs the revenue claims; the listed metrics take the gap predicate that follows them.
_PREDICATE = re.compile(r'\b(?:is|are|was|were|remains?|has|have|had|states?|stated|omits?|lacks?|'
                        r'would|could|should|might|can|will)\b', re.I)


_BACK_SUBJECT = re.compile(r'(?:none(?:\s+of\s+(?:them|these|which))?|which|they|it|these|those|all|each|both|neither)?',
                           re.I)


def _check_scope(clause):
    """The text of a clause its check wording governs. A list item belongs to the predicate after it; items with
    none after them ("We checked revenue, gross margin and burn") belong to the predicate before."""
    groups, pending = [], []
    for piece in re.split(r',\s|\band\b|—', clause):
        own = _DECK_LABEL.search(piece) or _GAP_WORDING.search(piece)
        checked, verb = _CHECKED.search(piece), _PREDICATE.search(piece)
        marks = [m.start() for m in (own, checked, verb) if m]
        subject = piece[:min(marks)].strip() if marks else None
        if marks and groups and not subject:
            # "... are deck-reported and were checked": a predicate with no subject of its own shares the one before.
            groups[-1].extend(pending + [piece])
            pending = []
            continue
        if marks and groups and not own and not checked and _BACK_SUBJECT.fullmatch(subject):
            # "We checked revenue, gross margin and burn, and none could be confirmed": the list stays with "checked".
            groups[-1].extend(pending)
            groups.append([piece])
            pending = []
            continue
        pending.append(piece)
        if marks:
            groups.append(pending)
            pending = []
    if pending:
        if groups:
            groups[-1].extend(pending)
        else:
            groups.append(pending)
    keep = []
    for group in groups:
        text, tail = ' '.join(group), group[-1]
        if (_CHECKED.search(text) and not _NOT_CHECKED.search(text)
                and not _DECK_LABEL.search(tail) and not _GAP_WORDING.search(tail)):
            keep.append(' '.join(piece for piece in group if not _DECK_LABEL.search(piece)))
    return ' '.join(keep)


# The same sentence, rendered: the checked claims keep their check refs; the omitted metrics become their own
# sentence, cited only to the disclosure-gap statement that names them. Slide 8 [S13] names cash balance and
# monthly burn, not gross margin, so gross margin is "not found" rather than cited to it.
_CHECKS_THEN_GAPS = re.compile(r'^(?P<checks>.*?\[C\d+(?:,\s*C\d+)*\])\s*,?\s+and\s+(?P<list>[^\[\].;]+?)\s+(?:is|are)\s+'
                               r'(?P<pred>[^\[\];]*?)\s*\[(?P<refs>S\d+(?:,\s*S\d+)*)\]\.?\s*$')


def _join_words(words, conj):
    return words[0] if len(words) == 1 else f'{", ".join(words[:-1])}{"," if len(words) > 2 else ""} {conj} {words[-1]}'


def _separate_gaps_from_checks(sentence, items):
    m = _CHECKS_THEN_GAPS.match(sentence)
    if not m or not _GAP_WORDING.search(m.group('pred')):
        return sentence
    checks = _clauses(m.group('checks'))[-1]
    if not _CHECKED.search(_REF.sub('', checks)) or _NOT_CHECKED.search(_REF.sub('', checks)) or _proposed(checks):
        return sentence
    by_ref = {item.ref: item for item in items}
    refs = [r.strip() for r in m.group('refs').split(',')]
    gaps = [by_ref.get(r) for r in refs]
    if not all(g is not None and g.kind == 'statement' and _GAP_WORDING.search(g.statement or '') for g in gaps):
        return sentence
    stated = ' '.join(g.statement or '' for g in gaps)
    topics = [t.strip() for t in re.split(r'\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+', m.group('list')) if t.strip()]
    covered, missing = [], []
    for topic in topics:
        patterns = [pat for pat in UNCHECKED_TOPICS.values() if pat.search(topic)]
        named = (any(pat.search(stated) for pat in patterns) if patterns else
                 any(w.lower() in stated.lower() for w in re.findall(r'[A-Za-z]{4,}', topic)))
        (covered if named else missing).append(topic)
    if not covered:
        return sentence
    out = (f'{m.group("checks").rstrip(" ,")}. The company states the deck does not include '
           f'{_join_words(covered, "or")} [{", ".join(refs)}]')
    if missing:
        out += (f'; {_join_words(missing, "and")} {"is" if len(missing) == 1 else "are"} not found in the statements '
                'extracted from the deck')
    return out + '.'


# -- a recommendation joined to completed checks by a dash -----------------------------------------------------------
# "Audited financial statements for fiscal 2025 ... would allow independent assessment of whether the deck-reported
# revenue, gross margin, net loss, and cash figures [S3, S10, S11, S12, S13] reflect ... — MRR and fiscal 2025 revenue
# were checked against external sources but nothing could be concluded [C4, C5], and ..." (fixture order 92d3c8b4):
# the proposed diligence and the recorded checks become two sentences.
_DASH = re.compile(r'\s+[—–]\s+|\s*—\s*')


def _separate_proposal_from_checks(sentence):
    parts = _DASH.split(sentence)
    if len(parts) != 2:
        return sentence
    first, second = parts
    if not (_proposed(first) and _CHECKED.search(_REF.sub('', second)) and not _proposed(second)):
        return sentence
    first = first.rstrip(' ,;')
    second = second.strip()
    return f'{first}. {second[:1].upper()}{second[1:]}'


# -- a cumulative figure stays cumulative --------------------------------------------------------------------------
# "We have served 9,800 students since launch" (slide 4) is cumulative. "lacks a launch date and a definition of
# 'served,' making it impossible to interpret as an active, repeat, or cumulative user metric" (fixture order
# 87f3f4ff) unsays that; the launch date and "served" stay open, and so do active and repeat usage.
_CUMULATIVE_STATED = re.compile(r'\bsince\s+(?:launch|inception|founding|\d{4})\b|\bto\s+date\b|\bin\s+total\b|'
                                r'\bcumulative(?:ly)?\b', re.I)
_USAGE_KINDS = r'(?:active|repeat|unique|recurring|cumulative|current|one-time|total)'
_USAGE_LIST = re.compile(rf'\b(?P<art>an?\s+)?(?P<list>{_USAGE_KINDS}(?:\s*,\s*{_USAGE_KINDS})*,?\s+(?:or|and)\s+'
                         rf'{_USAGE_KINDS})\b', re.I)


def _keep_cumulative_label(sentence, items):
    if not re.search(r'\bcumulative\b', sentence, re.I):
        return sentence
    refs = set(_all_refs(sentence))
    figures = set(_figure_tokens(_REF.sub('', sentence)))
    cumulative = [i for i in items if i.kind == 'statement' and _CUMULATIVE_STATED.search(i.statement or '')
                  and (i.ref in refs or figures & set(_figure_tokens(i.statement or '')))]
    if not cumulative:
        return sentence

    def drop(m):
        words = [w for w in re.split(r'\s*,\s*(?:or\s+|and\s+)?|\s+(?:or|and)\s+', m.group('list').strip(' ,'))
                 if w and w.lower() != 'cumulative']
        if len(words) == len(re.split(r'\s*,\s*(?:or\s+|and\s+)?|\s+(?:or|and)\s+', m.group('list').strip(' ,'))):
            return m.group(0)
        joiner = ' or ' if re.search(r'\bor\b', m.group('list')) else ' and '
        listed = words[0] if len(words) == 1 else ', '.join(words[:-1]) + joiner + words[-1]
        art = m.group('art') or ''
        if art:
            art = ('an ' if listed[:1].lower() in 'aeiou' else 'a ')
            art = art.capitalize() if m.group('art')[:1].isupper() else art
        return f'{art}{listed}'
    return _USAGE_LIST.sub(drop, sentence)


# -- trend wording --------------------------------------------------------------------------------------------------
# "whether the implied quarterly trajectory reflects durable unit economics" beside $1.1 million for calendar 2025
# and $410,000 for Q3 2026 (fixture order a665a73e): a trajectory needs the deck to report a trend, or figures of
# one metric over periods of one length (or a shorter period with more, PalletBasisTests).
# A figure trend names a metric or a period, or calls itself implied: "the trajectory from traction to sustainable
# business" (memo 103) is not one.
_TREND_PHRASE = re.compile(r'\b(?:the\s+|a\s+|its\s+)?(?:(?:implied|apparent)\s+(?:(?:quarterly|annual|monthly|revenue|'
                           r'bookings|sales|growth)\s+){0,2}|(?:(?:implied|apparent|stated|current|recent|underlying)\s+)?'
                           r'(?:(?:quarterly|annual|monthly|revenue|bookings|sales|growth)\s+){1,2})'
                           r'(?:trajector(?:y|ies)|trend(?:s|line)?|momentum|ramp)\b', re.I)
_TREND_STATED = re.compile(rf'\b(?:{_GROWTH}|trajectory|trend|doubl\w+|tripl\w+|year[\s-]over[\s-]year|YoY|'
                           rf'quarter[\s-]over[\s-]quarter|QoQ|month[\s-]over[\s-]month|MoM)\b', re.I)


def _trend_supported(items, metric):
    """True when the deck reports a trend, or its figures of the metric support one; also True when there are not
    two distinct figures to infer a trend between ("no revenue ... for assessing growth trajectory", memos 102/103
    name a gap, not a trend)."""
    own = [i for i in items if i.kind == 'statement' and re.search(rf'\b{metric}\b', i.statement or '', re.I)]
    if any(_TREND_STATED.search(i.statement or '') for i in own):
        return True
    dated = []
    for i in own:
        part = next((p for p in re.split(r'(?<=[.;])\s+', i.statement or '') if re.search(rf'\b{metric}\b', p, re.I)),
                    i.statement or '')
        kind = _period_kind(part) or _period_kind(i.statement)
        if kind and _money(part):
            dated.append((_PERIOD_MONTHS[kind], _money(part)))
    if len({v for _, v in dated}) < 2:
        return True
    for k, (ma, va) in enumerate(dated):
        for mb, vb in dated[k + 1:]:
            if va == vb:
                continue        # one figure stated twice ($410,000 in [S1] and [S9]) is not two periods
            if ma == mb or (ma < mb and va > vb) or (mb < ma and vb > va):
                return True
    return False


def _drop_unsupported_trend(sentence, items):
    def fix(m):
        metric = 'bookings' if re.search(r'bookings', m.group(0), re.I) else 'revenue'
        if _trend_supported(items, metric):
            return m.group(0)
        return 'the stated bookings' if metric == 'bookings' else 'the stated revenue'
    return _TREND_PHRASE.sub(fix, sentence)


def strip_unsupported_wording(text, items):
    """The text without characterisations, attributions, cumulative totals and growth comparisons that no
    evidence item states."""
    if not isinstance(text, str):
        return text
    # "Revenue, ARR, and customer count figures were checked ... [C1–C6]" (fixture order 52478ad9): the range is read as
    # its references before any rule counts or names the checks.
    text = expand_ref_ranges(text)
    text = _scope_market(text, items)
    text = '\n'.join(_label_run_rate(line, items) for line in text.split('\n'))
    evidence = ' '.join(item.statement or '' for item in items)

    def attribution(m):
        words = {w.lower() for w in re.findall(r'[A-Za-z]{6,}', m.group('what'))} - _ATTRIBUTION_FILLER
        return m.group(0) if any(w in evidence.lower() for w in words) else ''
    text = _ATTRIBUTION.sub(attribution, text)
    if not re.search(r'\baddressable\b', evidence, re.I):
        text = _ADDRESSABLE.sub('', text)
    text = _name_the_period(text, items)
    text = keep_trailing_windows(text, items)
    # The cumulative label is read per line: "... served 9,800 students since launch [S10]. The deck does not define
    # whether this figure is cumulative or active" names the figure in the sentence before.
    text = '\n'.join(_attach_check_refs(_keep_cumulative_label(' '.join(_attribute_qualifier(_frame_growth_mechanism(
                                  _prose_out_of_brackets(_drop_unnamed_checks(_drop_unstated_premise(
                                  _drop_unsupported_trend(_separate_gaps_from_checks(
                                  _separate_proposal_from_checks(_drop_false_topic_gaps(
                                  _separate_unlike_figures(_strip_expansion_inference(_trim_growth(
                                      _scope_check_outcomes(_check_unit_economics(
                                          _drop_unstated_mechanism(_drop_unstated_interpretation(_ask_relation_neutrally(_render_figure_checks(_cite_named_checks(s, items), items), items), items), items), items), items), items), items),
                                                           items), items)), items), items), items), items)), items),
                                                                       items)
                              for s in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line)), items), items)
                     for line in text.split('\n'))

    def characterisation(m):
        word = m.group(0).strip().lower()
        return m.group(0) if word in evidence.lower() else ''
    text = _CHARACTERISATION.sub(characterisation, text)

    def cumulative(m):
        figure = m.group('fig') or m.group('fig2')
        holders = [item.statement or '' for item in items if figure in (item.statement or '')]
        if any(_STATES_TOTAL.search(h) for h in holders):
            return m.group(0)
        round_ = next((r.group(1) for h in holders for r in [_ROUND.search(h)] if r), '')
        return f'{figure} {round_} round' if round_ else f'{figure} raised'
    return _CUMULATIVE.sub(cumulative, text)


_NUMBER_WORDS = ('no', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven',
                 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen', 'twenty')
_CHECK_LABELS = {'funding_raised': 'funding raised', 'customers': 'customer count', 'employees': 'employee count',
                 'market_size': 'market size', 'valuation': 'valuation', 'users': 'user count'}
_CHECK_MONEY = re.compile(r'[$€£]\d[\d,]*(?:\.\d+)?(?:\s*(?:million|billion|thousand)\b|[MBK]\b)?')
_CHECK_COUNT = re.compile(r'\b(?!(?:19|20)\d\d\b)(?:\d{1,3}(?:[ ,]\d{3})+|\d+(?:\.\d+)?)(?:[MBK]\b)?\+?')
# A sentence that makes its own tally of the checks: "The structured check of six claims ... returned no
# external evidence" (QA order d258e750 named six topics and cited none; Pallet's named six of seven).
_TALLY = re.compile(r'\b(?:all|every|each|none\s+of\s+the|' + '|'.join(_NUMBER_WORDS[1:]) + r'|\d+)\s+'
                    r'(?:of\s+the\s+)?(?:[\w-]+\s+){0,4}?claims\b', re.I)


_QUANTIFIED_CLAIMS = re.compile(r'\b(?:every|all|each|none\s+of\s+the|any\s+of\s+the)\s+(?:[\w-]+\s+){0,5}?'
                                r'(?:claims?|checks?|figures?|metrics?)\b', re.I)


_ABOUT_THE_CHECKS = re.compile(r'(?:every|all|each)\s+(?:(?:of\s+)?the\s+)?(?:(?:checked|submitted)\s+)?'
                               r'(?:claims?|checks?)|(?:every|all|each)\s+(?:(?:of\s+)?the\s+)?checked\s+(?:figures?|metrics?)',
                               re.I)


def _count_word(n):
    return _NUMBER_WORDS[n] if n < len(_NUMBER_WORDS) else str(n)


def _check_label(claim):
    statement = claim.statement or ''
    if claim.category == 'revenue':
        label = ('MRR' if re.search(r'\bMRR\b|monthly recurring', statement, re.I) else
                 'ARR' if re.search(r'\bARR\b|annual recurring', statement, re.I) else 'revenue')
    elif claim.category in _CHECK_LABELS:
        label = _CHECK_LABELS[claim.category]
    else:
        return f'{(claim.category or "figure").replace("_", " ")} ("{statement}") [{claim.ref}]'
    figure = _CHECK_MONEY.search(statement) or _CHECK_COUNT.search(statement)
    return f'{label} of {figure.group(0)} [{claim.ref}]' if figure else f'{label} ("{statement}") [{claim.ref}]'


_SUBSET = re.compile(r'\b(' + '|'.join(_NUMBER_WORDS[1:]) + r'|\d+)\s+of\s+(?:the|these|those)\s+('
                     + '|'.join(_NUMBER_WORDS[1:]) + r'|\d+)\s+(?:[\w-]+\s+){0,2}?claims\b', re.I)


def _number(word):
    word = word.lower()
    return int(word) if word.isdigit() else (_NUMBER_WORDS.index(word) if word in _NUMBER_WORDS else None)


def _valid_subset(sentence, claim_refs, n):
    """"N of the M checked claims [refs]" with M the number that ran, N smaller, and N claims cited."""
    m = _SUBSET.search(sentence)
    if not m:
        return False
    part, whole = _number(m.group(1)), _number(m.group(2))
    return whole == n and part is not None and part < n and len(set(_all_refs(sentence)) & claim_refs) == part


_CHECK_TOPICS = {
    'funding_raised': re.compile(r'\b(?:prior\s+funding|(?:pre-)?seed(?:\s+(?:round|funding))?|funding\s+raised|'
                                 r'capital\s+raised|prior\s+(?:round|capital)|funding)\b(?!\s+(?:sought|requested|ask))',
                                 re.I),
    'customers': re.compile(r'\bcustomer\s+count\b|\b(?:paying\s+)?customers\b|\bpractice\s+count\b|'
                           # "revenue, customer, ARR, and funding figures", "any financial or customer metric"
                           r'\bcustomer\b(?!\s+(?:acquisition|lifetime|concentration|churn|retention|support|service|success|'
                           r'segment|type|profile|base\s+(?:is|are)))(?=[^.;]{0,40}?\b(?:figures?|metrics?|numbers?|counts?|'
                           r'data|claims?)\b)', re.I),
    'employees': re.compile(r'\bemployee\s+count\b|\bheadcount\b|\bemployees\b', re.I),
    'market_size': re.compile(r'\bmarket\s+size\b', re.I),
}


def _broadly_named_checks(text, claims):
    """The checks a text names, with the set words it uses for them: "revenue figures" names every revenue check,
    "financial" the revenue and funding checks, "traction" the customer count, "operating" customers and headcount.
    One reading for the validator and the wording pass: the validator called [C4, C5, C6] stray on "any checked
    financial figure [C2, C4, C5, C6]" that the wording pass kept, and the fallback left only [C2] (replay of fixture
    order 997863e9 from its initial draft)."""
    bare = _REF.sub('', text)
    named = _named_checks(text, claims)
    by_category = lambda *cats: {c.ref for c in claims if c.category in cats}
    if re.search(r'\brevenues?\b|\bMRR\b|\bARR\b', bare, re.I):
        named |= by_category('revenue')
    if re.search(r'\bfinancials?\b', bare, re.I):
        named |= by_category('revenue', 'funding_raised')
    if re.search(r'\btraction\b', bare, re.I):
        named |= by_category('customers')
    if re.search(r'\boperat(?:ing|ional)\b', bare, re.I):
        named |= by_category('customers', 'employees')
    return named


def _named_checks(sentence, claims):
    """The checked claims a sentence names by reference or by topic ("customer count", "MRR", "the seed round")."""
    refs = set(_all_refs(sentence))
    bare = _REF.sub('', sentence)
    named = set()
    for c in claims:
        if c.ref in refs:
            named.add(c.ref)
        elif c.category == 'revenue':
            label = _check_label(c).split(' of ')[0].split(' (')[0]
            pattern = (r'\bMRR\b|monthly\s+recurring' if label == 'MRR' else
                       r'\bARR\b|annual\s+recurring' if label == 'ARR' else r'\brevenues?\b')
            if re.search(pattern, bare, re.I):
                named.add(c.ref)
        elif c.category in _CHECK_TOPICS and _CHECK_TOPICS[c.category].search(bare):
            named.add(c.ref)
    return named


def check_summary(text, items):
    """A tally of the checks the model wrote, replaced by the recorded check results: the count, each checked
    claim with its reference, and what the checks established. Deck-reported figures that were not checked are
    not counted. Text that makes no tally is left as written."""
    claims = [i for i in items if i.kind == 'claim']
    if not claims or not isinstance(text, str):
        return text
    sentences = [s for s in re.split(r'(?<=[.!?])\s+(?=[A-Z])', text.strip()) if s]
    # A quantified summary of two or more checks by reference is a tally too: "every material claim submitted
    # for verification ... [C1, C2, C3, C4, C5]" when six ran (fixture order 7e186f22). A finding about named
    # claims ("an inconsistency between [C2, C3]") is not.
    claim_refs = {c.ref for c in claims}
    # "every material financial and operating claim in the deck [C1]..[C6]" when seven ran (fixture order
    # 4cc60a08) is a whole-report summary too; a subset that says what it is ("two of the seven checked claims
    # [C2, C3]") is kept as written.
    n = len(claims)
    # Harborline's "every material figure in the deck — customer count, MRR, fiscal 2025 revenue, and the seed round —
    # was checked" named four of six checks with no reference at all (fixture order 448e84ec).
    tallies = [k for k, s in enumerate(sentences)
               if (_TALLY.search(s) or (_QUANTIFIED_CLAIMS.search(s) and len(_named_checks(s, claims)) >= 2))
               and not _valid_subset(s, claim_refs, n)]
    if not tallies:
        return text
    listed = ', '.join(_check_label(c) for c in claims)
    tally = [f'Zelda checked {_count_word(n)} claim{"s" if n != 1 else ""} from the deck against public sources: '
             f'{listed}.']
    verified = [c.ref for c in claims if c.status == 'VERIFIED']
    contradicted = [c.ref for c in claims if c.status == 'CONTRADICTED']
    unreachable = [c.ref for c in claims if check_outcome(c) == 'source_unavailable']
    if not verified and not contradicted and len(unreachable) == n:
        tally.append('None could be confirmed or contradicted: the public source could not be reached when '
                     f'{"they were" if n != 1 else "it was"} checked.')
    elif not verified and not contradicted and unreachable:
        tally.append(f'None was independently corroborated. {_count_word(len(unreachable)).capitalize()} could not '
                     f'be concluded because the public source could not be reached [{", ".join(unreachable)}]; '
                     f'for the other {_count_word(n - len(unreachable))}, no external evidence was found.')
    elif not verified and not contradicted:
        tally.append('None was independently corroborated in the sources reviewed.')
    else:
        if verified:
            tally.append(f'{_count_word(len(verified)).capitalize()} of {_count_word(n)} '
                         f'{"was" if len(verified) == 1 else "were"} corroborated by a public source '
                         f'[{", ".join(verified)}].')
        if contradicted:
            tally.append(f'{_count_word(len(contradicted)).capitalize()} conflicted with a public source '
                         f'[{", ".join(contradicted)}].')
        if unreachable:
            tally.append(f'{_count_word(len(unreachable)).capitalize()} could not be concluded because the public '
                         f'source could not be reached [{", ".join(unreachable)}].')
        rest = n - len(verified) - len(contradicted) - len(unreachable)
        if rest:
            tally.append(f'{_count_word(rest).capitalize()} could not be confirmed either way.')
    tally.append('Figures the deck reports without a check are not part of this count.')
    # Run again on its own output, the summary is not repeated.
    generated = set(tally) | {s for t in tally for s in re.split(r'(?<=[.!?])\s+(?=[A-Z])', t)}
    before = [s for k, s in enumerate(sentences) if k < tallies[0] and k not in tallies and s not in generated]
    after = [s for k, s in enumerate(sentences) if k > tallies[0] and k not in tallies and s not in generated]
    return ' '.join(before + tally + after)


def expand_ref_ranges(text):
    """"[C1–C6]" as "[C1, C2, C3, C4, C5, C6]", so each counted claim carries its own reference."""
    if not isinstance(text, str):
        return text

    def group(m):
        def one(r):
            a, b = int(r.group(2)), int(r.group(3))
            return ', '.join(f'{r.group(1)}{k}' for k in range(a, b + 1)) if 0 < b - a <= 30 else r.group(0)
        return '[' + re.sub(r'\b([CS])(\d+)\s*[–—-]\s*\1?(\d+)\b', one, m.group(1)) + ']'
    text = re.sub(r'\[([^\]]*)\]', group, text)
    # "[C1][C2][C4]" is the list "[C1, C2, C4]": checks are counted and named the same whichever way they are written
    # (fixture order 52478ad9). Source references keep their form, and so does a spaced pair ("[C6] [C5]") the basis
    # clarification writes in its own order (tests_output_fidelity).
    return re.sub(r'\[C\d+(?:,\s*C\d+)*\](?:\[C\d+(?:,\s*C\d+)*\])+',
                  lambda m: '[' + ', '.join(re.findall(r'C\d+', m.group(0))) + ']', text)


# "did not disclose risks, competitive threats, or regulatory considerations" beside a deck that
# allocates 15% of the raise to compliance (QA order d258e750, slide 10).
_REGULATORY = (r'(?:regulatory|compliance)\s+(?:considerations?|risks?|matters?|obligations?|exposures?|issues?|'
               r'requirements?|discussions?|landscape)\b')
_ABSENCE = re.compile(r'\b(?:no|not|without|absent|omits?|lacks?)\b', re.I)


_MODIFIER_ONLY = re.compile(r'(?:\b(?:or|and|,)\s+|^)(?:[a-z]+(?:al|ic|ive|ial|ory|ary|ous)|business|market|legal|tax|'
                            r'technical|product|people|team)\s*$', re.I)


def qualify_compliance_absence(text, items):
    """A sentence calling regulatory or compliance matters undisclosed, narrowed to what the deck lacks
    when an item mentions compliance."""
    if not isinstance(text, str):
        return text
    mentions = [i for i in items if re.search(r'\bcomplian|\bregulat', i.statement or '', re.I)]
    if not mentions:
        return text
    ref = mentions[0].ref
    pct = re.search(r'(\d+(?:\.\d+)?%)\s+(?:to\s+)?compliance', mentions[0].statement)
    note = (f'The only compliance reference in the deck is a {pct.group(1)} use-of-funds allocation to '
            f'compliance [{ref}].' if pct else f'The deck mentions compliance only in "{mentions[0].statement}" [{ref}].')
    out = []
    for line in text.split('\n'):
        sentences = re.split(r'(?<=[.!])\s+(?=[A-Z])', line)
        cited = f'[{ref}' in line or f', {ref}' in line or 'only compliance reference' in line
        for k, s in enumerate(sentences):
            if cited or '?' in s:
                break
            m = re.search(r',?\s+(?:or|and)\s+' + _REGULATORY, s, re.I)
            if not m or not _ABSENCE.search(s[:m.start()]):
                # "does not disclose any competitive landscape, regulatory exposure, or ...": keep the
                # wording, say what the deck does have.
                hit = re.search(r'\b(?:regulat\w*|complian\w*)', s, re.I)
                if hit and _ABSENCE.search(s):
                    sentences[k] = s + ' ' + note
                    break
                continue
            before = s[:m.start()]
            comma = before.rfind(', ')
            if comma >= 0 and len(before) - comma < 40 and not re.search(r'[;:]', before[comma:]):
                before = before[:comma] + ' or ' + before[comma + 2:]
            # "business, operational, or regulatory risks" shares "risks": dropping the regulatory conjunct keeps
            # the noun (fixture order ed7ae99c: "view of business or operational — a gap").
            if _MODIFIER_ONLY.search(before):
                before = before + ' ' + m.group(0).split()[-1]
            sentences[k] = before + s[m.end():] + ' ' + note
            break
        out.append(' '.join(sentences))
    return '\n'.join(out)


# The MRR a deck's own count and price imply: "212 practices at $299 per practice per month would imply
# approximately $63,388 MRR" beside "$95,000 MRR" (QA order 182b9ed7; dropped by the model in fixture 27d3c1bc).
_MRR_ITEM = re.compile(r'\bMRR\b|monthly\s+recurring\s+revenue', re.I)
_MONEY_VALUE = re.compile(r'\$(\d[\d,]*(?:\.\d+)?)\s*(million|thousand|[MK]\b)?', re.I)
_MONTHLY_PRICE = re.compile(r'\$(\d[\d,]*(?:\.\d+)?)\s+per\s+([a-z][\w-]*)\s+per\s+month', re.I)
_PAYING_COUNT = re.compile(r'\b(\d[\d,]*)\s+((?:[a-z-]+\s+){0,2}?([a-z-]+?)s)\b(?=[^.]*\b(?:paid|paying|subscrib))|'
                           r'\b(\d[\d,]*)\s+paying\s+((?:[a-z-]+\s+){0,2}?([a-z-]+?)s)\b', re.I)
_STATED_AS_OF = re.compile(r'\bas\s+of\s+[A-Z][a-z]+\s+\d{1,2},\s+\d{4}')


def _money(text):
    m = _MONEY_VALUE.search(text or '')
    if not m:
        return None
    value = float(m.group(1).replace(',', ''))
    scale = (m.group(2) or '').lower()
    return value * (1e6 if scale in ('million', 'm') else 1e3 if scale in ('thousand', 'k') else 1)


_PRESUMES_RELATION = re.compile(
    r'\bimpl(?:y|ies|ied|ying)\b|\babove\b|\bbelow\b|\bexceed\w*|\bdifferen\w+|\bgap\b|\bdiscrepan\w+|\bshortfall\b|'
    r'\b(?:more|less|higher|lower|greater|fewer)\s+than\b|\bshort\s+of\b|\binconsisten\w*|\boverstat\w*|\bunderstat\w*|'
    r"\b(?:does|do)\s*(?:n['’]t|\s+not)\s+(?:match|reconcile|align|add\s+up)\b", re.I)


def _billing_established(items):
    """A record says what the MRR is made of, or that every paying unit is billed at the price."""
    return any((_MRR_ITEM.search(i.statement or '') and _MONTHLY_PRICE.search(i.statement or '')) or
               re.search(r'\b(?:all|every|each)\s+(?:\w+\s+){0,2}(?:practices?|customers?|accounts?|sites?)\b[^.]*'
                         r'\b(?:billed|pay|pays|charged)\b', i.statement or '', re.I)
               for i in items if i.kind == 'statement')


def ensure_mrr_reconciliation(text, items):
    """Questions for management that ask how stated MRR squares with the deck's own paying count times its
    monthly price, when they differ by more than a tenth and all three inputs are stated."""
    if not isinstance(text, str):
        return text
    mrr = next((i for i in items if i.kind == 'statement' and _MRR_ITEM.search(i.statement or '')
                and _money(i.statement)), None)
    price = next(((i, m) for i in items if i.kind == 'statement'
                  for m in [_MONTHLY_PRICE.search(i.statement or '')] if m), None)
    if not mrr or not price:
        return text
    item, pm = price
    unit = pm.group(2).lower()
    count = None
    for i in items:
        if i.kind != 'statement':
            continue
        for m in _PAYING_COUNT.finditer(i.statement or ''):
            number, noun, singular = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
            if singular.lower() == unit:
                count = (i, int(number.replace(',', '')), noun)
                break
        if count:
            break
    if not count:
        return text
    stated = _money(mrr.statement)
    implied = round(count[1] * float(pm.group(1).replace(',', '')))
    if not stated or abs(implied - stated) / stated <= 0.1:
        return text
    # The deck does not say every paid practice is billed at the list price, or that nothing else is in the MRR
    # (fixture order 55c34f77): the question asks how the three figures relate; it computes no implied MRR and
    # presumes no difference. A question that computed one is replaced.
    if _billing_established(items):
        return text
    implied_figure = re.compile(rf'\${implied:,}'.replace(',', ',?') + r'(?!\d)')
    refs = {count[0].ref, mrr.ref, item.ref}
    # An existing question citing all three passes only if it presumes no relation: "imply an average monthly
    # revenue per practice above the stated subscription price" (fixture order e3cb954c) does.
    lines = [l for l in text.split('\n') if not implied_figure.search(l)
             and not (refs <= set(_all_refs(l)) and _PRESUMES_RELATION.search(_REF.sub('', l)))]
    if any(refs <= set(_all_refs(l)) for l in lines):
        return '\n'.join(lines)
    stated_text = _MONEY_VALUE.search(mrr.statement).group(0).strip()
    when = _STATED_AS_OF.search(mrr.statement)
    bullet = (re.search(r'^\s*([-•*])\s', text, re.M) or re.match(r'()', '')).group(1) or '-'
    question = (f'{bullet} The deck states {count[1]:,} {count[2]} [{count[0].ref}], MRR of {stated_text}'
                f'{" " + when.group(0) if when else ""} [{mrr.ref}] and a price of {pm.group(0)} [{item.ref}]. How do '
                f'the {count[1]:,} {count[2]}, the {pm.group(1) and "$" + pm.group(1)} monthly list price and the '
                f'reported MRR relate, including whether every {unit} is billed at that price and what else, if '
                f'anything, the MRR includes?')
    kept = '\n'.join(lines)
    return (kept.rstrip() + '\n' + question) if kept.strip() else question


_NUMBERED = re.compile(r'^(\s*)(\d+)([.)]\s)')

# An item marker inside a line, after the end of the previous item's last sentence: "… [S16]. 2. Burn rate …".
_INLINE_ITEM = re.compile(r'(?<=[.!?)\]"”])\s+(\d{1,2})\.\s+(?=["“A-Z])')


def split_inline_lists(text):
    """A numbered list written on one line ("1. A: … [S16]. 2. B: … 3. C: …") as one item per line, so that rules
    reading sentences keep each item's text under its own number (P16 Harborline a4fe4959, Brindle 50ec7b62). Only
    markers continuing the line's own count (2 after 1, 3 after 2) split; decimals, figures and lines already one
    item each are left as they are. QA flag ZELDA_IC_MEMO_EVIDENCE_RENDERER only (intelligence_pipeline)."""
    if not isinstance(text, str):
        return text
    out = []
    for line in text.split('\n'):
        start = _NUMBERED.match(line)
        if not start or not start.group(3).startswith('.'):
            out.append(line)
            continue
        expected, cuts = int(start.group(2)) + 1, []
        for m in _INLINE_ITEM.finditer(line):
            if int(m.group(1)) == expected:
                cuts.append(m)
                expected += 1
        at, indent = 0, start.group(1)
        for m in cuts:
            out.append((indent if at else '') + line[at:m.start()].rstrip())
            at = m.start(1)
        out.append((indent if at else '') + line[at:])
    return '\n'.join(out)


def renumber_lists(text):
    """Numbered lines counted 1, 2, 3 again after a removed item left "1, 2, 4, 5" (QA order 182b9ed7)."""
    if not isinstance(text, str):
        return text
    lines = text.split('\n')
    numbered = [i for i, line in enumerate(lines) if _NUMBERED.match(line)]
    if [int(_NUMBERED.match(lines[i]).group(2)) for i in numbered] == list(range(1, len(numbered) + 1)):
        return text
    for n, i in enumerate(numbered, 1):
        lines[i] = _NUMBERED.sub(lambda m: f'{m.group(1)}{n}{m.group(3)}', lines[i], count=1)
    return '\n'.join(lines)


def strip_process_wording(text):
    """The text without extraction commentary ("in the extracted evidence", "[gap]")."""
    if not isinstance(text, str):
        return text
    for pattern, new in _PROCESS_WORDING:
        def keep_case(m, new=new):
            out = new(m) if callable(new) else new
            # "The extracted evidence names ..." -> "The deck names ...", not "the deck".
            word = m.group(0).lstrip()
            title = len(word) > 1 and word[0].isupper() and word[1].islower()
            return out[:1].upper() + out[1:] if out and title else out
        text = pattern.sub(keep_case, text)
    return text


# "— that date has passed", "— September 2026 has passed", ", which has passed": a remark the
# model appended to dated figures (QA order 1f6cb11c). It adds nothing a reviewer can act on;
# a passed launch or other event is restated by the past_date rule instead.
_PASSED_REMARK = re.compile(
    r'\s*(?:[—–]|--|,)\s*(?:(?:that|the|this)\s+(?:date|period|month|year)|'
    r'(?:January|February|March|April|May|June|July|August|September|October|November|December|Q[1-4])?\s*\d{4}|'
    r'which)\s+has\s+(?:now\s+)?passed\b(?=\s*(?:[.;,\[)]|$))', re.I)


# "; whether that date has passed has not been verified": said of a goal for end of 2027 (QA order
# 49050205). Whether a date has passed is arithmetic, never something to verify.
_PASSED_UNVERIFIED = re.compile(
    r'\s*[;,—–]?\s*(?:and\s+)?whether\s+(?:that|the|this)\s+(?:date|deadline|period)\s+has\s+passed\s+'
    r'(?:has\s+not\s+been|is\s+not|was\s+not|cannot\s+be)\s+(?:verified|confirmed|known|determined)'
    r'(?=\s*(?:[.;,\[)]|$))', re.I)


def strip_passed_remarks(text):
    """The text without generic "that date has passed" remarks."""
    if not isinstance(text, str):
        return text
    return _PASSED_UNVERIFIED.sub('', _PASSED_REMARK.sub('', text))


# -- problems -------------------------------------------------------------------

@dataclass(frozen=True)
class Problem:
    kind: str          # past_date | forecast | later_funding | investment_case | unsupported_topic | citation | unknown_ref
    section: str
    sentence: str
    detail: str
    ref: str = ''      # citation: the item that holds the word; past_date: the item with the date
    word: str = ''

    def describe(self):
        return f'{self.section}: {self.detail} — "{self.sentence.strip()}"'


# Sections that are produced elsewhere and never checked here.
_SKIP = {'evidence_level', 'information_readiness'}


def _section_problems(key, text, items, passed, owners, refs_known, evidence_text, source_gaps=False):
    found = []
    by_ref = {item.ref: item for item in items}
    launch_passed = [p for p in passed if p.launch]
    previous = ''
    for sentence in _content_sentences(text):
        context_before, previous = previous, sentence
        asks = _asks(sentence)
        bare = _REF.sub('', sentence)
        # Dates: a passed date written as future, or a launch outcome asserted.
        for p in passed:
            if _measured_as_of(bare, p.written):
                continue
            if _FUTURE.search(' … '.join(_near(c, p.written) for c in _clauses(bare))):
                found.append(Problem('past_date', key, sentence,
                                     f'{p.written} is before the report date but is written as future or as an outcome',
                                     ref=p.ref, word=p.written))
                break
        else:
            if launch_passed and not asks and (_LAUNCH_OUTCOME.search(bare) or _asserts_launch(bare)):
                p = launch_passed[0]
                found.append(Problem('past_date', key, sentence,
                                     f'asserts the launch status although the stated launch date ({p.written}) has '
                                     f'passed and its outcome was not verified', ref=p.ref, word=p.written))
        # Roles: a person is a founder only where the item cited for them says so
        # (QA order 1f6cb11c called a CEO and a CTO "both co-founders").
        # A question or a stated gap ("founder names are not found", "Who are the
        # founders?") asserts no one's role and is left as written.
        m = _FOUNDER_WORD.search(bare) if not asks and not _ABSENCE.search(bare) else None
        if m and _names_a_person(bare, m, items) and not _founder_disclosed(sentence, items):
            found.append(Problem('role', key, sentence,
                                 f'"{m.group(0)}" is not a role any cited item states; give the role as stated '
                                 '(e.g. CEO, CTO)', word=m.group(0)))
        # Checking: only a claim item was checked against another source. A
        # statement with no claim behind it is deck-reported (QA order 1f6cb11c
        # put the 71% gross margin among figures "checked but could not be confirmed").
        # Clause by clause: "revenue was checked [C3]; gross margin is deck-reported [S8]" keeps them apart.
        # A lone dash joins clauses as a semicolon does (fixture order 92d3c8b4); a pair encloses an aside.
        checked_clauses = [c for c in _clauses(sentence)
                           if _CHECKED.search(_REF.sub('', c)) and not _NOT_CHECKED.search(_REF.sub('', c))
                           and not _proposed(c)]
        if checked_clauses and not asks:
            # "deck-reported gross margin of 64% [S10]" names its own basis beside a checked claim.
            labelled = {r for c in checked_clauses for seg, refs, _ in _segments(c)
                        if _DECK_LABEL.search(re.split(r',\s|\band\b|—', seg)[-1] if seg else '')
                        for r in refs}
            unchecked = [r for c in checked_clauses for r in _unchecked_refs(c, items) if r not in labelled]
            if unchecked:
                found.append(Problem('checked', key, sentence,
                                     f'says figures were checked but [{", ".join(unchecked)}] was never checked against '
                                     'another source; call it deck-reported and keep it apart from checked claims',
                                     ref=unchecked[0]))
        # A denial that a record contradicts: "revenue of $560,000 [S4] was not checked" beside check [C4].
        if not asks and not any(p.kind == 'checked' and p.sentence == sentence for p in found):
            for clause in _clauses(sentence):
                denied = _denied_but_checked(clause, items)
                if denied:
                    found.append(Problem('checked', key, sentence,
                                         f'says [{", ".join(denied)}] was not checked, but a check record covers it; '
                                         'state the check and its outcome', ref=denied[0]))
                    break
        # A metric no claim states may not sit beside check wording, whatever refs
        # the sentence cites.
        if not asks and not any(p.kind == 'checked' and p.sentence == sentence for p in found):
            for clause in _clauses(bare):
                if _CHECKED.search(clause) and not _NOT_CHECKED.search(clause) and not _proposed(clause):
                    # A figure labelled deck-reported in its own phrase is not called checked, and a list
                    # that takes its own gap predicate is not governed by the check word before it.
                    topics = _unchecked_topics(_check_scope(clause), items)
                    if topics:
                        found.append(Problem('checked', key, sentence,
                                             f'calls {", ".join(topics)} checked, but no check was run for '
                                             f'{"it" if len(topics) == 1 else "them"}; call it deck-reported'))
                        break
            # A gap the deck does not have: "Customer count: Not disclosed" beside
            # "212 dental practices on paid plans" (QA order 83dc3b10).
            for topic, owner in _false_gaps(bare, items, source_gaps):
                if _stated_beside(topic, owner, sentence, items):
                    continue
                found.append(Problem('false_gap', key, sentence,
                                     f'says {topic} is not disclosed, but [{owner}] states it', ref=owner, word=topic))
        # Gross bookings are what customers spent, never the company's revenue or sales (QA deck Brindle Bay,
        # slide 4: "$2.4 million in Q3 2026" beside net revenue of $410,000 for the same quarter).
        if not asks:
            for item in items:
                if item.category != 'Bookings':
                    continue
                fig = _MONEY_FIGURE.search(item.statement or '')
                digits = re.sub(r'[^\d.]', '', fig.group(0)) if fig else ''
                for m in re.finditer(rf'[$€£]\s?{re.escape(digits)}(?![\d])', bare) if digits else ():
                    clause = _clause_of(bare, m.start())
                    if re.search(r'\b(?:revenue|sales|income)\b', clause, re.I) and not re.search(
                            r'\bbookings\b|\bGMV\b', clause, re.I):
                        found.append(Problem('conclusion', key, sentence,
                                             f'calls {m.group(0)} revenue, but [{item.ref}] states it as gross bookings; '
                                             'keep bookings and revenue apart', ref=item.ref, word=m.group(0)))
                        break
        # "undated" said of figures whose items carry their date ("as of June 30, 2026", "in H1 2026").
        if _UNDATED.search(bare):
            dated = [r for r in _cited_refs(sentence)
                     if any(i.ref == r and _ITEM_DATE.search(i.statement or '') for i in items)]
            if dated:
                found.append(Problem('undated', key, sentence,
                                     f'calls [{", ".join(dated)}] undated, but the deck dates it', ref=dated[0]))
        m = _UNIT_ECONOMICS.search(bare)
        if (m and not asks and not _ESTABLISHES_UNIT_ECONOMICS.search(evidence_text)
                and not re.search(r'\bwhether\b', _clause_of(bare, m.start()), re.I)):
            found.append(Problem('conclusion', key, sentence,
                                 f'concludes "{m.group(0)}", which no item establishes; ask it as a question instead',
                                 word=m.group(0)))
        # Growth between a run rate and a period's revenue that the guard cannot trim away.
        if not asks and _mixed_bases(sentence, items):
            g = _asserted_growth(_REF.sub('', _trim_growth(sentence, items)))
            if g:
                found.append(Problem('conclusion', key, sentence,
                                     f'reads "{g.group(0)}" off a run rate and a period\'s revenue, which measure '
                                     'different things; state each figure with its own basis instead',
                                     word=g.group(0)))
        m = _JARGON.search(bare)
        if m:
            found.append(Problem('jargon', key, sentence,
                                 f'uses internal wording ("{m.group(0)}"); say what the deck states instead'))
        m = _PATENT_GRANTED.search(bare)
        if (m and re.search(r'\bpending\b', evidence_text, re.I) and not re.search(r'\bpending\b', bare, re.I)
                and not re.search(r'\b(?:whether|if|evidence\s+that|until|once)\b', bare, re.I)
                and not _ABSENCE.search(_clause_around(bare, m.group(0).lower()))):
            found.append(Problem('pending', key, sentence,
                                 f'writes the patent as granted ("{m.group(0)}"); the deck says pending'))
        for ref, group_text in _stray_refs(sentence, items, context_before):
            found.append(Problem('stray_ref', key, sentence,
                                 f'cites [{ref}], which states nothing this text says', ref=ref, word=group_text))
        m = _FORECAST.search(bare) if not asks else None
        if m:
            found.append(Problem('forecast', key, sentence, f'forecast not in the evidence ("{m.group(0)}")'))
        # A question may ask whether a raise is planned; it may not presuppose one.
        m = (_PRESUPPOSED_RAISE if asks else _LATER_FUNDING).search(bare)
        if m and not _LATER_DENIED.search(bare):
            found.append(Problem('later_funding', key, sentence,
                                 f'assumes a later raise the evidence does not mention ("{m.group(0)}"); ask instead '
                                 'what milestones the current raise is intended to fund', word=m.group(0)))
        m = _INVESTMENT_CASE.search(bare)
        if m:
            found.append(Problem('investment_case', key, sentence, f'judgment about investing ("{m.group(0)}")'))
        for topic, pattern in TOPICS.items():
            m = pattern.search(bare)
            if m and not pattern.search(evidence_text):
                found.append(Problem('unsupported_topic', key, sentence,
                                     f'raises {topic} ("{m.group(0)}"), which no evidence item mentions'))
        # Citations: every ref exists, and a word only one item holds is cited to that item.
        cited_in_sentence = {r for _, refs, _ in _segments(sentence) for r in refs}
        for segment, refs, _ in _segments(sentence):
            for r in refs:
                if r not in refs_known:
                    found.append(Problem('unknown_ref', key, sentence, f'[{r}] is not an evidence item', ref=r))
            # "Missing: Independent confirmation of ARR, revenue, and net revenue retention figures; ...; and evidence
            # that the 71% gross margin [S12] is sustainable" (fixture order c4b8a5fa): the group closes its own
            # ;-clause, and an earlier uncited clause is not cited to it.
            segment = segment.rsplit(';', 1)[-1]
            for word in sorted(_words(segment)):
                if _ABSENCE.search(_clause_around(segment, word)):
                    continue
                owner = owners.get(word)
                # One shared word does not make an item the source: "Independent confirmation" is
                # not slide 2's "Independent dental practices" (QA 8728873d added [S18] that way).
                if (owner and owner not in refs and owner not in cited_in_sentence
                        and owner in by_ref and _strong(_support(by_ref[owner], segment))):
                    found.append(Problem('citation', key, sentence,
                                         f'"{word}" is cited to [{", ".join(refs)}] but only [{owner}] states it',
                                         ref=owner, word=word))
    return found


def problems(sections, items, report_date, source_gaps=False):
    """Every synthesis problem in the generated sections, in section order. `source_gaps` (QA flag): a missing source
    for a figure is not read as a missing figure."""
    passed = passed_dates(items, report_date)
    owners = distinctive_words(items)
    refs_known = {item.ref for item in items}
    evidence_text = ' '.join(item.statement for item in items)
    out = []
    for key, text in sections.items():
        if key in _SKIP or not isinstance(text, str) or not text.strip():
            continue
        # "[C1–C6]" is read as the six references it names (fixture order 52478ad9).
        text = expand_ref_ranges(text)
        out.extend(_section_problems(key, text, items, passed, owners, refs_known, evidence_text, source_gaps))
    return out


def repair_instructions(found, report_date):
    lines = [f'The report date is {report_date.isoformat()}. Your draft broke these rules; fix each one and '
             'change nothing else:']
    lines += [f'- {p.describe()}' for p in found]
    return '\n'.join(lines)


# -- deterministic fallback ---------------------------------------------------------

def _date_sentence(p, item_statement, report_date, asks):
    if asks:
        return (f'The deck states a date of {p.word} [{p.ref}]: what happened on or since that date, '
                f'and what is live today?')
    return (f'The deck states: "{item_statement}" [{p.ref}]. This report was generated on '
            f'{report_date.isoformat()}, after {p.word}; whether this took place has not been verified.')


def apply_fallbacks(sections, items, report_date, source_gaps=False):
    """
    Fix what `problems()` still finds, without the model. Returns (sections, changes).
    A citation gains the owning ref (an unknown ref is left for the report's
    evidence legend, which says it is not in the evidence set); a passed-date sentence is restated from the
    evidence; any other offending sentence is removed, and a list line left with
    nothing but its marker goes with it.
    """
    statements = {item.ref: item.statement for item in items}
    raise_ref = current_raise_ref(items)
    # Ranges are expanded first, so a fallback edits the text problems() read (fixture order 52478ad9).
    sections = {k: expand_ref_ranges(v) if isinstance(v, str) else v for k, v in sections.items()}
    by_section = {}
    for p in problems(sections, items, report_date, source_gaps):
        by_section.setdefault(p.section, []).append(p)
    out = dict(sections)
    changes = []
    for key, found in by_section.items():
        lines = []
        emitted = set()
        original = out[key].split('\n')
        for line in original:
            if not any(p.sentence in line for p in found):
                lines.append(line)          # an untouched line keeps its exact text
                continue
            parts = []
            had_content = kept_content = False
            for sentence, separator in _sentences(line):
                if not sentence.strip() or _MARKER_ONLY.match(sentence):
                    parts.append(sentence + separator)
                    continue
                had_content = True
                mine = [p for p in found if p.sentence == sentence]
                fixed = _fix_sentence(key, sentence, mine, statements, report_date, emitted, changes, raise_ref)
                if fixed is None:
                    continue
                kept_content = True
                parts.append(fixed + separator)
            if had_content and not kept_content:
                continue
            lines.append(''.join(parts).rstrip())
        if lines == original:
            continue
        new_text = re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()
        out[key] = new_text or "No statement in this section survived Zelda's evidence checks."
    return out, changes


def _fix_sentence(key, sentence, mine, statements, report_date, emitted, changes, raise_ref=''):
    """The sentence as it should read, or None to remove it."""
    if not mine:
        return sentence
    later = [p for p in mine if p.kind == 'later_funding']
    if later and len(later) == len(mine):
        return _milestone_sentence(key, sentence, later[0], raise_ref, emitted, changes)
    if any(p.kind == 'role' for p in mine):
        fixed_role = fix_roles(sentence)
        changes.append(('role', key, sentence.strip(), next(p.detail for p in mine if p.kind == 'role')))
        sentence = fixed_role
        mine = [p for p in mine if p.kind != 'role']
        if not mine:
            return sentence
    for p in [p for p in mine if p.kind == 'conclusion']:
        if p.word.lower() not in _REF.sub('', sentence).lower():
            continue                     # an earlier removal already took it
        shorter = _drop_clause(sentence, p.word)
        changes.append(('removed', key, sentence.strip(), p.detail))
        if shorter is None:
            return None
        sentence = shorter
    mine = [p for p in mine if p.kind != 'conclusion']
    if not mine:
        return sentence
    strays = [p for p in mine if p.kind == 'stray_ref']
    if strays:
        for p in strays:
            sentence = _drop_ref(sentence, p.ref, p.word)
            changes.append(('uncited', key, sentence.strip(), p.detail))
        mine = [p for p in mine if p.kind != 'stray_ref']
        if not mine:
            return sentence
    dropping = [p for p in mine if p.kind in ('forecast', 'later_funding', 'investment_case', 'unsupported_topic',
                                              'checked', 'false_gap', 'jargon', 'pending', 'undated')]
    if dropping:
        changes.append(('removed', key, sentence.strip(), dropping[0].detail))
        return None
    dated = [p for p in mine if p.kind == 'past_date']
    if dated and not any(_mentions(sentence, p.word) for p in dated):
        # Only a launch label ("a pre-launch platform"): drop the label, keep the sentence.
        stripped = re.sub(r' {2,}', ' ', _LAUNCH_LABEL.sub(' ', sentence))
        if not _LAUNCH_OUTCOME.search(_REF.sub('', stripped)):
            changes.append(('relabelled', key, sentence.strip(), dated[0].detail))
            mine = [p for p in mine if p.kind != 'past_date']
            sentence, dated = stripped, []
    if dated:
        p = dated[0]
        marker = _LIST_MARKER.match(sentence.lstrip())
        lead = sentence[:len(sentence) - len(sentence.lstrip())] + (marker.group(0) if marker else '')
        new = lead + _date_sentence(p, statements.get(p.ref, ''), report_date, _asks(sentence))
        if new.strip() in emitted:
            changes.append(('removed', key, sentence.strip(), 'repeats a restated passed date'))
            return None
        emitted.add(new.strip())
        changes.append(('restated', key, sentence.strip(), p.detail))
        return new
    fixed = sentence
    for p in mine:
        if p.kind == 'citation':
            fixed = _add_ref(fixed, p)
    if fixed != sentence:
        changes.append(('cited', key, sentence.strip(), '; '.join(p.detail for p in mine if p.kind == 'citation')))
    return fixed


def _add_ref(sentence, p):
    """Add the owning ref to the first citation group after the word."""
    position = sentence.lower().find(p.word)
    for group in _GROUP.finditer(sentence):
        if group.start() >= position:
            refs = [r.strip() for r in re.split(r'[,;]', group.group(1))]
            if p.ref in refs:
                return sentence
            refs.append(p.ref)
            refs.sort(key=lambda r: (r[0], int(r[1:])))
            return sentence[:group.start()] + f'[{", ".join(refs)}]' + sentence[group.end():]
    return sentence


def current_raise_ref(items):
    """The evidence item that states the amount being raised now, or ''."""
    from .memo_readiness import _CURRENT_RAISE, _MONEY
    for item in items:
        if (item.kind == 'statement' and item.category == 'Funding' and _CURRENT_RAISE.search(item.statement)
                and _MONEY.search(item.statement)):
            return item.ref
    return ''


# The clause holding the later-raise assumption: from the coordinator before it to the
# end of the sentence ("..., or that the $100,000 raise is sufficient to reach a
# subsequent funding milestone").
_CLAUSE_START = re.compile(r'(?:,\s*|\s+|;\s*)(?:or|and|but)\s+(?:that\s+|whether\s+)?|;\s*', re.I)


def question_only(stripped, label, marker, question):
    prefix = label.group(0) if label and not _asks(stripped) else (marker.group(0) if marker else '')
    return (prefix + question).strip()


def _milestone_sentence(key, sentence, p, raise_ref, emitted, changes):
    """Replace a later-raise assumption with the question about the current raise."""
    question = MILESTONE_QUESTION.format(cite=f' [{raise_ref}]' if raise_ref else '')
    stripped = sentence.strip()
    lead = sentence[:len(sentence) - len(sentence.lstrip())]
    marker = _LIST_MARKER.match(stripped)
    label = re.match(r'(?:[-•*·–]\s*)?(?:[A-Z][\w ]{0,30}:\s+)', stripped)
    at = stripped.lower().find(p.word.lower())
    starts = [m for m in _CLAUSE_START.finditer(stripped, 0, at)] if at > 0 else []
    if starts and len(_REF.sub('', stripped[:starts[-1].start()]).split()) >= 6:
        kept = stripped[:starts[-1].start()].rstrip(' ,;')
        new = f'{lead}{kept}. {question}'
    elif label and not _asks(stripped):
        new = f'{lead}{label.group(0)}{question}'
    else:
        new = lead + (marker.group(0) if marker else '') + question
    if question in emitted and new.strip() == question_only(stripped, label, marker, question):
        changes.append(('removed', key, stripped, 'repeats the milestone question'))
        return None
    emitted.add(question)
    changes.append(('asked', key, stripped, p.detail))
    return new


# ---------------------------------------------------------------------------------------------------------------
# Structural evidence rules (fixture orders d14670df Pallet, 10715b06 Harborline at 6fd7f35). Phrase-level guards
# kept meeting new wordings of the same inferences ("implying expansion beyond initial site deployments", "showing
# a named revenue trajectory", "which the deck presents as an indicator of expansion", "which describes the
# integration basis for reaching the existing installed base"), and "five checked claims" where six ran.

def check_outcome(claim):
    """What the recorded check established: corroborated, conflicting, source_unavailable or inconclusive."""
    if claim.status == 'VERIFIED':
        return 'corroborated'
    if claim.status == 'CONTRADICTED':
        return 'conflicting'
    if claim.reason == 'source_unavailable':
        return 'source_unavailable'
    return 'inconclusive'


_OUTCOME_PHRASE = {
    'corroborated': 'corroborated by a public source',
    'conflicting': 'conflicted with a public source',
    'source_unavailable': 'not concluded because the public source could not be reached',
    'inconclusive': 'no external evidence was found, so no conclusion could be drawn',
}


def _all_refs(text):
    refs = []
    for group in _GROUP.findall(expand_ref_ranges(text or '')):
        for r in re.split(r'\s*[,;]\s*', group):
            if r and r not in refs:
                refs.append(r)
    return refs


_BULLET_LINE = re.compile(r'^\s*(?:[-•*·–]|\d+[.)])\s+')


def render_supported_points(text, items, notes=()):
    """Supported Points rebuilt from the evidence records each bullet cites: the deck's own statement, quoted so
    its metric, period and qualifiers stay as stated, and for a checked claim the recorded result. What the model
    concluded from them is not carried over. Two figures on different measurement bases (notes) keep their
    clarification, and the one with no stated interval says so (ManyChat memo 99)."""
    if not isinstance(text, str) or not items:
        return text           # no evidence records to rebuild from
    from .basis_fidelity import basis_facts
    pairs = basis_facts(items, notes).pairs if notes else ()
    by_ref = {i.ref: i for i in items}
    lines = [ln for ln in text.split('\n') if ln.strip()]
    bullets = [ln for ln in lines if _BULLET_LINE.match(ln)] or [
        s for ln in lines for s in re.split(r'(?<=[.!?])\s+(?=[A-Z])', ln) if s.strip()]
    marker = next((m.group(1) for ln in lines for m in [re.match(r'\s*([-•*·–])\s', ln)] if m), '•')
    seen, out = set(), []
    for bullet in bullets:
        refs = [r for r in _all_refs(bullet) if r in by_ref and r not in seen]
        if not refs:
            continue
        seen.update(refs)
        stated = [by_ref[r] for r in refs if by_ref[r].kind != 'claim']
        checked = [by_ref[r] for r in refs if by_ref[r].kind == 'claim']
        parts = []
        # Who reports each figure stays with it ("Pitch Deck Hunt lists"), and so does a dated heading over it.
        runs = []
        for i in stated:
            speaker = f'{i.narrator} lists' if getattr(i, 'narrator', '') else 'The company states'
            quoted = f'“{(i.statement or "").strip().rstrip(".")}” [{i.ref}]'
            if any(i.ref in p.unspecified_members for p in pairs):
                quoted += ' (no interval stated)'
            if getattr(i, 'source_context', ''):
                quoted += f' under the heading “{i.source_context}”'
            if getattr(i, 'stated_source', ''):
                quoted += f' (source stated in the deck: “{i.stated_source}”)'
            if runs and runs[-1][0] == speaker:
                runs[-1][1].append(quoted)
            else:
                runs.append((speaker, [quoted]))
        parts.extend(f'{speaker} ' + '; '.join(quotes) + '.' for speaker, quotes in runs)
        for outcome in _OUTCOME_PHRASE:
            group = [_check_label(c) for c in checked if check_outcome(c) == outcome]
            if group:
                listed = ', '.join(group[:-1]) + ' and ' + group[-1] if len(group) > 1 else group[0]
                parts.append(f'Checked against public sources: {listed}; {_OUTCOME_PHRASE[outcome]}.')
        for p in pairs:
            if all(side & set(refs) for side in p.sides):
                parts.append(p.clarification + '.')
        out.append(f'{marker} ' + ' '.join(parts))
        if len(out) == 4:
            break
    return '\n'.join(out) if out else 'No point is supported by a cited evidence item.'


# An inference drawn in the memo's own voice from cited figures: a clause after a comma, or a copula before
# "consistent with" -- not "the only evidence of commercial activity is ..." (ManyChat memo 101).
_INFERENCE = re.compile(
    r'(?:,|\s+[—–])\s*(?:thereby\s+)?(?:'
    r'(?:showing|indicating|suggesting|reflecting|demonstrating|implying|signall?ing|evidencing|pointing\s+to)\b|'
    r'which\s+(?:(?:the\s+(?:company|deck)|it|they)\s+)?(?:shows|indicates|suggests|reflects|implies|demonstrates|describes|'
    r'defines|establishes|enables|positions|signals|points\s+to|(?:presents?|frames?|characteri[sz]es?|cites?|offers?|'
    r'uses?|positions?|describes?)\s+as)\b|'
    r'(?:(?:is|are|was|were|appears?|seems?)\s+)?(?:consistent\s+with|indicative\s+of|evidence\s+of)\b)|'
    r'\s+(?:is|are|was|were|appears?\s+to\s+be|seems?\s+to\s+be)\s+(?:consistent\s+with|indicative\s+of|evidence\s+of)\b',
    re.I)
_INFERENCE_END = re.compile(r'[.;](?=\s|$)|,\s*(?:but|while|whereas|though|although|yet)\b|\s+—\s+', re.I)
_INFERENCE_FILLER = frozenset('''
    which their there these those within basis terms based company deck states stated given being other about
    between across beyond existing would could should approach structure level current currently approximately
    roughly around their itself figure figures stated reported presents present against overall alongside where
    whether
'''.split())


def _stem(word):
    return word.lower()[:6]


def _computed(figure, numbers):
    """A figure that is the product or quotient of two cited figures, to within 1%."""
    for a in numbers:
        for b in numbers:
            for v in (a * b, a / b if b else None):
                if v and abs(v - figure) <= 0.01 * figure:
                    return True
    return False


# How customers are spread is a distribution: "23 sites across 11 customers [S6], implying multi-site customers are the
# norm" (fixture order 9e193988) reads one from two totals. Only a record that states a distribution supports it.
_DISTRIBUTION = re.compile(r'\b(?:the\s+norm|typical(?:ly)?|most\s+(?:of\s+(?:the|its)\s+)?(?:customers|accounts|clients|users|'
                           r'practices)|(?:a|the)\s+majority|on\s+average|average\s+(?:customer|account|client)|'
                           r'(?:each|every)\s+(?:customer|account|client)|multi-site\s+(?:customers|accounts|clients)|'
                           r'customers\s+(?:with|operating|running)\s+(?:multiple|several|more\s+than\s+one))\b', re.I)
_STATES_DISTRIBUTION = re.compile(r'\b(?:most|majority|average|typical|median|per\s+customer|each|every)\b|'
                                  r'\b\d+\s+of\s+(?:the\s+|our\s+)?\d+\b|\b\d+(?:\.\d+)?%\s+of\s+(?:customers|accounts|clients)|'
                                  r'\bmore\s+than\s+one\s+site|\bmultiple\s+sites', re.I)


def _conclusion_supported(conclusion, backing):
    evidence = ' '.join(i.statement or '' for i in backing)
    if _DISTRIBUTION.search(re.sub(r'\[[^\]]*\]', '', conclusion)) and not _STATES_DISTRIBUTION.search(evidence):
        return False
    stems = {_stem(w) for w in re.findall(r'[A-Za-z]{3,}', evidence)}
    words = [w for w in re.findall(r'[A-Za-z][A-Za-z-]{4,}', re.sub(r'\[[^\]]*\]', '', conclusion))
             if w.lower() not in _INFERENCE_FILLER]
    unstated = [w for w in words if _stem(w) not in stems and not all(_stem(p) in stems for p in w.split('-') if p)]
    numbers = [float(n.replace(',', '')) for n in re.findall(r'\d[\d,]*(?:\.\d+)?', evidence)]
    for n in re.findall(r'\d[\d,]*(?:\.\d+)?', re.sub(r'\[[^\]]*\]', '', conclusion)):
        value = float(n.replace(',', ''))
        if value not in numbers and not _computed(value, numbers):
            unstated.append(n)
    return len(unstated) < 2


_NOT_ASSERTED = re.compile(r'\b(?:evidence|confirmation|proof|data|explanation)\s+(?:that|of\s+whether)\b|\bwhether\b|'
                           r'\bif\b|^\s*Missing\b', re.I)


_BACK_TO_INFERENCE = re.compile(r'\b(?:that|this|the|such)\s+(?:expansion|growth|increase|upsell\w*|uplift|trend)\b'
                                r'(?:\s+(?P<head>(?!(?:is|are|was|were|has|have|had|remains?|of|in|from|to|by|for|and|or|'
                                r'among|across|between|itself|may|might|could|would|can|cannot|will|comes?|came)\b)[a-z]+))?',
                                re.I)
# "..., which the deck presents as reducing a barrier to adoption, though no customer acquisition cost data is provided
# to substantiate that claim" (fixture order 22f96ee4): "that claim" is the removed one, and the clause goes too.
_BACK_TO_CLAIM = re.compile(r'\b(?:that|this|the|such\s+an?)\s+(?:claim|assertion|framing|characteri[sz]ation|'
                            r'presentation|positioning|benefit|argument|premise)\b', re.I)


def _point_back(rest):
    """The clause with its reference to the removed inference turned to the stated figure: "the expansion source"
    is "the source of that figure", not "that figure source" (fixture order 22f96ee4)."""
    def to_figure(m):
        return f'the {m.group("head")} of that figure' if m.group('head') else 'that figure'
    return _BACK_TO_INFERENCE.sub(to_figure, rest, count=1)


_PRESUPPOSED_EXPANSION = re.compile(
    r'\b(?P<lead>(?:evidence|confirmation|proof|data|demonstration)\s+that|whether)\s+'
    r'(?P<premise>(?:the|a|an|this|that)\s+(?:[\w-]+\s+){0,3}?(?:expansion|growth|upsell\w*|uplift|land[- ]and[- ]expand)'
    r'(?:\s+(?:pattern|trend|motion|behaviou?r|dynamic))?)\s+(?:observed|seen|evident|demonstrated|shown|visible|'
    r'occurring|underway)\s+(?:in|among|across|at|within)\s+(?P<who>(?:the\s+|its\s+)?(?:existing|current)\s+'
    r'(?:customers|accounts|clients|practices|customer\s+base))\s+[^.;?!]*', re.I)
_RECORD_STATES_EXPANSION = re.compile(r'\b(?:expan\w+|upsell\w*|land[- ]and[- ]expand|add(?:s|ed|ing)?\b[^.;]{0,30}\b'
                               r'(?:sites?|locations?|seats?|offices?)|up\s+from)\b', re.I)


def _question_presupposed_expansion(text, items):
    """An expansion the text takes as observed, where no record states one, asked as an open question: 23 sites across
    11 customers [S6] is two totals, not a pattern of customers adding sites (fixture order 22f96ee4)."""
    if any(_RECORD_STATES_EXPANSION.search(i.statement or '') for i in items):
        return text

    def ask(m):
        premise = m.group('premise').lower()
        unit = next((u for u in ('site', 'location', 'seat', 'office') if u in premise), None)
        verb = f'add {unit}s' if unit else 'expand their use'
        who = re.sub(r'^(?:the|its)\s+', '', m.group('who'), flags=re.I)
        who = 'existing customers' if who.lower().endswith('customer base') else who
        lead = 'evidence of whether' if m.group('lead').lower() != 'whether' else 'whether'
        if m.group('lead')[:1].isupper():
            lead = lead[:1].upper() + lead[1:]
        return f'{lead} {who} {verb}, and under what conditions'
    return _PRESUPPOSED_EXPANSION.sub(ask, text)


# What drives growth, asserted where no record says (fixture order 3f15b454: "Growth appears to be driven by adding
# both new enterprise customers and additional warehouse sites per customer: the company states 11 paying customers
# across 23 warehouse sites [S6]"). Two totals do not say whether customers or sites at existing customers grew.
_GROWTH_DRIVER = re.compile(
    r'(?P<subject>(?:(?:the\s+company\'s|its|revenue|ARR|the)\s+)?(?:growth|expansion))\s+(?:(?:appears|seems|is\s+likely|is\s+expected)\s+'
    r'to\s+(?:be\s+)?|is\s+|has\s+been\s+|will\s+be\s+)?(?:(?:primarily|largely|mainly)\s+)?(?:driven|led|fu?ell?ed|powered)\s+(?:(?:primarily|largely|mainly)\s+)?by\s+'
    r'(?P<drivers>[^:;.]*)|(?P<subject2>(?:(?:revenue|ARR|the)\s+)?growth)\s+(?:appears\s+to\s+come|comes|is\s+coming|will\s+come|'
    r'is\s+expected\s+to\s+come)\s+(?:(?:primarily|largely|mainly)\s+)?from\s+(?P<drivers2>[^:;.]*)', re.I)
_RECORD_STATES_DRIVERS = re.compile(r'\b(?:driven\s+by|growth\s+(?:came|comes)\s+from|new\s+customers?\s+(?:added|won|signed)|'
                                    r'net\s+new)\b', re.I)
_UNIT_WORDS = ('site', 'location', 'seat', 'office', 'practice', 'store', 'facility', 'user')


def _driver_question(drivers):
    unit = next((u for u in _UNIT_WORDS if re.search(rf'\b{u}s?\b', drivers, re.I)), None)
    more = f'additional {unit}s at existing customers' if unit else 'more use by existing customers'
    return f'The deck does not state whether growth comes from new customers, {more}, or both.'


def _question_growth_drivers(text, items):
    if any(_RECORD_STATES_DRIVERS.search(i.statement or '') or _RECORD_STATES_EXPANSION.search(i.statement or '')
           for i in items):
        return text
    statements = {i.ref: i.statement for i in items}

    def fix(sentence):
        m = _GROWTH_DRIVER.search(sentence)
        if not m:
            return sentence
        drivers = m.group('drivers') or m.group('drivers2') or ''
        question = _driver_question(drivers)
        lead, rest = sentence[:m.start()], sentence[m.end():]
        # A scenario label or list marker before the claim is kept ("Disclosed: Growth is driven by ...").
        opening = not re.sub(r'^\s*(?:[-•*]\s+|\d+\.\s+)?(?:(?:Disclosed|Missing|A\s+reviewer\s+could\s+ask):\s*)?', '', lead)
        if opening and rest.lstrip().startswith(':'):
            # "Growth appears to be driven by ...: the company states ..." keeps what follows the colon.
            after = rest.lstrip()[1:].strip()
            return lead + question + ' ' + after[:1].upper() + after[1:]
        aside = re.search(r',\s*(?:with|as)\s*$', lead)
        if aside:
            # "..., with growth driven by site additions." loses the clause; the question follows.
            return lead[:aside.start()] + rest.lstrip() + ' ' + question if rest.strip() not in ('', '.') else \
                lead[:aside.start()] + '. ' + question
        if opening:
            # The whole sentence is the driver claim: the question, and the cited records in their own words.
            refs = [r for r in _all_refs(drivers + rest) if r in statements]
            stated = ' '.join(f'The company states “{statements[r].strip().rstrip(".")}” [{r}].' for r in refs)
            return (lead + question + (' ' + stated if stated else '')).rstrip()
        return sentence
    return '\n'.join(' '.join(fix(x) for x in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line)) for line in text.split('\n'))


# "11 paying customers across 23 warehouse sites [S6], implying an average of approximately two sites per customer as
# stated in the deck, though the deck itself does not calculate or state that average" (fixture order 3f15b454): an
# average of two totals is arithmetic, labelled as such, and says nothing about a typical customer.
_READ_AVERAGE = re.compile(
    r',?\s*(?:implying|suggesting|indicating|which\s+implies|which\s+suggests|which\s+works\s+out\s+to|or|i\.e\.)\s+'
    r'(?:an?\s+)?average\s+of\s+(?:approximately\s+|about\s+|roughly\s+|around\s+|nearly\s+|just\s+over\s+)?[\w.]+\s+'
    r'(?P<x>(?:[\w-]+\s+)?(?P<xh>[a-z]+?)s?)\s+per\s+(?P<y>customer|account|client|practice|user)\b[^.;]*', re.I)


def _count_of(word, statement):
    m = re.search(rf'(\d[\d,]*)\s+(?:[\w-]+\s+){{0,2}}?{word}s?\b', statement or '', re.I)
    return float(m.group(1).replace(',', '')) if m else None


def _label_calculated_average(text, items):
    by_ref = {i.ref: i for i in items}

    def fix(m):
        lead = text[:m.start()]
        refs = [r for r in _all_refs(lead[-200:]) if r in by_ref]
        for r in reversed(refs):
            if _STATES_DISTRIBUTION.search(by_ref[r].statement or ''):
                return m.group(0)            # the record states how they are spread; the reading may stand
            x, y = _count_of(m.group('xh'), by_ref[r].statement), _count_of(m.group('y'), by_ref[r].statement)
            if x and y:
                unit = m.group('xh').lower()
                return (f' (calculated from the stated totals: about {x / y:.1f} {unit}s per {m.group("y").lower()}; '
                        f'the deck does not state how {unit}s are spread across {m.group("y").lower()}s)')
        return ''
    return _READ_AVERAGE.sub(fix, text)


_STATED_STOP = frozenset('that this with from have were they their them what which into than also states stated '
                         'company'.split())


def _states_clause(statement, text):
    """Whether a record states the clause: most of its content words are the clause's own. "We signed our first two
    school-district contracts in 2026." states "it signed its first two school-district contracts in 2026"."""
    words = {w for w in re.findall(r'[a-z0-9]{4,}', (statement or '').lower()) if w not in _STATED_STOP}
    lowered = text.lower()
    return len(words) >= 3 and sum(1 for w in words if re.search(rf'\b{w}', lowered)) >= 0.75 * len(words)


def strip_unsupported_inferences(text, items, keep_stated=False):
    """Inferences drawn from cited figures ("…[S6], implying expansion beyond initial site deployments") removed
    when the cited items do not state what they conclude: two or more of the conclusion's content words (or a
    figure that is not a cited one or arithmetic on them) appear in none of the items the sentence cites. The
    cited facts stay. With `keep_stated` (QA flag ZELDA_IC_MEMO_EVIDENCE_RENDERER) the clause's citation also stays
    when its record states the clause before the inference (P18 Brindle eda64d1b: "[S12]" on the two contracts)."""
    if not isinstance(text, str):
        return text
    text = _question_presupposed_expansion(text, items)
    text = _question_growth_drivers(text, items)
    text = _label_calculated_average(text, items)
    by_ref = {i.ref: i for i in items}

    def fix(sentence):
        backing = [by_ref[r] for r in _all_refs(sentence) if r in by_ref]
        if not backing:
            return sentence
        start = 0
        while True:
            m = _INFERENCE.search(sentence, start)
            if not m:
                return sentence
            end = _INFERENCE_END.search(sentence, m.end())
            stop = end.start() if end else len(sentence)
            nxt = _INFERENCE.search(sentence, m.end())
            if nxt and nxt.start() < stop:
                stop = nxt.start()
            # "..., 23 warehouse sites across 11 customers suggesting multi-site expansion [S6], and ARR of $840,000 ...
            # [S2]" (fixture order c4b8a5fa): the next item in the list is not part of the inference.
            listed = re.search(r'(?:\s*\[[^\]]*\])+(?=,\s+and\s+\S)', sentence[m.end():stop])
            if listed:
                stop = m.end() + listed.end()
            conclusion = sentence[m.end():stop]
            lead = sentence[:m.start()]
            if _NOT_ASSERTED.search(lead[max(lead.rfind(';'), lead.rfind(':') if not lead.lstrip().startswith(
                    ('Missing', 'Disclosed')) else -1) + 1:]):
                # What is missing or asked about is not an inference: "evidence that the net revenue retention
                # figure is consistent with expansion" (fixture order 2779021f, Missing).
                start = stop
                continue
            own = [by_ref[r] for r in _all_refs(conclusion) if r in by_ref]
            if _conclusion_supported(conclusion, backing + own):
                start = stop
                continue
            # The citations the clause ended on belong to the facts before it ("... 23 sites — implying
            # customers are adding sites [S2][S16][S6].", fixture order 4cc60a08) and stay.
            # So do those after a list item stated since the lead's last citation ("[S16], 23 warehouse sites across
            # 11 customers suggesting ... [S6], and ...", fixture order c4b8a5fa).
            # Only where the cited record states a figure of that item; "$560,000 [S4] for nine months, suggesting growth
            # beyond plan [S21]" does not move [S21] onto the revenue.
            lead_tail = re.split(r'\[[^\]]*\]', lead)[-1]
            kept = re.search(r'(?:\s*\[[^\]]*\])+\s*$', conclusion)
            if kept and _REF.search(lead) and not any(
                    set(_figure_tokens(by_ref[r].statement)) & set(_figure_tokens(lead_tail))
                    for r in _all_refs(kept.group(0)) if r in by_ref) and not (keep_stated and any(
                    _states_clause(by_ref[r].statement, lead_tail) for r in _all_refs(kept.group(0)) if r in by_ref)):
                kept = None
            # "[S16], which is consistent with expansion ..., but" (fixture order 9e193988): the relative
            # pronoun goes with its verb, or "which, but" is left.
            cut = m.start()
            rel = re.search(r',\s*(?:which|that)\s*$', lead, re.I)
            if rel:
                cut = rel.start()
            rest = sentence[stop:]
            # "..., but the driver of that expansion ..." no longer has an antecedent: the question about the
            # driver is its own sentence about the stated figure.
            back = re.match(r',\s*(?:but|while|whereas|though|although|yet)\s+(?P<rest>[^.;]*)', rest, re.I)
            if back and _BACK_TO_CLAIM.search(back.group('rest')):
                rest = rest[back.end():]
                back = None
            if back and _BACK_TO_INFERENCE.search(back.group('rest')):
                tail = _point_back(back.group('rest')) + rest[back.end():]
                sentence = (sentence[:cut] + (kept.group(0).rstrip() if kept else '')).rstrip() + '. ' + \
                    tail[:1].upper() + tail[1:]
                start = cut
                continue
            sentence = sentence[:cut] + (kept.group(0).rstrip() if kept else '') + rest
            start = cut

    out = '\n'.join(' '.join(fix(s) for s in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line))
                    for line in text.split('\n'))
    return re.sub(r'\s+([.,;])', r'\1', out)


# A count of the checks outside Zelda Advantage: "any of the five checked claims [C1, C2, C3, C4, C5]" when six ran.
_COUNT = '|'.join(_NUMBER_WORDS[1:]) + r'|\d+'
_CHECK_TALLY = re.compile(
    rf'(?P<lead>\b(?:all|any|none|each|every)\s+(?:of\s+)?(?:the\s+|these\s+)?|\bthe\s+)?(?P<n>\b(?:{_COUNT}))\s+'
    r'(?P<mid>(?:(?:checked|structured|external|public|deck|key|headline|financial|operational|reported|'
    r'deck-reported|material)\s+){0,3})(?P<noun>claims|checks)\b', re.I)
_NO_SOURCE_FOUND = re.compile(r'\bno\s+(?:independent|external|public)\s+(?:source|evidence)\s+'
                              r'(?:could\s+be|was|were|has\s+been)\s+found\b', re.I)
_UNREACHABLE = re.compile(r'\b(?:the\s+)?(?:public\s+)?sources?\s+(?:could\s+not\s+be\s+reached|(?:was|were)\s+unavailable)\b',
                          re.I)


def _number(word):
    word = word.lower()
    return _NUMBER_WORDS.index(word) if word in _NUMBER_WORDS else int(word) if word.isdigit() else None


_NOT_CHECKED_WORDING = re.compile(r'\bcould\s+(?:not\s+)?be\s+checked\s+against\s+(?:an?\s+)?(?:external|public|independent)\s+'
                                  r'sources?\b', re.I)
_CHECK_WORDS = re.compile(r'\bcheck|\bcorroborat|\bexternal\s+(?:source|evidence)|\bcould\s+be\s+concluded|'
                          r'\bconfirmed\b|\bverified\b', re.I)


def _clause_spans(sentence):
    """(start, end) of each clause, as `_clauses` splits it: at semicolons, and at a dash only when it is the only
    one in its part (a pair of dashes encloses an aside)."""
    spans, start = [], 0
    for part in sentence.split(';'):
        dashes = list(re.finditer(r'\s[—–]\s|—', part))
        if len(dashes) == 1:
            d = dashes[0]
            spans += [(start, start + d.start()), (start + d.end(), start + len(part))]
        else:
            spans.append((start, start + len(part)))
        start += len(part) + 1
    return spans


_GAP_WORDING = re.compile(r'\b(?:omit(?:s|ted)?|does\s+not\s+(?:include|disclose|state|provide)|not\s+(?:been\s+)?'
                          r'(?:disclosed|included|provided|stated)|absent|missing|lacks?|by\s+its\s+own\s+acknowledg\w*)\b',
                          re.I)


def _own_checks(sentence, start, end_of_match, claim_refs):
    """The checks a count at `start` belongs to: the first citation in its clause that cites a check. None when the
    clause cites a disclosure gap first ("the deck omits all three figures ... [S13]") or no check at all; a deck
    figure cited on the way ("the customer count ... [S6], ... [C1][C2][C4][C5][C6]") is passed over."""
    spans = _clause_spans(sentence)
    a, end = next(((a, b) for a, b in spans if a <= start < b), (0, len(sentence)))
    own, last = [], None
    for g in re.compile(r'(?:\[[^\]]*\]\s*)+').finditer(sentence, end_of_match):
        if g.start() >= end:
            break
        refs = _all_refs(g.group(0))
        if own:
            # A list goes on: "All three checked claims — 2025 net revenue [C2], Q3 2026 net revenue [C3], and 31
            # full-time employees [C1] — could not be confirmed" (fixture order 390ea2dd) counts all three. A verb
            # between the citations ends the list.
            between = _REF.sub('', sentence[last:g.start()])
            if not (set(refs) & set(claim_refs)) or _PREDICATE.search(between) or _CHECKED.search(between) \
                    or re.search(r'[;.]', between):
                break
            own += [r for r in refs if r in claim_refs and r not in own]
            last = g.end()
            continue
        if set(refs) & set(claim_refs):
            own, last = [r for r in refs if r in claim_refs], g.end()
            continue
        if _GAP_WORDING.search(sentence[a:g.start()]):
            return None
    return own or None


def _clause_at(sentence, at):
    """The clause of `sentence` that holds position `at`."""
    for a, b in _clause_spans(sentence):
        if a <= at < b:
            return sentence[a:b]
    return sentence


def _qualify_universal(sentence, claims):
    """"Every key financial and operational metric — ARR, ..., employee count ... — was checked [C1, C2, C4, C5, C6]"
    when seven ran (fixture order 2779021f): the universal is qualified with how many of the checks it covers, and
    a check it names by topic without its reference gets the reference."""
    m = _QUANTIFIED_CLAIMS.search(sentence)
    total = len(claims)
    if not m or not _CHECK_WORDS.search(sentence) or re.search(r'\bof\s+the\s+\w+\s+checked\b', sentence, re.I):
        return sentence
    # The count covers the statement the universal belongs to: its own clause, and the citation that closes it. A
    # later clause's check ("... [C1, C2, C4, C5]; the market size ... [S1, C6]", fixture order 9189f100) does not
    # change it, and a disclosure gap ("the deck omits all three figures ... [S13]", a665a73e) is not a check.
    clause = _clause_at(sentence, m.start())
    if not _CHECK_WORDS.search(clause):
        return sentence
    if _own_checks(sentence, m.start(), m.end(), {c.ref for c in claims}) is None:
        return sentence
    named = _named_checks(clause, claims)
    if len(named) < 2 or len(named) >= total:
        return sentence
    order = {c.ref: k for k, c in enumerate(claims)}
    with_checks = [g for g in re.finditer(r'(?:\[[^\]]*\]\s*)+', sentence) if set(_all_refs(g.group(0))) & set(order)]
    groups = [g for g in with_checks if len(set(_all_refs(g.group(0))) & set(order)) >= 2]
    # Each check cited beside its own claim ("Customer count [C2], revenue [C4, C5], ... [C1]") keeps its references
    # (fixture order 200a34c4 rewrote the revenue group to [C1, C2, C3, C4, C5]). Only a sentence that summarises
    # the checks in one trailing group gets the checks it names added there.
    if len(with_checks) == 1 and groups and not re.search(r'\w', sentence[groups[0].end():].split(';')[0]):
        g = groups[-1]
        own = _all_refs(g.group(0))
        refs = sorted(named | (set(own) & set(order)), key=order.get) + [r for r in own if r not in order]
        trail = re.search(r'\s*$', g.group(0)).group(0)
        sentence = f'{sentence[:g.start()]}[{", ".join(refs)}]{trail}{sentence[g.end():]}'
        m = _QUANTIFIED_CLAIMS.search(sentence)
    # "All checked claims (six of the seven checked claims)" (fixture order 1ea948ff) contradicts itself: a universal
    # about the checks themselves becomes the count; one scoped to topics ("All key financial figures") is qualified.
    if _ABOUT_THE_CHECKS.fullmatch(m.group(0)):
        count = f'{_count_word(len(named))} of the {_count_word(total)} checked claims'
        count = count[:1].upper() + count[1:] if m.group(0)[:1].isupper() else count
        rest = sentence[m.end():]
        if re.match(r'(?:every|each)\b', m.group(0), re.I):
            # "Every checked figure — ... — was examined" -> "Four of the six checked claims — ... — were examined"
            # Only the verb right after the subject (and any aside); "returned ... because the source was
            # unavailable" keeps its own verb (fixture order ed7ae99c).
            rest = re.sub(r'^(\s*(?:\([^)]*\)\s*|[—–][^—–]*[—–]\s*)?)(was|has|is)\b',
                          lambda v: v.group(1) + {'was': 'were', 'has': 'have', 'is': 'are'}[v.group(2)], rest, count=1)
        return f'{sentence[:m.start()]}{count}{rest}'
    qualifier = f' ({_count_word(len(named))} of the {_count_word(total)} checked claims)'
    # "any of the key figures checked—ARR, ..." (fixture order d01220fd): the count follows the participle that
    # belongs to the noun, not split it off.
    end = m.end()
    post = re.match(r'\s+(?:(?:that|which)\s+(?:were|was)\s+)?checked\b(?:\s+against\s+(?:public|external)\s+sources?)?',
                    sentence[end:], re.I)
    if post:
        end += post.end()
    return f'{sentence[:end]}{qualifier}{sentence[end:]}'


_CALLED_UNCHECKED = re.compile(
    r'\b(?:(?P<verb>is|are|was|were|remains?|stays?)\s+)?(?:unchecked|not\s+(?:been\s+)?checked|never\s+(?:been\s+)?checked)'
    r'(?:\s+(?:by|against|with)\s+(?:any\s+|an?\s+)?(?:external|public|independent)\s+(?:sources?|evidence))?', re.I)
_CHECKED_FOUND = {
    'inconclusive': 'checked against external sources; no external evidence was found',
    'source_unavailable': 'checked, but the public source could not be reached',
    'corroborated': 'checked and corroborated by a public source',
    'conflicting': 'checked and conflicted with a public source',
}


_UNCHECKED_NOUN = re.compile(r'\bunchecked(?:\s+(?:deck|company|self)[\s-]+(?:reported\s+)?)?(?:\s+[a-z-]+){0,2}?'
                             r'\s+(?:assertions?|claims?|figures?|statements?|numbers?|metrics?|representations?)\b', re.I)


def _render_unchecked(clause, outcomes):
    """"Revenue figures are unchecked by external sources [C2, C3]" when both checks ran and found no external
    evidence (fixture order aee050d0): the wording follows the recorded result. A clause citing no check keeps it."""
    cited = [r for r in _all_refs(clause) if r in outcomes]
    if not cited:
        return clause
    found = {outcomes[r] for r in cited}
    if len(found) != 1:
        clause = _UNCHECKED_NOUN.sub('unchecked', clause)
        return _CALLED_UNCHECKED.sub(lambda m: f'{"were" if len(cited) > 1 else "was"} checked against external '
                                               'sources', clause)
    result = _CHECKED_FOUND[found.pop()]
    # "unchecked" before a noun ("are unchecked deck assertions") takes the noun with it.
    clause = _UNCHECKED_NOUN.sub('unchecked', clause)

    def say(m):
        verb = (m.group('verb') or '').lower()
        tense = 'were' if verb in ('are', 'were', 'remain', 'stay') or (not verb and len(cited) > 1) else 'was'
        return f'{tense} {result}'
    return _CALLED_UNCHECKED.sub(say, clause)


_STATED_OUTCOME = {
    'inconclusive': re.compile(r'\bno\s+(?:external\s+)?evidence\b|\bnothing\s+could\s+be\s+concluded\b|'
                               r'\bno\s+conclusion\b|\binsufficient\s+evidence\b', re.I),
    'source_unavailable': re.compile(r'\bcould\s+not\s+be\s+reached\b|\bunreachable\b', re.I),
    'corroborated': re.compile(r'\b(?:was|were)\s+(?:independently\s+)?(?:corroborated|confirmed)\b', re.I),
    'conflicting': re.compile(r'\b(?:conflicted|contradicted)\s+(?:with|by)\b', re.I),
}


def _split_mixed_outcomes(sentence, claims, outcomes):
    """One outcome said of checks whose recorded results differ: each group of claims with its own result."""
    cited = [r for r in _all_refs(sentence) if r in outcomes]
    found = {outcomes[r] for r in cited}
    stated = {o for o, rx in _STATED_OUTCOME.items() if rx.search(_REF.sub('', sentence))}
    if len(found) < 2 or len(stated) != 1:
        return sentence
    by_ref = {c.ref: c for c in claims}
    lead = re.match(r'^\s*(?:[-•*·–]\s+|\d+[.)]\s+)?(?:(?:Disclosed|Missing):\s*)?', sentence).group(0)
    groups = []
    for outcome in ('corroborated', 'conflicting', 'source_unavailable', 'inconclusive'):
        refs = [r for r in cited if outcomes[r] == outcome]
        if refs:
            labels = ', '.join(f'{_check_label(by_ref[r])} [{r}]' for r in refs)
            groups.append(f'{labels}: {_OUTCOME_PHRASE[outcome]}')
    return f'{lead}Checked against public sources, with different results: {"; ".join(groups)}.'


def fix_check_tallies(text, items):
    """Counts of the checks rendered from the recorded results: a count of all of them says how many ran, a
    statement about some of them says "N of the M checked claims", and what the checks found follows the recorded
    reason (source unreachable is not "no evidence found", and the other way round)."""
    claims = [i for i in items if i.kind == 'claim']
    if not claims or not isinstance(text, str):
        return text
    total = len(claims)
    claim_refs = [c.ref for c in claims]
    outcomes = {c.ref: check_outcome(c) for c in claims}

    def fix(sentence):
        cited = [r for r in _all_refs(sentence) if r in outcomes]

        def tally(m):
            n = _number(m.group('n'))
            noun = m.group('noun').lower()
            # The checks this count belongs to: the citation closing its own clause, not one a later clause adds.
            spans = _clause_spans(m.string)
            a, end = next(((a, b) for a, b in spans if a <= m.start() < b), (0, len(m.string)))
            own = _own_checks(m.string, m.start(), m.end(), set(claim_refs))
            if own is None and re.search(r'\[[^\]]*\]', m.string[m.end():end]):
                return m.group(0)            # a disclosure gap or deck figures, not a count of checks
            cited = own or []
            if re.search(rf'\b(?:{_COUNT})\s+of\s*$|\(of\s*$', m.string[:m.start()], re.I):
                return m.group(0)     # already "two of the six checked claims"
            if n is None or (n == total and (not cited or set(cited) == set(claim_refs))):
                return m.group(0)
            if cited and set(cited) != set(claim_refs):
                k, of = _count_word(len(cited)), f'of the {_count_word(total)} checked {noun}'
                lead = (m.group('lead') or '').lower()
                if re.match(r'(?:any|none)\b', lead):
                    # "any of the five checked claims" -> "any of these five (of the six checked claims)"
                    phrase = f'{lead.split()[0]} of these {k} ({of})'
                else:
                    phrase = f'{k} {of}'
            elif cited or m.group('lead'):
                phrase = f'{m.group("lead") or ""}{_count_word(total)} {m.group("mid") or ""}{noun}'
            else:
                return m.group(0)
            return phrase[:1].upper() + phrase[1:] if m.group(0)[:1].isupper() else phrase
        if not (cited or re.search(r'\bcheck', sentence, re.I)):
            return sentence
        if not cited:
            # No check cited: "unchecked" stays, whatever else the sentence says about checks.
            return _qualify_universal(_CHECK_TALLY.sub(tally, sentence), claims)
        sentence = _CHECK_TALLY.sub(tally, sentence)
        sentence = _qualify_universal(sentence, claims)
        cited = [r for r in _all_refs(sentence) if r in outcomes]
        scope = [outcomes[r] for r in cited] or list(outcomes.values())
        if scope and all(o == 'source_unavailable' for o in scope):
            sentence = _NO_SOURCE_FOUND.sub('the public source could not be reached', sentence)
        elif scope and all(o == 'inconclusive' for o in scope):
            sentence = _UNREACHABLE.sub('no external evidence was found', sentence)
        if cited and scope:
            # "could not be checked against an external source" said of claims that were checked (fixture order
            # 4db774d0): what the check found, from the recorded reason.
            found = ('the public source could not be reached' if all(o == 'source_unavailable' for o in scope) else
                     'no external evidence was found' if all(o == 'inconclusive' for o in scope) else None)
            if found:
                sentence = _NOT_CHECKED_WORDING.sub(f'could be confirmed by an external source ({found})', sentence)
        if _CALLED_UNCHECKED.search(sentence):
            sentence = ''.join(_render_unchecked(part, outcomes) for part in re.split(r'(;\s*)', sentence))
        return _split_mixed_outcomes(sentence, claims, outcomes)

    return '\n'.join(' '.join(fix(s) for s in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line))
                     for line in text.split('\n'))


# A trailing window stays with its figure: "118% net revenue retention [S16]" where slide 4 states "Net revenue
# retention: 118% (trailing 12 months)" (fixture order bfb2a6e9). Read from the item's own statement.
_TRAILING = re.compile(r'\btrailing[\s-]+(\d+)[\s-]+months?\b|\bTTM\b|\bLTM\b', re.I)
_PERCENT = re.compile(r'(?<![\d.])\d+(?:\.\d+)?%')
_WINDOW_STATED = re.compile(r'\btrailing\b|\bTTM\b|\bLTM\b|\b\d+[\s-]+months?\b', re.I)
# The metric a figure names, so the window follows it: "118% NRR (trailing 12 months) figure".
_RATE_NOUN = (r'(?:\s+(?:net\s+(?:revenue|dollar)\s+retention|NRR|NDR|gross\s+(?:revenue\s+)?retention|retention|'
              r'(?:monthly\s+)?logo\s+churn|churn)(?:\s+rate)?)?')
_CLAUSE_BOUNDARY = re.compile(r'[,;:]|\[[^\]]*\]|(?<=[.!?])\s')


def keep_trailing_windows(text, items):
    """A percentage whose item states a trailing window keeps it wherever the memo repeats the figure without one.
    Only a figure exactly one item states is touched."""
    if not isinstance(text, str):
        return text
    holders = {}
    for i in items:
        for fig in set(_PERCENT.findall(i.statement or '')):
            holders.setdefault(fig, []).append(i)
    windows = {}
    for fig, its in holders.items():
        m = _TRAILING.search(its[0].statement or '') if len(its) == 1 else None
        if m and len(_PERCENT.findall(its[0].statement)) == 1:
            windows[fig] = (f'trailing {m.group(1)} months' if m.group(1) else m.group(0), its[0].ref)
    if not windows:
        return text
    for fig, (window, ref) in windows.items():
        # The memo's own wording of the window reads as a period: "118% over the trailing 12 months", not
        # "118% (trailing 12 months)" or "118% on a trailing 12 months" (fixture order 4cc60a08). A quotation of
        # the deck keeps the deck's words.
        def reword(m):
            if text[:m.start()].count('“') > text[:m.start()].count('”'):
                return m.group(0)
            if re.match(r'\s+(?:figure|number|metric|rate|value)\b', text[m.end():], re.I):
                return m.group(0)   # "the 1.4% churn (trailing 6 months) figure" reads as written
            return f'{m.group("fig")} over the {window}'
        text = re.sub(rf'(?P<fig>(?<![\d.]){re.escape(fig)}{_RATE_NOUN})\s*(?:\(\s*trailing[\s-]+\d+[\s-]+months?\s*\)|'
                      rf'(?:on|over|for|in|during)\s+(?:a|the)\s+trailing[\s-]+\d+[\s-]+months?(?:\s+basis)?(?!\s+period\b))', reword, text,
                      flags=re.I)
        for m in reversed(list(re.finditer(rf'(?<![\d.]){re.escape(fig)}{_RATE_NOUN}', text, re.I))):
            before = [b for b in _CLAUSE_BOUNDARY.finditer(text, 0, m.start())]
            start = before[-1].end() if before else 0
            after = _CLAUSE_BOUNDARY.search(text, m.end())
            stop = after.start() if after else len(text)
            if _WINDOW_STATED.search(text[start:stop]) or text[:m.start()].rstrip().endswith('“'):
                continue
            at = m.end()
            if after and after.group(0).startswith('[') and ref in after.group(0):
                at = len(text[:after.start()].rstrip())
            else:
                noun = re.match(r'\s+(?:figure|number|metric|rate)\b', text[at:], re.I)
                at += noun.end() if noun else 0
            text = f'{text[:at]} over the {window}{text[at:]}'
    return text


# A figure the memo states without a citation, which exactly one evidence record states: "the company states 11
# customers across 23 warehouse sites." in Business Model (fixture order 4cc60a08, slide 4). The record's
# reference is added; a figure two records state differently, or none states, is left alone.
_CITABLE_FIGURE = re.compile(r'(?<![\w.])(?:[$€£]\s?)?\d[\d,]*(?:\.\d+)?(?:\s*(?:%|million|billion|thousand|[MBK]\b))?')


# The day of a date is not a figure: "$840,000 as of September 30, 2026" states one amount (fixture order c4b8a5fa
# read "30" as the figure set against revenue).
_DAY_BEFORE = re.compile(rf'\b{_MONTH}\.?\s*$', re.I)
_DAY_AFTER = re.compile(rf'^(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b', re.I)


def _figure_tokens(text):
    out = []
    text = text or ''
    for m in _CITABLE_FIGURE.finditer(text):
        digits = re.sub(r'[^\d.]', '', m.group(0))
        if not digits or re.fullmatch(r'(?:19|20)\d\d', digits) or len(digits.replace('.', '')) < 2:
            continue
        if not re.match(r'[$€£]', m.group(0)) and re.fullmatch(r'\d{1,2},?', m.group(0).strip()) and (
                _DAY_BEFORE.search(text[:m.start()]) or _DAY_AFTER.match(text[m.end():])):
            continue
        out.append(digits)
    return out


# Only where the memo attributes the figure to the deck and gives no reference ("the company states ...").
_ATTRIBUTES = re.compile(r'\b(?:the\s+)?(?:company|deck|founders?|management)\s+(?:states?|reports?|lists?|says?|'
                         r'cites?|describes?|discloses?)\b|\baccording\s+to\s+the\s+deck\b', re.I)


def cite_stated_figures(text, items):
    """Each uncited sentence attributing figures to the deck that one evidence record (or one claim and its own
    statement) states gets that record's reference."""
    if not isinstance(text, str) or not items:
        return text
    records = [(i, set(_figure_tokens(i.statement))) for i in items if i.kind in ('claim', 'statement')]

    def fix(sentence):
        if _REF.search(sentence) or _asks(sentence) or not _ATTRIBUTES.search(sentence):
            return sentence
        figures = _figure_tokens(re.sub(r'“[^”]*”', '', sentence))
        if not figures:
            return sentence
        holders = [i for i, own in records if own and set(figures) <= own]
        texts = {' '.join((i.statement or '').split()).rstrip('.') for i in holders}
        if not holders or len(texts) != 1:
            return sentence
        ref = next((i.ref for i in holders if i.kind == 'statement'), holders[0].ref)
        m = re.search(r'([.!?])(\s*)$', sentence)
        return f'{sentence[:m.start()]} [{ref}]{sentence[m.start():]}' if m else f'{sentence} [{ref}]'

    return '\n'.join(' '.join(fix(s) for s in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line))
                     for line in text.split('\n'))


# A round's close date dates the round; it is not the as-of date of a balance or metric. The model relayed
# "dates_not_as_of" for "$750,000 pre-seed from angel investors, closed June 2024" as "The deck states that June 2024
# date but it is not stated as the as-of date for the amount" (fixture order d01220fd). A remark that sets a cited
# round's close date against an as-of or reporting date is rendered from the record instead.
_MONTH_DATE = (r'(?:January|February|March|April|May|June|July|August|September|October|November|December)'
               r'(?:\s+\d{1,2},)?\s+\d{4}|[HQ][1-4]\s+\d{4}|\d{4}')
_CLOSED_ON = re.compile(rf'\bclos(?:ed|ing)\s+(?:in\s+|on\s+)?(?P<date>{_MONTH_DATE})\b', re.I)
_ROUND_NAME = re.compile(r'\b(?P<name>pre-seed|seed|bridge|angel|Series\s+[A-Z]\d?)\b', re.I)
_AMOUNT = re.compile(r'[$€£]\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|[MBK]))?\b', re.I)
_AS_OF_REMARK = re.compile(r'\bas[- ]of\s+date\b|\breporting\s+date\b|\bas\s+of\s+which\b|\bthe\s+date\s+(?:of|for)\s+the\s+'
                           r'(?:amount|figure|balance)\b', re.I)


def _close_sentence(item):
    """'The deck states that the $750,000 pre-seed round closed in June 2024 [S7].' from a round's record, or None."""
    text = item.statement or ''
    closed, amount = _CLOSED_ON.search(text), _AMOUNT.search(text)
    if not closed or not amount:
        return None
    name = _ROUND_NAME.search(text[:closed.start()])
    label = f'{amount.group(0)} {name.group("name")} round' if name else f'{amount.group(0)} round'
    return f'The deck states that the {label} closed in {closed.group("date")} [{item.ref}].'


def render_close_dates(text, items):
    """Sentences setting a cited round's close date against an as-of date, replaced by the record's own sentence."""
    if not isinstance(text, str) or not items:
        return text
    rounds = {}
    for item in items:
        if item.kind in ('statement', 'claim') and (item.category or '').lower() in ('funding', 'funding_raised'):
            sentence = _close_sentence(item)
            if sentence:
                rounds[item.ref] = (item, _CLOSED_ON.search(item.statement).group('date'))
    if not rounds:
        return text
    # A claim and its statement share the wording; cite the deck's statement.
    by_text = {}
    for ref, (item, date) in rounds.items():
        key = ' '.join(item.statement.split())
        if key not in by_text or item.kind == 'statement':
            by_text[key] = (item, date)

    def owner(refs, context_refs, sentence):
        for item, date in by_text.values():
            twins = {r for r, (i, _) in rounds.items() if ' '.join(i.statement.split()) == ' '.join(item.statement.split())}
            if refs:
                if set(refs) <= twins and date in sentence:
                    return item
            elif twins & set(context_refs) and (date in sentence or re.search(r'\b(?:that|this|the\s+close)\s+date\b',
                                                                               sentence, re.I)):
                return item
        return None

    out = []
    for line in text.split('\n'):
        sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', line)
        kept = []
        for sentence in sentences:
            if _AS_OF_REMARK.search(sentence) and not _asks(sentence):
                item = owner(_all_refs(sentence), _all_refs(' '.join(kept)), sentence)
                if item is not None:
                    rendered = _close_sentence(item)
                    if rendered not in kept:
                        kept.append(rendered)
                    continue
            kept.append(sentence)
        out.append(' '.join(kept))
    return '\n'.join(out)


# "The 2.1% inventory loss rate and $180 average chargeback figure are deck-reported with no source cited [S17, S18]"
# where slide 2 gives the 2.1% figure's source as the company's own survey and the $180 figure none (fixture order
# 52478ad9). A blanket "no source" over cited records of which any has a stated source is rendered per figure from the
# records: the deck's attribution, and whether it is the company's own (which is not independent confirmation). "No
# third-party source" is a different statement and stays.
_NO_SOURCE = re.compile(
    r'\bno\s+(?:stated\s+|cited\s+|named\s+|identified\s+|disclosed\s+|given\s+)?sources?\b(?!\s+(?:of\s+)?(?:revenue|funding|'
    r'income|capital|cash))|\bunsourced\b|\bwithout\s+(?:a\s+|any\s+)?(?:stated\s+|cited\s+)?sources?\b|'
    r'\bsources?\s+(?:of|for)\b(?:[^.;]|\.(?=\d))*?\b(?:is|are|was|were)\s+not\s+(?:stated|cited|given|disclosed|found|provided|'
    r'identified)\b|\bnot\s+(?:sourced|attributed)\b', re.I)
_OWN_SOURCE = re.compile(r'\b(?:our|internal|in-house|proprietary|company|customer\s+data)\b', re.I)
_SOURCE_LEAD = re.compile(r'^\s*(?:\d+[.)]\s+|[-•*·–]\s+)?(?:(?:Disclosed|Missing):\s+|[A-Z][^:.;\[\]]{0,70}:\s+)?')


def _source_part(item, company_words):
    statement = (item.statement or '').strip().rstrip('.')
    source = item.stated_source
    if not source:
        return f'no source for “{statement}” [{item.ref}] was found in the statements extracted from the deck'
    own = _OWN_SOURCE.search(source) or any(re.search(rf'\b{re.escape(w)}\b', source, re.I) for w in company_words)
    kind = ('the company\'s own survey' if re.search(r'\bsurvey', source, re.I) else 'the company\'s own data') if own else ''
    tail = f', {kind}, which is not independent confirmation' if kind else '; that source was not checked'
    return f'the deck attributes “{statement}” [{item.ref}] to “{source}”{tail}'


# A source the deck gives one figure, claimed for several: "The mis-pick loss estimate of 2.1% and the $180-per-incident
# chargeback figure [S17, S18] both originate from the company's own survey" where slide 2's Source line sits under
# the 2.1% figure only (fixture order 997863e9: Risk 4, Open Concerns, Questions). The clause is rendered per figure.
_SOURCE_NOUN = re.compile(r'\b(?:survey|study|studies|report|research|poll|interviews?|census|dataset|panel)\b', re.I)
_SOURCE_CLAIM = re.compile(
    r'\b(?:originat\w*|deriv\w*|sourced|(?:come|comes|came)\s+from|drawn\s+from|based\s+on|according\s+to|'
    r'attributed\s+to|taken\s+from|from\s+(?:a|an|the|its|the\s+company\'s(?:\s+own)?)\s+(?:[\w-]+\s+){0,4}?'
    r'(?:survey|study|report|research|poll))\b', re.I)


def _spread_source(sentence, by_ref, company_words):
    clauses = re.split(r'(;\s+)', sentence)
    for k in range(0, len(clauses), 2):
        clause, asked = clauses[k], ''
        # "... [S17, S18] — are these derived from the company's own customer data or a third-party study?" asks. A
        # question's premise is a statement, though: "The mis-pick loss rate of 2.1% and $180 chargeback per incident
        # are sourced to a Pallet Ledger survey ... [S17, S18] — can the survey methodology ... be shared?" (fixture
        # order 1d217604, initial draft).
        if '?' in clause or _asks(clause):
            # "... survey of 40 operators—can the underlying data ... be provided?" (fixture order 3648aabe): the dash
            # need not be spaced. An en dash must be: "January–September" is a range.
            parts = re.split(r'(\s+[—–]\s+|\s*—\s*)', clause, maxsplit=1)
            if len(parts) < 3 or '?' in parts[0] or _asks(parts[0]):
                continue
            clause, asked = parts[0], ' — ' + parts[2]
        claim = _SOURCE_CLAIM.search(clause)
        # "... come from a Pallet Ledger-conducted survey of 40 operators and an unsourced claim, respectively" assigns
        # each figure its own source already (fixture order 2e86bcad).
        if not claim or re.search(r'\brespectively\b', clause, re.I):
            continue
        # The figures the source is claimed for: the citation closing the text it sits in ("... based on a Pallet
        # Ledger survey ... [S17], and that ... $180 per incident [S18]" gives it to [S17] only), the one before it
        # ("... [S17, S18] both originate from ..."), or every figure in the clause when it says "both"/"all".
        groups = list(_GROUP.finditer(clause))
        after = [g for g in groups if g.start() >= claim.end()]
        before = [g for g in groups if g.end() <= claim.start()]
        if re.search(r'\b(?:both|all|each|either|neither|these|the\s+two)\b', _REF.sub('', clause), re.I):
            target = groups
        else:
            target = after[:1] or before[-1:]
        target_refs = [r for g in target for r in _all_refs(g.group(0))]
        cited = [by_ref[r] for r in target_refs if r in by_ref and by_ref[r].kind == 'statement']
        if not cited or all(i.stated_source for i in cited):
            continue
        # A documented source is claimed ("survey", "research", "study"), and a figure it is claimed for states none:
        # "both originate from company-conducted or company-cited research [S17, S18]" gives the $180 chargeback
        # figure research slide 2 does not (fixture order 33c39b90). "Originate with the company" claims no source.
        if not _SOURCE_NOUN.search(_REF.sub('', clause)):
            continue
        if all(i.stated_source or _SOURCE_NOUN.search(i.statement or '') or
               re.search(r'\b(?:source|according\s+to)\b', i.statement or '', re.I) for i in cited):
            continue
        cited = [by_ref[r] for r in _all_refs(clause) if r in by_ref and by_ref[r].kind == 'statement']
        body = '; '.join(_source_part(i, company_words) for i in cited)
        end = re.search(r'[.!?]\s*$', clause)
        if k == 0:
            body = _SOURCE_LEAD.match(clause).group(0) + body[:1].upper() + body[1:]
        clauses[k] = body + (asked or (end.group(0) if end else ''))
    return ''.join(clauses)


# "... averaging $180 per incident [S18]. No source other than the company's own survey is cited for these figures."
# (fixture order 1d217604, initial draft): a source said of the figures the sentence before cites, where one of them
# states none.
_BACK_TO_FIGURES = re.compile(r'\b(?:these|those|both|the\s+two|either|neither)\s+(?:figures?|numbers|statistics|'
                              r'estimates|claims|data\s+points)\b', re.I)


def _source_of_previous(sentence, previous, by_ref, company_words):
    if _all_refs(sentence) or _asks(sentence) or not _SOURCE_NOUN.search(sentence) or not _BACK_TO_FIGURES.search(sentence):
        return sentence
    cited = [by_ref[r] for r in dict.fromkeys(_all_refs(previous)) if r in by_ref and by_ref[r].kind == 'statement']
    if not any(i.stated_source for i in cited) or all(i.stated_source for i in cited):
        return sentence
    lead = _SOURCE_LEAD.match(sentence).group(0)
    body = '; '.join(_source_part(i, company_words) for i in cited)
    return f'{lead}{body[:1].upper()}{body[1:]}.'


def attribute_stated_sources(text, items, company=''):
    """A "no source" sentence over records that state one, rendered per figure."""
    if not isinstance(text, str) or not any(getattr(i, 'stated_source', '') for i in items):
        return text
    by_ref = {i.ref: i for i in items}
    company_words = [w for w in re.findall(r'[A-Za-z]{4,}', company or '')
                     if w.lower() not in ('inc', 'corp', 'company', 'limited', 'holdings', 'group')]

    def fix(sentence):
        spread = _spread_source(sentence, by_ref, company_words)
        if spread != sentence or re.search(r'\b(?:deck\s+attributes|no\s+source\s+for)\s+“', sentence, re.I):
            return spread
        if not _NO_SOURCE.search(sentence) or _asks(sentence):
            return sentence
        cited = [by_ref[r] for r in _all_refs(sentence) if r in by_ref and by_ref[r].kind == 'statement']
        if not any(i.stated_source for i in cited):
            return sentence
        lead = _SOURCE_LEAD.match(sentence).group(0)
        body = '; '.join(_source_part(i, company_words) for i in cited)
        return f'{lead}{body[:1].upper()}{body[1:]}.'

    def fix_line(line):
        out, previous = [], ''
        for s in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line):
            fixed = _source_of_previous(s, previous, by_ref, company_words)
            out.append(fix(s) if fixed == s else fixed)
            previous = s
        return ' '.join(out)

    return '\n'.join(fix_line(line) for line in text.split('\n'))


# "Not disclosed" is a finding about the deck; it holds only where the deck says so itself or where every
# sentence of the deck was read into an evidence record. Brindle Bay's memo called the use of proceeds, pricing
# and the problem statement undisclosed when extraction had missed them (fixture order 0a7ffdfa). When coverage
# is incomplete the finding is narrowed to what was searched. A topic the deck declares withheld ("This deck
# does not include our current cash balance or monthly burn") keeps "not disclosed" with that record's reference.
_EXTRACTED = 'the statements extracted from the deck'
_ABSENT_PHRASES = (
    # Not "it is not stated as the as-of date for the amount" (fixture order d01220fd): "stated as" describes.
    (re.compile(r'\b(is|are|was|were)\s+not\s+(?:disclosed|stated|provided|given|included|presented|found)'
                r'(?:\s+(?:in|anywhere\s+in)\s+(?:the|this)\s+(?:pitch\s+)?deck)?(?!\s+in\s+the\s+statements\s+extracted)'
                r'(?!\s+as\b)',
                re.I),
     lambda m: f'{m.group(1)} not found in {_EXTRACTED}'),
    (re.compile(r'\bnot\s+(?:disclosed|stated|provided|found)\s+in\s+(?:the\s+|this\s+)?(?:pitch\s+)?deck\b', re.I),
     lambda m: f'{"N" if m.group(0)[0] == "N" else "n"}ot found in {_EXTRACTED}'),
    (re.compile(r'(?<=:\s)Not\s+disclosed\b'), lambda m: f'Not found in {_EXTRACTED}'),
    (re.compile(r'\b(?:the\s+company|it)\s+(?:has|have)\s+not\s+disclosed\s+([^.;]*?)(?:\s+in\s+the\s+(?:pitch\s+)?deck)?'
                r'(?=[.;]|$)', re.I),
     lambda m: f'{_EXTRACTED} do not include {re.sub(r"\bits\b", "the company" + chr(39) + "s", m.group(1))}'),
    (re.compile(r'(?<!from\s)\b(?:the|this)\s+deck\s+(?:does|do)\s+not\s+(?:disclose|state|provide|include|give)\b', re.I),
     lambda m: f'{"T" if m.group(0)[0] == "T" else "t"}he statements extracted from the deck do not include'),
    # "The deck contains no discussion of risks" and "No risk statement in the deck:" (fixture order 12f804c2).
    (re.compile(r'\b(?:the|this)\s+deck\s+(?:contains|includes|has|offers|gives|provides)\s+no\b', re.I),
     lambda m: f'{"T" if m.group(0)[0] == "T" else "t"}he statements extracted from the deck contain no'),
    (re.compile(r'(?<!from\s)\b(?:the|this)\s+deck\s+(?:does|do)\s+not\s+(contain|discuss|describe|address|mention|name)\b',
                re.I),
     lambda m: f'{"T" if m.group(0)[0] == "T" else "t"}he statements extracted from the deck do not {m.group(1).lower()}'),
    (re.compile(r'\b(is|are|was|were)\s+found\s+in\s+(?:the|this)\s+(?:pitch\s+)?deck\b', re.I),
     lambda m: f'{m.group(1)} found in {_EXTRACTED}'),
    (re.compile(r'\b(?:appears?|is\s+(?:given|provided|stated|disclosed)|(?:is|are)\s+present)\s+in\s+(?:the|this)\s+'
                r'(?:pitch\s+)?deck\b', re.I),
     lambda m: f'{"were" if re.match(r"(?:appear|are)\b", m.group(0), re.I) else "was"} found in {_EXTRACTED}'),
    # Last, so "No X appears in the deck" keeps its verb rule: "No risk statement in the deck:".
    (re.compile(r'\b([Nn]o\s+(?:[\w-]+\s+){1,4}?)in\s+(?:the|this)\s+(?:pitch\s+)?deck\b(?=\s*[:.,;])'),
     lambda m: f'{m.group(1)}in {_EXTRACTED}'),
)
_GAP_STOP = frozenset('this that deck does include included data current their with from these those monthly '
                      'disclose disclosed provide provided'.split())


def narrow_absences(text, items, complete):
    """Absence findings worded to what extraction establishes. Returns text unchanged when coverage is complete."""
    if complete or not isinstance(text, str):
        return text
    gaps = [i for i in items if i.kind == 'statement' and i.category == 'Disclosure gaps']
    others = ' '.join(i.statement or '' for i in items if i.category != 'Disclosure gaps').lower()
    gap_words = {i.ref: {w for w in re.findall(r'[a-z]{4,}', (i.statement or '').lower())
                         if w not in _GAP_STOP and w not in others} for i in gaps}

    def fix(sentence):
        cited = set(_all_refs(sentence))
        lowered = sentence.lower()
        declared = [ref for ref, words in gap_words.items()
                    if ref in cited or any(re.search(rf'\b{w}', lowered) for w in words)]
        if declared:
            if not cited & set(declared):
                m = re.search(r'([.!?])(\s*)$', sentence)
                tag = f' [{", ".join(declared)}]'
                return f'{sentence[:m.start()]}{tag}{sentence[m.start():]}' if m else sentence + tag
            return sentence
        for pattern, wording in _ABSENT_PHRASES:
            sentence = pattern.sub(wording, sentence)
        return sentence

    return '\n'.join(' '.join(fix(s) for s in re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line))
                     for line in text.split('\n'))


# A reading the scenario draws from its own disclosed figures: "if taken at face value, these figures imply a base
# from which scale is at least conceivable" (fixture order 4621d121). When the cited items do not state it (the
# rule strip_unsupported_inferences uses), it leaves the scenario and becomes a question for management.
_READING = re.compile(
    r'(?P<sep>;\s*|(?<=[.!?])\s+|^)(?P<clause>(?:(?:if\s+)?taken\s+(?:at\s+face\s+value|as\s+stated),\s*)?'
    r'(?:these|those|the|such)\s+(?:figures|metrics|numbers|facts|data|disclosures)'
    r'(?:,\s*(?:if\s+)?taken\s+(?:at\s+face\s+value|as\s+stated),)?\s+(?:would\s+)?'
    r'(?:imply|implies|suggest|suggests|indicate|indicates|show|shows|point\s+to|points\s+to|demonstrate|'
    r'demonstrates|describe|describes)\s+(?P<concl>[^.;]+))(?=[.;]|$)', re.I | re.M)
_HEDGE = re.compile(r'\b(?:at\s+least|potentially|possibly|arguably|plausibly)\s+', re.I)
SCENARIO_SECTIONS = ('upside_scenario', 'base_scenario', 'downside_scenario')


def reframe_unsupported_readings(sections, items):
    """Scenario readings the cited items do not state, moved to Questions for Management as what would establish
    them. Returns the sections, changed only where a reading moved."""
    by_ref = {i.ref: i for i in items}
    questions = []
    out = dict(sections)
    for key in SCENARIO_SECTIONS:
        text = out.get(key)
        if not isinstance(text, str):
            continue
        lines = text.split('\n')
        for n, line in enumerate(lines):
            sentences = re.split(r'(?<=[.!?])\s+', line)
            for k, sentence in enumerate(sentences):
                m = _READING.search(sentence)
                if not m:
                    continue
                refs = [r for r in _all_refs(sentence) if r in by_ref]
                if not refs or _conclusion_supported(m.group('concl'), [by_ref[r] for r in refs]):
                    continue
                kept = (sentence[:m.start()] + sentence[m.end():]).strip()
                if kept and not re.search(r'[.!?]$', kept):
                    kept += '.'
                if not re.sub(r'^(?:Disclosed|Missing):\s*', '', kept).strip(' .'):
                    kept = ''
                sentences[k] = kept
                conclusion = _HEDGE.sub('', m.group('concl')).strip()
                questions.append(f'What evidence beyond the deck\'s own figures [{", ".join(refs)}] would support '
                                 f'reading them as {conclusion}?')
            lines[n] = ' '.join(s for s in sentences if s)
        out[key] = '\n'.join(lines)
    if questions:
        current = out.get('questions_for_management') or ''
        bullet = (re.search(r'^\s*([-•*])\s', current, re.M) or re.match(r'()', '')).group(1) or '-'
        new = '\n'.join(f'{bullet} {q}' for q in questions if q not in current)
        out['questions_for_management'] = (current.rstrip() + '\n' + new) if current.strip() else new
    return out


# A difference between deck figures that the memo computes is a question, not a finding, unless the evidence is
# comparable. Brindle Bay's Zelda Advantage said the take rate implied by Q3 2026 bookings and net revenue "does not
# align with the stated 18% commission rate [S6]" (fixture order aee050d0): the bookings and net revenue may differ
# in period, scope or accounting basis from the commission. A discrepancy stands when a check conflicted with a
# public source, or when two cited records state the same metric for the same period.
_DISCREPANCY = re.compile(
    r"\b(?:does\s+not|do\s+not|doesn['’]t|don['’]t|did\s+not)\s+(?:(?:quite|\w+ly)\s+)?"
    r"(?:align|match|reconcile|square|agree|tie\s+out|account\s+for)\b|"
    r'\bdiscrepanc(?:y|ies)\b|\binconsistent\s+with\b|\binconsistency\b|\bmismatch(?:es|ed)?\b|\bat\s+odds\s+with\b|'
    r'\bconflicts?\s+with\b|\bcontradicts?\b|\bfalls?\s+short\s+of\s+the\s+stated\b|'
    # "surfaces an internal numerical gap" (fixture order 390ea2dd)
    r'\b(?:internal\s+)?numerical\s+(?:gap|inconsistenc\w*|discrepanc\w*|tension)\b', re.I)
# "close to but not exactly $410,000" beside a computed $432,000 (fixture order 6a6b6f0e): a comparison only
# when the sentence holds a figure no record states.
_IMPLIED_RATE = re.compile(r'\b(?:implied|effective)\s+(?:\w+[\s-]+){0,2}?(?:take[\s-]rate|commission|rate|revenue|'
                           r'MRR|ARR|margin)\b', re.I)
_IMPLIES = re.compile(r'\bimpl(?:y|ies|ied|ying)\b|\bwould\s+(?:be|yield|come\s+to|equal)\b|\byields?\b', re.I)
_CONTRAST = re.compile(r'\b(?:yet|but|differs?|different|gap|below|above|short\s+of|inconsistent|exceeds?|versus|vs\.?|'
                       r'whereas|while|compared\s+(?:with|to)|against)\b', re.I)
_NOT_EXACT = re.compile(r'\bnot\s+(?:exactly|precisely|fully|quite)\b', re.I)
_NEGATED = re.compile(r"\b(?:no|not\s+an?|without|nor|never)\s+(?:\w+\s+){0,2}$", re.I)
# "confirm or contradict", "neither confirm nor contradict": the two results an external check could have had, not a
# contradiction between figures.
_CHECK_OUTCOME_PAIR = re.compile(
    r'\b(?:confirm|corroborat|verif|support|refut)\w*\s*,?\s+(?:or|nor)\s+(?:to\s+)?contradict\w*\b|'
    r'\bcontradict\w*\s*,?\s+(?:or|nor)\s+(?:to\s+)?(?:confirm|corroborat|verif|support)\w*\b', re.I)
_ASKED = re.compile(r'\?\s*$|\b(?:whether|could\s+ask|may\s+ask|might\s+ask|ask\s+(?:management|the\s+company))\b', re.I)
_RECONCILE_QUESTION = re.compile(r'\b(?:reconcil\w*|difference|differs?|gap|spread|account\s+for|accounts\s+for|'
                                 r'implied|align|discrepan\w*)\b', re.I)
_PERIOD_WORDS = re.compile(rf'{_MONTH}\s*[–—-]\s*{_MONTH}\s+\d{{4}}|(?:fiscal|FY|calendar)\s*\d{{4}}|[HQ][1-4]\s+\d{{4}}|'
                           r'\bas\s+of\s+[A-Z][a-z]+\s+\d{1,2},\s+\d{4}|\b(?:19|20)\d\d\b', re.I)


# A stated rate set against amounts from other records, in either direction: "net revenue of $410,000 on gross
# bookings of $2.4 million [S9], consistent with the stated 18% commission model [S6]" (fixture order 2b2d0e9a) and
# "inconsistent with the stated 18% commission rate [S6, S9]" (f61ed9f2). The conclusion holds only when the rate
# record states the period and the base the amounts are measured on.
_RATE_RECORD = re.compile(r'\d\s*%[^.;]*\b(?:commission|take[\s-]?rate|fee)\b|\b(?:commission|take[\s-]?rate)\b[^.;]*\d\s*%', re.I)
_AGREEMENT = re.compile(r'\b(?:(?:broadly|roughly|largely|fully|not)\s+)?(?:consistent|inconsistent|in\s+line|out\s+of\s+line|'
                        r'at\s+odds)\s+with\b|\b(?:aligns?|aligned|matches|agrees?|corresponds?|reconciles?|squares?)\s+'
                        r'(?:with|to)\b', re.I)
_TRAILING_AGREEMENT = re.compile(
    r'(?P<lead>,\s*|\s+[—–]\s*)(?:which\s+(?:is|are)\s+)?(?:(?:broadly|roughly|largely|fully|not)\s+)?'
    r'(?:consistent|inconsistent|in\s+line|out\s+of\s+line|at\s+odds)\s+with\s+(?:the\s+)?(?:stated\s+|deck\'s\s+)?'
    r'(?P<x>[^;.\[]*?(?:\s*\[[^\]]+\])+)(?=\s*(?:[;.]|$))', re.I)
_BASE_NOUN = re.compile(r'\b(?:gross\s+bookings|bookings|GMV|gross\s+merchandise\s+value|transaction\s+volume|'
                        r'net\s+revenue|revenue)\b', re.I)


def _rate_basis_established(rate, amounts):
    """The rate record names a period and a base, and an amount record states the same period and that base."""
    periods = {p.lower() for p in _PERIOD_WORDS.findall(rate.statement or '')}
    bases = {b.lower() for b in _BASE_NOUN.findall(rate.statement or '')}
    if not periods or not bases:
        return False
    return any(periods <= {p.lower() for p in _PERIOD_WORDS.findall(a.statement or '')} and
               bases & {b.lower() for b in _BASE_NOUN.findall(a.statement or '')} for a in amounts)


# "the deck-reported gross bookings of $2.4 million and net revenue of $410,000 for Q3 2026 [S9] implies a take rate
# close to but not exactly equal to the stated 18% commission [S6]" (fixture order c42a7b35): a rate derived from two
# amounts, set against the stated rate, is a comparison whether it is called agreement, difference or nearness.
_APPROX_AGREEMENT = re.compile(
    r'\b(?:close\s+to|near(?:ly)?|approximately|roughly|about)\s+(?:but\s+)?not\s+(?:exactly|precisely|quite)\s+'
    r'(?:equal\s+to|the\s+same\s+as|in\s+line\s+with|matching)\b|'
    r'\bnot\s+(?:exactly|precisely|quite)\s+(?:equal\s+to|the\s+same\s+as|matching)\b|'
    r'\b(?:roughly|approximately|about|nearly|close\s+to|broadly)\s+(?:equal\s+to|the\s+same\s+as|in\s+line\s+with|'
    r'matching)\b|\bclose\s+to\s+(?:the\s+)?stated\b', re.I)
_DERIVED_RATE = re.compile(r'\b(?:impl(?:y|ies|ied|ying)|derived|effective|suggests?|indicates?)\s+(?:\w+\s+){0,2}?'
                           r'(?:take[\s-]rate|commission(?:\s+rate)?|rate)\b', re.I)


def _rate_comparison(sentence, by_ref):
    """(refs for the question, rewritten sentence or None) for a rate compared with other records' amounts whose
    basis is not established; None when the sentence makes no such comparison or the basis is established."""
    m = _AGREEMENT.search(sentence) or _DISCREPANCY.search(sentence) or _APPROX_AGREEMENT.search(sentence)
    if not m or re.search(r'\?\s*$', sentence) or re.search(r'\bif\b', sentence[:m.start()], re.I):
        return None
    clauses = re.split(r';\s*', sentence)
    at = 0
    for clause in clauses:
        if at + len(clause) >= m.start():
            break
        at += len(clause) + 2
    # "whether" in a later clause ("... a question arises as to whether other deductions account for the residual
    # difference", fixture order c42a7b35) does not make the comparison a question.
    if _ASKED.search(clause):
        return None
    cited = [by_ref[r] for r in _all_refs(clause) if r in by_ref and by_ref[r].kind == 'statement']
    rates = [i for i in cited if _RATE_RECORD.search(i.statement or '')]
    amounts = [i for i in cited if i not in rates and _MONEY_VALUE.search(i.statement or '')]
    # The amounts are named by figure ("$410,000 on gross bookings of $2.4 million") or by the rate derived from them
    # ("the Q3 2026 gross bookings and net revenue figures [S9] imply a take rate ...").
    if not rates or not amounts or not (re.search(r'[$€£]\d', _REF.sub('', clause)) or _DERIVED_RATE.search(clause)
                                        or re.search(r'\bcompar(?:e|es|ed|ing)\b', clause, re.I)):
        return None
    if any(_rate_basis_established(r, amounts) for r in rates):
        return None
    booked = [a for a in amounts if re.search(r'\bbookings\b', a.statement or '', re.I)]
    used = rates + (booked or amounts)
    norm = {i.ref: (i.statement or '').strip().rstrip('.') for i in used}
    used = [i for i in used if not any(o.ref != i.ref and norm[i.ref] in norm[o.ref] and norm[i.ref] != norm[o.ref]
                                       for o in used)]
    t = _TRAILING_AGREEMENT.search(sentence)
    rewritten = None
    if t and {r.ref for r in rates} & set(_all_refs(t.group('x'))):
        x = re.sub(r'^(?:the\s+)?', '', t.group('x').strip())
        rewritten = f'{sentence[:t.start()]}; the deck separately states the {x}{sentence[t.end():]}'
    elif _DERIVED_RATE.search(clause) or _APPROX_AGREEMENT.search(clause) or re.search(r'\bnumerical\b', clause, re.I):
        # The cited facts as the deck states them, nothing read between them (no deductions, no leakage); the rest
        # of the sentence went with the comparison.
        lead = re.match(r'^\s*(?:[-•*·–]\s+|\d+[.)]\s+)?(?:(?:Disclosed|Missing):\s*)?', sentence).group(0)
        facts = '; '.join(f'\u201c{i.statement.strip().rstrip(".")}\u201d [{i.ref}]' for i in reversed(used))
        rewritten = f'{lead}The deck states {facts}, and does not state how these figures relate.'
    return [i.ref for i in used], rewritten


def _comparable(cited):
    """Two cited records of one category that state the same period: the same metric, measured alike."""
    statements = [i for i in cited if i.kind == 'statement']
    for k, a in enumerate(statements):
        for b in statements[k + 1:]:
            pa = {p.lower() for p in _PERIOD_WORDS.findall(a.statement or '')}
            pb = {p.lower() for p in _PERIOD_WORDS.findall(b.statement or '')}
            if a.category == b.category and pa and pa == pb and a.statement != b.statement:
                return True
    return False


def _asserted_discrepancy(sentence, by_ref, outcomes, check_outcomes=False):
    """The refs of a computed comparison the sentence asserts as a discrepancy without comparable support.
    With `check_outcomes` (QA flag ZELDA_IC_MEMO_EVIDENCE_RENDERER), the result of an external check ("no external
    evidence was found to confirm or contradict them") is not read as a discrepancy (P15 Pallet c0414276)."""
    bare = _REF.sub('', sentence)
    stated = {t for i in by_ref.values() for t in _figure_tokens(i.statement or '')}
    computed = [t for t in _figure_tokens(bare) if t not in stated]
    implied = _IMPLIED_RATE.search(bare)
    scan = _CHECK_OUTCOME_PAIR.sub(lambda x: ' ' * len(x.group(0)), sentence) if check_outcomes else sentence
    m = _DISCREPANCY.search(scan)
    if not m and (implied or (computed and _IMPLIES.search(bare))):
        # "23 sites at $6,000 ... would imply approximately $138,000 ..., yet the company states $840,000 ARR"
        # and "the implied effective take-rate is well below 18%" (fixture orders cc33a860, f61ed9f2).
        m = _CONTRAST.search(bare[(implied or _IMPLIES.search(bare)).start():]) and _CONTRAST.search(sentence)
    if not m and _NOT_EXACT.search(sentence):
        stated = {t for i in by_ref.values() for t in _figure_tokens(i.statement or '')}
        if any(t not in stated for t in _figure_tokens(_REF.sub('', sentence))):
            m = _NOT_EXACT.search(sentence)
    # A conditional is a scenario's hypothesis, not a finding: "If the inconsistency between ... reflects ..."
    if not m or _ASKED.search(sentence) or _NEGATED.search(sentence[:m.start()]) or \
            re.search(r'\bif\b', sentence[:m.start()], re.I):
        return None
    refs = [r for r in _all_refs(sentence) if r in by_ref]
    if not refs or (len(_figure_tokens(bare)) < 2 and not implied):
        return None
    if any(outcomes.get(r) == 'conflicting' for r in refs) or _comparable([by_ref[r] for r in refs]):
        return None
    cited = [by_ref[r] for r in refs if by_ref[r].kind == 'statement']
    rates = [i for i in cited if _RATE_RECORD.search(i.statement or '')]
    if rates and any(_rate_basis_established(r, [i for i in cited if i not in rates]) for r in rates):
        return None
    statements = [r for r in refs if by_ref[r].kind == 'statement']
    # A record another cited record already quotes adds nothing: [S1] "Net revenue for the same quarter was
    # $410,000." inside [S9].
    norm = {r: (by_ref[r].statement or '').strip().rstrip('.') for r in statements}
    return [r for r in statements
            if not any(o != r and norm[r] and norm[r] in norm[o] and norm[r] != norm[o] for o in statements)] or None


def recorded_check_summary(items):
    """The checks that ran, from their recorded results; said plainly when none ran."""
    if not any(i.kind == 'claim' for i in items):
        return 'No claims were submitted for external checking in this document.'
    refs = ', '.join(i.ref for i in items if i.kind == 'claim')
    return check_summary(f'Every claim was checked [{refs}].', items)


def reconciliation_question(refs, by_ref):
    quoted = '; '.join(f'\u201c{by_ref[r].statement.strip().rstrip(".")}\u201d [{r}]' for r in refs)
    return (f'The deck states {quoted}. Do these figures share the same period, scope and accounting basis, and how '
            f'does management reconcile them before any comparison is drawn?')


# A stated commission applied to an amount the deck does not name as its base. Brindle Bay states "We take an 18%
# commission on every booked session" [S6] and Q3 2026 gross bookings and net revenue [S9]; the deck never says the
# 18% is taken on gross bookings, so "applied to gross booking volume" and "why net revenue is below the amount that
# applying 18% to gross bookings would imply" (fixture order 390ea2dd) assume a base and a gap. Each becomes how the
# stated figures relate: the diligence question stays, the conclusion goes.
_RATE_BASES = r'(?:the\s+)?(?:stated\s+)?(?:total\s+)?(?:gross\s+bookings|bookings|booking\s+volume|gross\s+booking\s+volume|GMV|' \
              r'gross\s+merchandise\s+value|transaction\s+volume)'
_APPLIED_TO_BASE = re.compile(rf',?\s*(?:which\s+is\s+)?applied\s+to\s+{_RATE_BASES}\b', re.I)
_WHY_BELOW_APPLIED = re.compile(
    r'\bwhy\s+(?P<x>(?:[^,;?]|,(?=\d))+?)\s+(?:(?:is|are|was|were|falls?|sits?)\s+(?:below|above|lower\s+than|higher\s+than|less\s+than|'
    r'more\s+than|short\s+of|different\s+from)|differs?\s+from)\s+(?:the\s+(?:amount|figure)\s+|what\s+)?(?:that\s+)?'
    rf'(?:implied\s+by\s+)?applying\s+(?P<rate>(?:[^,;?]|,(?=\d))+?)\s+to\s+(?P<base>{_RATE_BASES}(?:\s+of\s+[$€£][\d.,]+'
    r'(?:\s*(?:million|billion|thousand|[kmb]\b))?)?)(?:\s+would\s+(?:imply|produce|yield|suggest|give))?', re.I)
_GAP_AGAINST_RATE = re.compile(
    r'\b(?:the\s+)?(?:gap|difference|spread)\s+between\s+(?P<pair>[^;.?\[]+?)\s+(?:in\s+the\s+context\s+of|relative\s+to|'
    r'given|against|in\s+light\s+of)\s+(?:the\s+)?(?:stated\s+)?(?P<rate>(?:\d+(?:\.\d+)?%\s+)?(?:commission|take[\s-]rate)'
    r'(?:\s+rate)?)\b', re.I)
_RECOMMENDS = re.compile(r'\b(?:would|could|should)\b', re.I)
_RECONCILING_RATE = re.compile(r'\breconciling\s+(?=[^.;]*\b(?:commission|take[\s-]rate)\b)', re.I)


def _rate_base_open(sentence, by_ref, items):
    """A stated rate is in play and no record establishes the base and period it is taken on."""
    statements = [i for i in items if i.kind == 'statement']
    cited = [by_ref[r] for r in _all_refs(sentence) if r in by_ref and by_ref[r].kind == 'statement']
    rates = ([i for i in cited if _RATE_RECORD.search(i.statement or '')] or
             [i for i in statements if _RATE_RECORD.search(i.statement or '')])
    if not rates:
        return False
    amounts = [i for i in cited if i not in rates and _MONEY_VALUE.search(i.statement or '')] or \
        [i for i in statements if i not in rates and _MONEY_VALUE.search(i.statement or '')]
    return not any(_rate_basis_established(r, amounts) for r in rates)


def _neutral_rate_wording(sentence, by_ref, items):
    if not (_APPLIED_TO_BASE.search(sentence) or _WHY_BELOW_APPLIED.search(sentence) or
            _GAP_AGAINST_RATE.search(sentence) or (_RECONCILING_RATE.search(sentence) and _RECOMMENDS.search(sentence))):
        return sentence
    if not _rate_base_open(sentence, by_ref, items):
        return sentence
    sentence = _APPLIED_TO_BASE.sub('', sentence)
    sentence = _WHY_BELOW_APPLIED.sub(
        lambda m: f'how {m.group("x")}, {re.sub(r"^the\s+", "", m.group("base"), flags=re.I)} and the stated '
                  f'{(pct.group(0) + " ") if (pct := re.search(r"\d+(?:\.\d+)?%", m.group("rate"))) else ""}'
                  'commission relate', sentence)

    def pair(m):
        items_ = re.sub(r'\s+and\s+(?=[^,]*$)', ', ', m.group('pair').strip()) if ',' not in m.group('pair') and \
            re.search(r'\s+and\s+', m.group('pair')) else m.group('pair').strip()
        return f'how {items_} and the stated {m.group("rate")} relate'
    sentence = _GAP_AGAINST_RATE.sub(pair, sentence)
    if _RECOMMENDS.search(sentence):
        sentence = _RECONCILING_RATE.sub('setting out, on a stated period and basis, ', sentence)
    return sentence


def _neutral_rate_text(text, by_ref, items):
    lines = []
    for line in text.split('\n'):
        parts = re.split(r'(?<=[.!?])\s+(?=[A-Z•\-])', line)
        new = [_neutral_rate_wording(p, by_ref, items) for p in parts]
        lines.append(line if new == parts else ' '.join(new))
    return '\n'.join(lines)


# Burn set against revenue measured for another period: "Burn rate materially exceeds revenue: The company states
# H1 2026 average monthly burn of $210,000 [S13] against $95,000 MRR as of August 31, 2026 [S2]" (fixture order
# e3cb954c). The deck relates neither; each figure is stated with its own date, and the question asks for current
# cash and burn. Burn and revenue stated for the same period may be compared.
_BURN = r'\bburn\w*'
_REVENUE_NAME = r'\b(?:revenue|MRR|ARR|sales)\b'
_SETS_AGAINST = (r'\b(?:against|versus|vs\.?|exceed\w*|outpac\w*|outstrip\w*|outrun\w*|above|below|more\s+than|'
                 r'less\s+than|double|triple|twice|times|gap|difference|relative\s+to|compared\s+(?:with|to)|outweigh\w*)\b')
_BURN_VS_REVENUE = re.compile(rf'{_BURN}[^.;]*?{_SETS_AGAINST}[^.;]*?{_REVENUE_NAME}|'
                              rf'{_REVENUE_NAME}[^.;]*?{_SETS_AGAINST}[^.;]*?{_BURN}|'
                              # "The gap between burn and recurring revenue is a disclosed financial pressure"
                              rf'\b(?:gap|difference|spread|mismatch)\s+between\s+[^.;]*?(?:{_BURN}[^.;]*?{_REVENUE_NAME}|'
                              rf'{_REVENUE_NAME}[^.;]*?{_BURN})', re.I)
_LABEL = re.compile(r'^(?P<lead>\s*(?:\d+[.)]\s+|[-•*]\s+)?)(?P<label>[^:.\[]{3,90}):\s+')


def _periods(item):
    return {p.lower() for p in _PERIOD_WORDS.findall(item.statement or '')}


def separate_burn_from_revenue(sections, items):
    statements = [i for i in items if i.kind == 'statement']
    burns = [i for i in statements if re.search(r'\bburn\b', i.statement or '', re.I) and _MONEY_VALUE.search(i.statement or '')]
    revenues = [i for i in statements if i not in burns and re.search(_REVENUE_NAME, i.statement or '', re.I)
                and _MONEY_VALUE.search(i.statement or '')]
    if not burns or not revenues:
        return sections
    by_ref = {i.ref: i for i in items}
    out, changed = dict(sections), False
    for key, text in sections.items():
        if key in ('questions_for_management', 'supported_points', 'information_readiness', 'evidence_level') or \
                not isinstance(text, str) or not _BURN_VS_REVENUE.search(_REF.sub('', text)):
            continue
        lines = []
        for line in text.split('\n'):
            parts = re.split(r'(?<=[.!?])\s+(?=[A-Z])', line)
            new = []
            for k, sentence in enumerate(parts):
                bare = _REF.sub('', sentence)
                if not _BURN_VS_REVENUE.search(bare) or _asks(sentence):
                    new.append(sentence)
                    continue
                cited = [by_ref[r] for r in _all_refs(sentence) if r in by_ref and by_ref[r].kind == 'statement']
                b = [i for i in cited if i in burns] or burns
                r = [i for i in cited if i in revenues] or revenues
                if any(_periods(x) and _periods(x) == _periods(y) for x in b for y in r):
                    new.append(sentence)        # the same period: a like-for-like comparison may stand
                    continue
                changed = True
                label = _LABEL.match(sentence)
                lead = label.group('lead') if label else re.match(r'\s*(?:\d+[.)]\s+|[-•*]\s+)?', sentence).group(0)
                head = ('Burn and revenue figures: ' if label and _BURN_VS_REVENUE.search(label.group('label'))
                        else label.group(0)[len(lead):] if label else '')
                if any(i in burns for i in cited) and any(i in revenues for i in cited):
                    facts = '; '.join(f'\u201c{i.statement.strip().rstrip(".")}\u201d [{i.ref}]' for i in cited)
                    new.append(f'{lead}{head}The company states {facts}. The burn and revenue figures are dated '
                               'differently, and the deck does not relate them.')
                    continue
                rest = re.search(r',\s+(?:though|but|while|although)\s+(?P<rest>.+)$', sentence)
                if rest:
                    text_ = rest.group('rest')
                    new.append(f'{lead}{head}{text_[:1].upper()}{text_[1:]}')
                elif k == 0 and (lead.strip() or head):
                    new.append(f'{lead}{head}'.rstrip())
            lines.append(' '.join(s for s in new if s))
        out[key] = '\n'.join(lines)
    if changed:
        current = out.get('questions_for_management') or ''
        asked = any(re.search(r'\bburn\b', l, re.I) and re.search(r'\bcash\b', l, re.I) and '?' in l
                    for l in current.split('\n'))
        cash = next((i for i in statements if re.search(r'\bcash\b', i.statement or '', re.I)
                     and _MONEY_VALUE.search(i.statement or '')), None)
        if not asked:
            bullet = (re.search(r'^\s*([-•*])\s', current, re.M) or re.match(r'()', '')).group(1) or '-'
            stated = [i for i in (cash, burns[0]) if i]
            facts = ' and '.join(f'\u201c{i.statement.strip().rstrip(".")}\u201d [{i.ref}]' for i in stated)
            q = f'{bullet} The deck states {facts}. What are the current cash balance and monthly burn?'
            out['questions_for_management'] = (current.rstrip() + '\n' + q) if current.strip() else q
    return out


_POINTS_BACK = re.compile(r'\b(?:both|these|those|the\s+two|such)\s+(?:figures|numbers|amounts|metrics|values|'
                         r'statements)\b|\b(?:this|that|the|such\s+an?)\s+(?:discrepancy|inconsistency|mismatch|'
                         r'gap|difference|tension|comparison)\b', re.I)


def unreconciled_note(refs, by_ref, earlier='', reconciliations=()):
    """What a moved comparison leaves in its item: that the deck does not say how the figures relate. The ledger's
    own reconciliation covering the comparison's citations names its figures (`reconciliations`: [(refs, statement)],
    the smallest that covers them): Pallet Risk 4 names ARR, the 23 sites and the $6,000 per-site annual price, not the
    retention figure the item also states (P19). Otherwise figures the item already cites (`earlier`) are "these
    figures" and the others are quoted as the deck states them."""
    covering = [(len(r), text) for r, text in reconciliations if set(refs) <= set(r)]
    if covering:
        return min(covering)[1]
    stated = set(_all_refs(earlier))
    quoted = '; '.join(f'“{by_ref[r].statement.strip().rstrip(".")}” [{r}]' for r in refs if r not in stated)
    if not stated:
        return f'The deck does not state how these figures relate: {quoted}.'
    return f'The deck does not state how these figures relate to {quoted}.' if quoted else \
        'The deck does not state how these figures relate.'


def reframe_unreconciled_comparisons(sections, items, evidence_renderer=False, reconciliations=()):
    """A discrepancy the memo computes between deck figures without comparable support leaves its section and
    becomes a reconciliation question for management that cites each figure it names. With `evidence_renderer` (QA
    flag ZELDA_IC_MEMO_EVIDENCE_RENDERER) a check outcome is not read as a discrepancy, and the item keeps what needs
    clarifying (`unreconciled_note`)."""
    by_ref = {i.ref: i for i in items}
    sections = {k: (_neutral_rate_text(v, by_ref, items)
                    if isinstance(v, str) and k not in ('information_readiness', 'evidence_level') else v)
                for k, v in sections.items()}
    sections = separate_burn_from_revenue(sections, items)
    outcomes = {i.ref: check_outcome(i) for i in items if i.kind == 'claim'}
    out = dict(sections)
    asks = []
    for key, text in sections.items():
        if key in ('questions_for_management', 'supported_points', 'information_readiness', 'evidence_level') or \
                not isinstance(text, str):
            continue
        lines = text.split('\n')
        changed = False
        moved_before = False
        for n, line in enumerate(lines):
            sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', line)
            moved = False
            for k, sentence in enumerate(sentences):
                # "A plain summary of the deck would likely repeat both figures without flagging that they cannot be
                # reconciled ..." after the comparison went to the questions (fixture order 33c39b90): it points at
                # nothing left, so it goes too.
                if (moved or moved_before) and not _all_refs(sentence) and _POINTS_BACK.search(sentence):
                    sentences[k] = ''
                    moved = True
                    continue
                rate = _rate_comparison(sentence, by_ref)
                if rate:
                    refs, rewritten = rate
                    order = [i.ref for i in items]
                    asks.append(sorted(refs, key=order.index))
                    if rewritten and key == 'zelda_advantage' and rewritten.rstrip().endswith(
                            'does not state how these figures relate.'):
                        rewritten = None
                    if rewritten:
                        sentences[k] = rewritten
                    else:
                        lead = re.match(r'^\s*(?:[-•*·–]\s+|\d+[.)]\s+)?(?:(?:Disclosed|Missing):\s*)?', sentence).group(0)
                        sentences[k] = lead.rstrip() if lead.strip() and k == 0 else ''
                    moved = True
                    continue
                refs = _asserted_discrepancy(sentence, by_ref, outcomes, evidence_renderer)
                if not refs:
                    continue
                lead = re.match(r'^\s*(?:[-•*·–]\s+|\d+[.)]\s+)?(?:(?:Disclosed|Missing):\s*)?', sentence).group(0)
                sentences[k] = lead.rstrip() if lead.strip() and k == 0 else ''
                # every figure the computation used: the records sharing the cited records' metric words
                cited = set(refs)
                for r in list(refs):
                    for other in items:
                        if other.kind == 'statement' and other.ref not in cited and \
                                _figure_tokens(other.statement or '') and other.category in ('Bookings', 'Revenue') \
                                and by_ref[r].category in ('Bookings', 'Revenue') and \
                                any(t in sentence for t in _figure_tokens(other.statement or '')):
                            cited.add(other.ref)
                order = [i.ref for i in items]
                asks.append(sorted(cited, key=order.index))
                if evidence_renderer and key != 'zelda_advantage':
                    # What needs clarification stays in the item, as the deck states it, while the question goes to
                    # management: Pallet Risk 4 was left as "… 23 warehouse sites [S6]. This requires clarification."
                    # (P18 Pallet cb9ed1d4).
                    sentences[k] = (lead if lead.strip() and k == 0 else '') + unreconciled_note(
                        sorted(cited, key=order.index), by_ref, ' '.join(sentences[:k]),
                        reconciliations)
                moved = True
            if not moved:
                continue        # an untouched line keeps its indentation and spacing
            changed = moved_before = True
            indent = re.match(r'\s*', line).group(0)
            lines[n] = indent + ' '.join(s for s in sentences if s).strip()
            if re.fullmatch(r'\s*(?:[-•*·–]|\d+[.)])?\s*(?:(?:Disclosed|Missing):)?', lines[n]):
                lines[n] = None
        if changed:
            out[key] = renumber_lists('\n'.join(l for l in lines if l is not None))
            if key == 'zelda_advantage' and not out[key].strip():
                # Brindle's Advantage was the comparison alone (fixture order 6a6b6f0e): what the checks recorded.
                out[key] = recorded_check_summary(items)
    current = out.get('questions_for_management') or ''
    if not asks and not _RECONCILIATION_ASK.search(current):
        return out
    bullet = (re.search(r'^\s*([-•*])\s', current, re.M) or re.match(r'()', '')).group(1) or '-'
    kept = []
    for line in current.split('\n'):
        refs = set(_all_refs(line))
        # A question that presupposes the difference ("what accounts for the difference between the implied take
        # rate and the stated commission") is replaced by the reconciliation question.
        if any(refs and refs <= set(a) and len(refs) >= 2 for a in asks) and _RECONCILE_QUESTION.search(line):
            continue
        kept.append(line)
    seen = []
    for a in asks:
        if a not in seen:
            seen.append(a)
    new = [f'{bullet} {reconciliation_question(a, by_ref)}' for a in seen]
    out['questions_for_management'] = '\n'.join(_one_question_per_comparison([l for l in kept if l.strip()] + new,
                                                                             by_ref))
    return out


_RECONCILIATION_ASK = re.compile(r'Do these figures share the same period, scope and accounting basis')


def _one_question_per_comparison(lines, by_ref):
    """Reconciliation questions deduplicated by the evidence they quote: one whose records another question already
    quotes goes, and so does one that names fewer than two figures (fixture order a7b4e6eb asked about [S6] alone)."""
    asks = [(n, frozenset(_all_refs(l))) for n, l in enumerate(lines) if _RECONCILIATION_ASK.search(l)]

    def figures(refs):
        return {t for r in refs if r in by_ref for t in _figure_tokens(by_ref[r].statement or '')}
    drop = set()
    for n, refs in asks:
        if len(figures(refs)) < 2 or len(refs) < 2:
            drop.add(n)
            continue
        for m, other in asks:
            if m != n and m not in drop and (refs < other or (refs == other and m < n)):
                drop.add(n)
                break
    return [l for n, l in enumerate(lines) if n not in drop]


# A cumulative usage figure is not a customer count: Brindle Bay's "We have served 9,800 students since launch"
# (slide 4) was listed as "Customer count" beside paying customers and signed contracts (fixture order 2b2d0e9a).
_CUSTOMER_LABEL = re.compile(r'^(?P<lead>\s*(?:[-•*·–]\s*)?)(?P<label>(?:paying\s+)?customer(?:s|\s+count|\s+base)?|'
                             r'customer\s+or\s+usage\s+count)(?P<colon>\s*:\s*)', re.I)
_USAGE = re.compile(r'\b(?P<verb>served|reached|taught|helped|onboarded|trained)\s+(?:over\s+|more\s+than\s+)?[\d,]+\s+'
                    r'(?P<noun>[a-z]+)(?:\s+(?P<qual>since\s+(?:launch|inception|founding|\d{4})|to\s+date|in\s+total))?',
                    re.I)


def usage_label(statement):
    m = _USAGE.search(statement or '')
    if not m:
        return None
    return ' '.join(w for w in (m.group('noun').capitalize(), m.group('verb').lower(), m.group('qual')) if w)


def relabel_usage_counts(text, items):
    """A line labelled as a customer count that cites only usage records takes the record's own label."""
    if not isinstance(text, str):
        return text
    by_ref = {i.ref: i for i in items}
    out = []
    for line in text.split('\n'):
        m = _CUSTOMER_LABEL.match(line)
        refs = [r for r in _all_refs(line) if r in by_ref]
        if m and refs and all(by_ref[r].category == 'Reach' for r in refs):
            label = usage_label(by_ref[refs[0]].statement)
            if label:
                line = f'{m.group("lead")}{label}{m.group("colon")}{line[m.end():]}'
        out.append(line)
    return '\n'.join(out)


_LEADING_MARKER = re.compile(r'^\s*(?:[-•*·–]\s+|\d{1,2}[.)]\s+)')
_SPLIT_SENTENCES = re.compile(r'(?<=[.!?])\s+(?=[A-Z•\-\d])')


def _stated_figures(item):
    """The record's figures, with those of the source the deck gives for it ("survey of 40 warehouse operators")."""
    from .evidence_memo.figures import figures
    text = f"{item.statement or ''} {getattr(item, 'stated_source', '') or ''}"
    return [f for f in figures(_REF.sub('', text)) if f.kind != 'year']


def cite_figures_to_their_records(text, items):
    """
    (text, changes): each figure in a cited passage is stated by a record the passage cites.

    The citation group closes the text since the previous group. Where none of its records states a figure in that
    text, the records that do state it are cited instead, and a cited record that neither states a figure there nor
    shares the passage's words leaves the group (Fernway replay: "a target hardware cost of under $40 per sensor
    [S7]" with S7 renumbered to another record). A group whose records state the figure is left as written, so a
    multi-source citation keeps every source. Where no record states the figure, the sentence goes: removing the
    citation alone would leave the figure standing unsupported. Uncited figures are left to cite_stated_figures.
    """
    from .evidence_memo.figures import contains, figures
    if not isinstance(text, str) or not text.strip():
        return text, []
    by_ref = {item.ref: item for item in items if item.kind in ('statement', 'claim')}
    stated = {ref: _stated_figures(item) for ref, item in by_ref.items()}
    changes, lines = [], []
    for line in text.split('\n'):
        kept = []
        for sentence in _SPLIT_SENTENCES.split(line):
            fixed, dropped = sentence, False
            start = 0
            for group in list(_GROUP.finditer(sentence)):
                refs = [r.strip() for r in re.split(r'[,;]', group.group(1))]
                passage = sentence[start:group.start()]
                if start == 0:
                    passage = _LEADING_MARKER.sub('', passage)
                start = group.end()
                wanted = [f for f in figures(_REF.sub('', passage)) if f.kind != 'year']
                missing = [f for f in wanted if not any(contains(stated.get(r, []), f) for r in refs)]
                if not missing:
                    continue
                new = list(refs)
                for f in missing:
                    owners = [r for r in sorted(stated, key=lambda r: (r[0], int(r[1:]))) if contains(stated[r], f)]
                    if not owners:
                        dropped = True
                        changes.append(('removed', sentence.strip(), f'{f.raw} is stated by no record'))
                        break
                    new += [r for r in owners if r not in new]
                if dropped:
                    break
                new = [r for r in new if r not in refs or r not in by_ref
                       or any(contains(stated[r], f) for f in wanted) or _strong(_support(by_ref[r], passage))]
                new.sort(key=lambda r: (r[0], int(r[1:]) if r[1:].isdigit() else 0))
                old = group.group(0)
                if new != refs:
                    fixed = fixed.replace(old, f'[{", ".join(new)}]', 1)
                    changes.append(('recited', sentence.strip(), f'{old} -> [{", ".join(new)}]'))
            if not dropped:
                kept.append(fixed)
        if len(kept) == len(_SPLIT_SENTENCES.split(line)) and all(
                k == s for k, s in zip(kept, _SPLIT_SENTENCES.split(line))):
            lines.append(line)
            continue
        line_text = ' '.join(kept)
        if kept and _MARKER_ONLY.match(line_text):
            line_text = ''
        if line.strip() and not line_text.strip():
            continue
        lines.append(line_text)
    return renumber_lists('\n'.join(lines)), changes


_CLAUSE_LEAD = re.compile(r'^\s*(?:[,;]\s*(?:and|with|while|but|whereas)?\b|and\b|with\b)', re.I)
# A group cited for a set ("all six checked figures [...]"): each record is cited for its place in the set.
_SET_CITATION = re.compile(r'\b(?:all|each|every|these|those|both)\s+(?:[\w-]+\s+){0,3}?'
                           r'(?:metrics|figures|claims|counts|numbers|statements|items)\b', re.I)


def _prose_support(item, passage):
    """Whether the record plainly states something the passage says: a figure, two shared words, or its metric."""
    from .evidence_memo.figures import contains, figures
    if any(contains(_stated_figures(item), f) for f in figures(_REF.sub('', passage)) if f.kind != 'year'):
        return True
    return _strong(_support(item, passage)) or _names_its_metric(item, passage)


def _shares_nothing(item, passage):
    """The record, read with its category ("Team"), has no word or figure in common with the passage."""
    own = _tokens(f'{item.statement or ""} {(item.category or "").replace("_", " ")} '
                  f'{getattr(item, "stated_source", "") or ""}')
    return not (own & _tokens(_REF.sub('', passage)))


def cite_statements_that_support(text, items):
    """
    (text, changes): each cited statement record supports the passage it is cited for.

    Run after cite_figures_to_their_records, on the sections the model writes. A citation group closes the text since
    the previous group. Statement refs only: a check ref is cited for its recorded outcome, which other guards read.
    - In a group where a record plainly supports the passage, a statement that shares at most a word with it is
      removed; each record that supports a distinct part stays (Fernway replay: "pilots with three vineyards
      [S4, S7]", where S4 had become "Financial projections available on request").
    - A group whose statement shares nothing at all with the passage cites the one record that plainly supports it,
      if exactly one does ("key hires needed to scale manufacturing and sales [S5]" -> the Ask line). Otherwise the
      evidence is ambiguous and the unsupported assertion goes: an absence ("contain no revenue statement") keeps its
      text without the citation, a trailing clause is cut, and any other sentence is removed.
    A statement sharing a word with the passage, or its category ("Only one named team member [S1]", a Team record),
    is left alone when nothing better is cited beside it: word overlap cannot decide that it is wrong.
    Passages that point across the sentence ("compared with", "both") or cite a set are left as written.
    """
    if not isinstance(text, str) or not text.strip():
        return text, []
    by_ref = {item.ref: item for item in items if item.kind in ('statement', 'claim')}
    statements = [item for item in items if item.kind == 'statement']
    changes, lines = [], []
    for line in text.split('\n'):
        kept, touched = [], False
        for sentence in _SPLIT_SENTENCES.split(line):
            fixed, dropped, start = sentence, False, 0
            for group in list(_GROUP.finditer(sentence)):
                refs = [r.strip() for r in re.split(r'[,;]', group.group(1))]
                passage = sentence[start:group.start()]
                first = start == 0
                if first:
                    passage = _LEADING_MARKER.sub('', passage)
                start = group.end()
                bare = _REF.sub('', passage)
                own = [r for r in refs if r.startswith('S') and r in by_ref]
                if not own or _REFERS_BACK.search(sentence) or _SET_CITATION.search(bare):
                    continue
                plain = [r for r in own if _prose_support(by_ref[r], bare)]
                if plain:
                    new = [r for r in refs if r not in own or r in plain
                           or _names_its_metric(by_ref[r], bare)]
                elif all(_shares_nothing(by_ref[r], bare) for r in own):
                    others = [r for r in refs if r not in own]
                    scored = sorted(((len(_support(i, bare)), i.ref) for i in statements if _prose_support(i, bare)),
                                    reverse=True)
                    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                        new = others + [scored[0][1]]
                    elif others:
                        new = others
                    elif _ABSENCE.search(bare):
                        changes.append(('uncited', sentence.strip(), f'{group.group(0)} supports no part of it'))
                        fixed = re.sub(r'\s+([,.;:])', r'\1', fixed.replace(group.group(0), '', 1))
                        continue
                    elif _CLAUSE_LEAD.match(passage) and not first:
                        changes.append(('removed', sentence.strip(), f'clause cited to {group.group(0)}'))
                        fixed = fixed.replace(passage + group.group(0), '', 1)
                        continue
                    else:
                        changes.append(('removed', sentence.strip(), f'{group.group(0)} supports no part of it'))
                        dropped = True
                        break
                else:
                    continue
                if set(new) != set(refs):
                    fixed = fixed.replace(group.group(0), f'[{", ".join(new)}]', 1)
                    changes.append(('recited', sentence.strip(), f'{group.group(0)} -> [{", ".join(new)}]'))
            touched = touched or dropped or fixed != sentence
            if not dropped:
                kept.append(fixed)
        if not touched:
            lines.append(line)
            continue
        line_text = ' '.join(kept)
        if kept and _MARKER_ONLY.match(line_text):
            line_text = ''
        if line.strip() and not line_text.strip():
            continue
        lines.append(line_text)
    return renumber_lists('\n'.join(lines)), changes
