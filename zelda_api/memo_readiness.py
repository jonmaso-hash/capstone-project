"""
Information Readiness, calculated from the evidence instead of chosen by the model.

The memo used to carry a score Claude picked ("Score: 18/100") with a list of
what was present. Nothing showed how the number was reached, so two readers
could not tell whether 18 was low because figures were missing or because
nothing had been checked. This module computes it from a fixed rubric over
the GroundedContext items the memo was written from, and writes out every
line, so the reader can see which disclosed or missing items moved it.

What it measures: how much of the information a reviewer would need is in
the deck, and how much of it has been checked against an
independent source. It says nothing about the company's quality, prospects
or whether to invest. A disclosed item counts once, whatever it
says: a stated $0 revenue earns the revenue line as fully as $10M.

    Basics disclosed      30   (problem, product, team, business model,
                                current raise amount, raise terms, use of funds)
    Figures disclosed     40   (revenue, burn/cash, customer or usage count,
                                market size, capital already raised)
    Checked               30   (a checkable figure is in the deck: 10;
                                share of figures independently verified: 20)
"""
import re
from dataclasses import dataclass
from typing import Tuple

from .deck_lines import USE_OF_FUNDS
from .financial_metrics import unit_price

MEASURES = ('Measures how much of the information a reviewer would need is in the deck, '
            'and how much of it has been checked against an independent source. It is not a view of '
            "the company's quality or prospects, and not an assessment of whether to invest.")

_MONEY = re.compile(r'(?:[$€£]\s?\d|\d[\d,.]*\s?(?:k|m|mm|bn|b|million|billion|thousand)\b|\b\d[\d,.]*\s?(?:usd|eur|gbp)\b)', re.I)
_COUNT = re.compile(r'\b\d[\d,.]*\+?\s?(?:k|m|million|thousand)?\b', re.I)
_YEAR = re.compile(r'^(?:19|20)\d\d$')
_CURRENT_RAISE = re.compile(r'\b(?:raising|seeking|to\s+raise|raise\s+of|the\s+raise|current\s+round|this\s+round)\b', re.I)
_TERMS = re.compile(r'\b(?:pre-money|post-money|valuation\s+cap|safe|convertible(?:\s+note)?|priced\s+round|equity|'
                    r'discount\s+rate)\b', re.I)
_BURN = re.compile(r'\b(?:burn|runway|cash\s+(?:on\s+hand|balance|position)|months?\s+of\s+cash)\b', re.I)
_PAST_ROUND = re.compile(r'\b(?:pre-seed|seed|series\s+[a-z]|angel|bridge)\b.*\b(?:in\s+(?:19|20)\d\d|led\s+by|closed|'
                         r'from\s+[A-Z])|\b(?:closed|completed)\b.*\b(?:pre-seed|seed|series\s+[a-z]|round)\b', re.I)
_COUNT_WORD = re.compile(r'\b(?:first\s+)?(?:two|three|four|five|six|seven|eight|nine|ten|twelve|twenty)\b', re.I)
_RAISED = re.compile(r'\b(?:raised|has\s+raised|previously\s+raised|prior\s+funding|backed\s+by)\b', re.I)
_BUSINESS_MODEL = re.compile(r'\b(?:business\s+model|pricing|subscriptions?|memberships?|marketplace|'
                             r'transactional|licen[cs]e\s+fees?|commission|per[-\s]seat)\b', re.I)

# Where a business model can be stated. A revenue FIGURE says how much, not
# how the company charges: crediting any Revenue statement scored Pallet
# Ledger 4/4 on "$840,000 ..." while its memo said the revenue model was not
# described (QA order 18d3ff55). A risk or a footer is not a model either.
_BUSINESS_MODEL_CATEGORIES = {'Revenue', 'Product'}

_REVENUE_CLAIMS = {'revenue', 'arr'}
_TRACTION_CLAIMS = {'customers', 'user_count', 'usage', 'engagement', 'growth_rate', 'churn'}


@dataclass(frozen=True)
class Line:
    group: str
    label: str
    points: int
    earned: int
    refs: Tuple[str, ...]
    missing: str            # what the reviewer does not have, when earned < points

    @property
    def met(self):
        return self.earned == self.points


@dataclass(frozen=True)
class Readiness:
    lines: Tuple[Line, ...]

    @property
    def score(self):
        return sum(line.earned for line in self.lines)


def _has_count(text):
    return any(not _YEAR.match(m.group().rstrip('+').strip()) for m in _COUNT.finditer(text or ''))


def _refs(items, test):
    return tuple(item.ref for item in items if test(item))


def calculate(context) -> Readiness:
    """The rubric over a GroundedContext's items; nothing else is read."""
    items = list(context.items)
    claims = [i for i in items if i.kind == 'claim']

    def profile(field):
        return lambda i: i.kind == 'profile' and any(s.profile_field == field for s in i.sources)

    def category(name):
        return lambda i: i.kind == 'statement' and i.category == name

    def any_of(*tests):
        return lambda i: any(t(i) for t in tests)

    rows = [
        ('Basics disclosed', 'Problem stated', 4, category('Problem'),
         'No problem statement was found in the deck.'),
        ('Basics disclosed', 'Product described', 4, category('Product'),
         'No product description was found in the deck.'),
        ('Basics disclosed', 'Founder or team named', 6, any_of(category('Team'), profile('team_size')),
         'No founder or team statement was found in the deck.'),
        ('Basics disclosed', 'Business model stated', 4,
         lambda i: i.kind == 'statement' and i.category in _BUSINESS_MODEL_CATEGORIES
         and bool(_BUSINESS_MODEL.search(i.statement)),
         'No statement of how the company makes money was found in the deck.'),
        ('Basics disclosed', 'Current raise amount', 4,
         any_of(lambda i: i.kind == 'statement' and i.category == 'Funding'
                and bool(_CURRENT_RAISE.search(i.statement)) and bool(_MONEY.search(i.statement)),
                profile('raising_amount')),
         'No amount being raised now was found in the deck.'),
        ('Basics disclosed', 'Raise terms (valuation or instrument)', 4,
         lambda i: i.kind == 'statement' and i.category == 'Funding' and bool(_TERMS.search(i.statement)),
         'No valuation or instrument for the current raise was found in the deck.'),
        ('Basics disclosed', 'Use of funds', 4,
         lambda i: i.kind == 'statement' and bool(USE_OF_FUNDS.search(i.statement)),
         'No use of funds was found in the deck.'),
        ('Figures disclosed', 'Revenue figure', 10,
         any_of(lambda i: i.kind == 'claim' and i.category in _REVENUE_CLAIMS,
                lambda i: i.kind == 'statement' and i.category == 'Revenue' and bool(_MONEY.search(i.statement))
                and not unit_price(i.statement),
                profile('current_revenue')),
         'No revenue figure was found in the deck.'),
        ('Figures disclosed', 'Burn, cash or runway figure', 10,
         any_of(lambda i: i.kind in ('statement', 'claim') and bool(_BURN.search(i.statement))
                and _has_count(i.statement),
                profile('monthly_burn_rate')),
         'No burn rate, cash balance or runway figure was found in the deck.'),
        ('Figures disclosed', 'Customer or usage count', 10,
         any_of(lambda i: i.kind == 'claim' and i.category in _TRACTION_CLAIMS,
                # A churn or retention rate ("Logo churn: 1.4% per month") is not a count.
                lambda i: i.kind == 'statement' and i.category == 'Traction' and _has_count(i.statement)
                and not re.search(r'\d\s*%', i.statement),
                # Students served since launch and signed contracts are usage and customer counts of their own kind
                # (QA deck Brindle Bay, slides 4 and 7); the readiness line said none was found.
                lambda i: i.kind == 'statement' and i.category in ('Reach', 'Contracts')
                and (_has_count(i.statement) or bool(_COUNT_WORD.search(i.statement)))),
         'No customer, user or usage count was found in the deck.'),
        ('Figures disclosed', 'Market size figure', 5,
         any_of(lambda i: i.kind == 'claim' and i.category == 'market_size',
                lambda i: i.kind == 'statement' and i.category == 'Market' and bool(_MONEY.search(i.statement))),
         'No market size figure was found in the deck.'),
        ('Figures disclosed', 'Capital already raised', 5,
         any_of(lambda i: i.kind == 'claim' and i.category == 'funding_raised',
                lambda i: i.kind == 'statement' and bool(_RAISED.search(i.statement))
                and not _CURRENT_RAISE.search(i.statement) and bool(_MONEY.search(i.statement)),
                # "$2.0 million seed in 2025, led by Cedar Hollow Angels" (QA deck Brindle Bay, slide 9): a past round.
                lambda i: i.kind == 'statement' and i.category == 'Funding' and bool(_MONEY.search(i.statement))
                and bool(_PAST_ROUND.search(i.statement)) and not _CURRENT_RAISE.search(i.statement),
                profile('prior_amount_raised')),
         'No capital already raised (prior rounds or cap table) was found in the deck.'),
    ]
    lines = []
    for group, label, points, test, missing in rows:
        refs = _refs(items, test)
        lines.append(Line(group, label, points, points if refs else 0, refs, '' if refs else missing))

    lines.append(Line('Checked', 'A checkable figure is in the deck', 10, 10 if claims else 0,
                      tuple(c.ref for c in claims),
                      '' if claims else 'No figure in the evidence could be compared with a public source.'))
    verified = [c for c in claims if c.status == 'VERIFIED']
    earned = round(20 * len(verified) / len(claims)) if claims else 0
    lines.append(Line('Checked', 'Figures independently verified', 20, earned, tuple(c.ref for c in verified),
                      '' if earned == 20 else (
                          f'{len(verified)} of {len(claims)} checkable figures were independently verified.'
                          if claims else 'Nothing was independently verified: no figure was available to check.')))
    return Readiness(tuple(lines))


def render(readiness, next_evidence=''):
    """The stored section text. "Score: NN/100" stays first so readiness_score parses it."""
    out = [f'Score: {readiness.score}/100', f'What this measures: {MEASURES}', '', 'How it is calculated:']
    group = None
    for line in readiness.lines:
        if line.group != group:
            group = line.group
            subtotal = sum(l.earned for l in readiness.lines if l.group == group)
            possible = sum(l.points for l in readiness.lines if l.group == group)
            out.append(f'{group}: {subtotal} of {possible}')
        cite = f" [{', '.join(line.refs)}]" if line.refs and line.earned else ''
        detail = '' if line.met else f' — {line.missing}'
        out.append(f'• {line.label}: {line.earned}/{line.points}{cite}{detail}')
    present = [l.label for l in readiness.lines if l.earned]
    missing = [l.label for l in readiness.lines if not l.met]
    out += ['', 'Present: ' + ('; '.join(present) if present else 'none of the rubric items.'),
            'Missing or unchecked: ' + ('; '.join(missing) if missing else 'nothing in the rubric.')]
    if next_evidence:
        out += ['', f'Next evidence to supply: {next_evidence}']
    return '\n'.join(out)


_NEXT = re.compile(r'next\s+evidence\s+to\s+supply\s*:\s*(.+)', re.I | re.S)


def next_evidence_line(model_text):
    """The model's one-sentence "Next evidence to supply", if it wrote one."""
    match = _NEXT.search(model_text or '')
    if match:
        return ' '.join(match.group(1).split())
    text = ' '.join((model_text or '').split())
    return '' if not text or re.search(r'\bscore\s*:', text, re.I) else text
