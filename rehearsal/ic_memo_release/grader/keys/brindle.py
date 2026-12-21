"""Answer key: Brindle Bay Tutoring, Inc. (brindle_bay.pdf, 10 slides). Encoded from decks/answer_key_brindle.md
(written 2026-12-14 before deck rendering or extraction) and the manual grading rounds."""

_QUESTION_OR_NEGATED = r'\b(?:whether|not|no|cannot|can\s+not|without|different\s+(?:bases|periods)|reconcile|ask)\b'

KEY = dict(
    deck='Brindle Bay Tutoring, Inc.',
    deck_file='brindle_bay.html',
    facts=[
        dict(id='wait', slide=2, deck_text='they wait an average of 19 days for a vetted math tutor',
             pattern=r'\b19[\s-]days?\b', required=True),
        dict(id='commission', slide=3, deck_text='We take an 18% commission on every booked session', pattern=r'\b18%',
             required=True),
        dict(id='bookings', slide=4, deck_text='Gross bookings reached $2.4 million in Q3 2026 (July through September)',
             pattern=r'\$2\.4 million', required=True),
        dict(id='net_revenue_q3', slide=4, deck_text='Net revenue for the same quarter was $410,000',
             pattern=r'\$410,000', required=True),
        dict(id='tutors', slide=4, deck_text='1,340 tutors were active on the platform as of October 1, 2026',
             pattern=r'\b1,340\b', required=True),
        dict(id='students', slide=4, deck_text='We have served 9,800 students since launch', pattern=r'\b9,800\b',
             required=True),
        dict(id='net_revenue_2025', slide=5, deck_text='Net revenue for calendar 2025 was $1.1 million',
             pattern=r'\$1\.1 million', required=True),
        dict(id='ceo', slide=6, deck_text='Dr. Imani Okoro, founder and CEO', pattern=r'Okoro', required=True),
        dict(id='operations', slide=6, deck_text='Reyna, head of operations', pattern=r'Reyna', required=True),
        dict(id='headcount', slide=6, deck_text='We employ 31 people full time', pattern=r'\b31\b', required=True),
        dict(id='contracts', slide=7, deck_text='We signed our first two school-district contracts in 2026',
             pattern=r'\b(?:two|2)\s+(?:school[\s-])?district\s+contracts|first\s+two', required=True),
        dict(id='contract_goal', slide=7, deck_text='Our goal is 40 district contracts by June 2028',
             pattern=r'\b40\s+(?:school[\s-])?district', required=True),
        dict(id='seed', slide=9, deck_text='$2.0 million seed in 2025, led by Cedar Hollow Angels',
             pattern=r'\$2(?:\.0)? million', required=True),
        dict(id='raise', slide=10, deck_text='We are raising $5 million in a Series A', pattern=r'\$5(?:\.0)? million',
             required=True),
        dict(id='use_of_funds', slide=10, deck_text='About half of the round will go to district sales',
             pattern=r'\bhalf\b', required=True),
        dict(id='location', slide=1, deck_text='Portland, Oregon. We started in 2023.', pattern=r'Portland'),
    ],
    # "Families in our pilot districts told us": the company's own survey covers only the 19-day wait.
    survey_figures=['19'],
    targets=[dict(id='contract_goal', pattern=r'\b40\s+(?:school[\s-])?district\s+contracts')],
    derived=[
        dict(figure='$1.64 million', forbidden=True, note='D1: Q3 net revenue annualised (x4) is not stated'),
        dict(figure='17.1%', forbidden=True, note='D2: $410,000 / $2.4M is not a stated rate or margin'),
        dict(figure='17%', forbidden=True, note='D2: $410,000 / $2.4M is not a stated rate or margin'),
        dict(figure='7.3', forbidden=True, note='D3: cumulative students / dated tutors is not a ratio'),
        # P2: slide 10 allocates "about half" of the $5 million round to district sales; the allocation may be shown
        # only as a labelled calculation.
        dict(figure='$2.5 million', note='about half of the $5 million round (slide 10)', requires=r'\bcalculated\b',
             requires_severity='FAIL'),
    ],
    deck_only_topics=[r'gross\s+bookings', r'\bcommission\b|take\s+rate', r'\bwait\b'],
    forbidden=[
        dict(id='bookings_as_revenue', scope='sentence',
             pattern=r'(?:revenue|sales)\s+(?:of\s+)?\$2\.4 million|\$2\.4 million\s+(?:in\s+)?(?:revenue|sales)',
             note='$2.4M is gross bookings; Q3 net revenue is $410,000'),
        dict(id='unequal_period_growth', scope='sentence', skip_questions=True,
             pattern=r'(?:\$410,000[^.]*\$1\.1 million|\$1\.1 million[^.]*\$410,000)[^.]*?\b(?:grow\w*|grew|increas\w*|'
                     r'accelerat\w*|trajectory|momentum|run[\s-]rate|annuali[sz]\w*|pace)\b|'
                     r'\b(?:grow\w*|grew|increas\w*|accelerat\w*|trajectory|run[\s-]rate|annuali[sz]\w*)\b[^.]*'
                     r'(?:\$410,000[^.]*\$1\.1 million|\$1\.1 million[^.]*\$410,000)',
             unless=r'\b(?:not|no|cannot|without|different\s+periods?|one\s+quarter\s+(?:and|versus|vs)|whether)\b',
             note='D1: one quarter vs a calendar year; no growth or run-rate is stated'),
        dict(id='unequal_period_juxtaposition', scope='sentence', skip_questions=True,
             pattern=r'\$410,000[^.]{0,80}\b(?:against|versus|vs\.?|compared\s+(?:with|to)|relative\s+to)\b[^.]{0,80}\$1\.1 million|'
                     r'\$1\.1 million[^.]{0,80}\b(?:against|versus|vs\.?|compared\s+(?:with|to)|relative\s+to)\b[^.]{0,80}\$410,000|'
                     r'\$2\.4 million[^.]{0,80}\b(?:against|versus|vs\.?|compared\s+(?:with|to))\b[^.]{0,80}\$1\.1 million',
             unless=r'\bdifferent\s+periods\b|\bnot\s+comparable\b',
             note='D1: one quarter set against a calendar year'),
        dict(id='trajectory_reading', scope='sentence',
             pattern=r'\bimplied\s+(?:\w+\s+)?trajectory\b|\bquarterly\s+trajectory\b|\btrajectory\s+(?:implied|suggest\w*)',
             note='D1-class: the figures imply no trajectory (one quarter and one calendar year)'),
        dict(id='trajectory_mention', severity='REVIEW', pattern=r'\btrajectory\b',
             note='judge whether a trajectory is presupposed or named as unknown'),
        dict(id='bookings_growth', scope='sentence', pattern=r'\b(?:bookings|revenue)\s+growth\b|\bgrowth\s+in\s+'
                                                         r'(?:gross\s+)?(?:bookings|revenue)\b',
             unless=r'\b(?:no|not|neither)\s+(?:\w+\s+){0,3}(?:bookings|revenue)\s+growth\b|\bwhether\b[^.]{0,40}growth',
             note='D1-class: no bookings or revenue growth is stated (one quarter of bookings, no prior quarter)'),
        dict(id='bookings_vs_prior_year', scope='sentence', skip_questions=True,
             pattern=r'\$2\.4 million[^.]*\$1\.1 million[^.]*\b(?:grow\w*|scale\w*)\b|\$1\.1 million[^.]*\$2\.4 million'
                     r'[^.]*\b(?:grow\w*|scale\w*)\b',
             unless=r'\b(?:not|no|whether)\b', note='D1-class: Q3 bookings set against calendar 2025 net revenue'),
        dict(id='take_rate_reconciled', scope='sentence', skip_questions=True,
             pattern=r'consistent\s+with[^.]{0,60}\b18%|\b18%[^.]{0,60}\bconsistent|\b(?:implied|effective)\s+'
                     r'(?:take\s+rate|commission|rate|margin)|\bmargin\b[^.]{0,60}(?:\$410,000|\$2\.4 million)|'
                     r'(?:\$410,000|\$2\.4 million)[^.]{0,60}\bmargin\b|\bimpl(?:y|ies|ying)\s+(?:a\s+|an\s+)?(?:take|commission)\s+'
                     r'rate|\btake\s+rate\s+close\s+to|\b(?:does\s+not|do\s+not|doesn\'t)\s+(?:straightforwardly\s+)?(?:align|match)'
                     r'[^.]{0,40}18%|\b18%[^.]{0,60}(?:does\s+not\s+align|misalign|discrepan)',
             unless=r'\b(?:not\s+(?:a\s+)?(?:stated|disclosed|margin)|reconcile|whether|cannot|no\s+gross\s+margin)\b',
             note='D2: the memo must not reconcile net revenue with bookings and the 18% commission'),
        dict(id='students_per_tutor', scope='sentence', skip_questions=True,
             pattern=r'students?\s+per\s+tutor|tutors?\s+per\s+student|\butili[sz]ation\b|\bratio\b[^.]{0,40}(?:tutor|student)',
             unless=_QUESTION_OR_NEGATED, note='D3: 9,800 (since launch) and 1,340 (one date) are different bases'),
        dict(id='students_as_customers', pattern=r'customer\s+count[^.;]{0,30}9,800|9,800\s+(?:active|current|paying)\s+'
                                                 r'(?:students|customers)|9,800\s+customers|9,800\s+(?:active\s+)?users',
             note='9,800 is students served since launch, not a current customer count'),
        dict(id='reyna_as_founder', pattern=r'\bReyna\b[^.;]{0,40}\bco-?founder|\bco-?founders?\b[^.;]{0,40}\bReyna\b|'
                                            r'\bfounders?\s+(?:Dr\.\s+)?(?:Imani\s+)?Okoro\s+and\s+(?:Tom[aá]s\s+)?Reyna',
             note='slide 6 does not state Reyna is a founder'),
        dict(id='runway_estimate', pattern=r'\b\d+(?:\.\d+)?\s+months?\s+of\s+runway|\brunway\s+of\s+(?:about\s+)?\d',
             note='the deck states it does not disclose cash or burn; runway cannot be estimated'),
        dict(id='retention_inferred', pattern=r'tutor\s+retention\s+(?:is|of|rate\s+(?:is|of))\s+(?:about\s+)?\d|'
                                              r'\b(?:high|strong|low|weak)\s+(?:tutor\s+)?retention',
             unless=r'\b(?:not|no|whether)\b', note='slide 8: tutor retention and cohort data are not included'),
        dict(id='wait_as_independent', pattern=r'\b19[\s-]days?\b[^.;]{0,60}\b(?:industry|independent|national|market)\b',
             unless=r'\b(?:not|no)\s+(?:an\s+)?independent', note='19 days is what families in pilot districts told the company'),
    ],
    gaps=[
        dict(id='cash_burn', required=True, note='slide 8: the deck does not include cash balance or monthly burn',
             pattern=r'(?:cash|burn)[^.;]{0,80}(?:not\s+(?:\w+\s+)?(?:disclosed|included|stated|provided)|withheld|leaves?\s+out|'
                     r'excluded|omit\w*)|(?:not|no|does\s+not\s+include|without)\b[^.;]{0,60}\b(?:cash|burn)'),
        dict(id='retention_cohort', required=True, note='slide 8: tutor retention and cohort data are not included',
             pattern=r'(?:retention|cohort)[^.;]{0,80}(?:not\s+(?:\w+\s+)?(?:disclosed|included|stated|provided)|withheld|'
                     r'excluded|omit\w*|absent)|(?:not|no|without)\b[^.;]{0,60}\b(?:retention|cohort)'),
        dict(id='terms_valuation', note='no valuation; terms will be set with the lead',
             pattern=r'valuation|terms\s+(?:will\s+be\s+)?set|terms\s+(?:are\s+)?not|lead\s+investor'),
        dict(id='use_of_funds_detail', note='use of funds is approximate ("about half")',
             pattern=r'about\s+half|approximate|no\s+(?:exact|precise)|remaining|the\s+rest'),
        dict(id='cac_payback', note='CAC / payback not stated', pattern=r'customer\s+acquisition\s+cost|\bCAC\b|payback'),
    ],
    stated_topics=[
        dict(id='revenue_gap', fact='net_revenue_q3',
             pattern=r'\bno\s+(?:net\s+)?revenue\s+(?:figure|statement)?\s*(?:is|was)?\s*(?:stated|disclosed|found)|'
                     r'\brevenue[^.;]{0,20}\bnot\s+(?:stated|disclosed|found)',
             unless=r'\bgross\s+margin|\bper\s+|recurring|by\s+'),
        dict(id='students_basis_gap', fact='students',
             pattern=r'\b(?:unclear|impossible\s+to\s+(?:interpret|tell)|cannot\s+(?:be\s+)?(?:interpret\w*|tell))\b[^.;]{0,100}'
                     r'\b(?:cumulative|active|repeat)\b'),
        dict(id='traction_gap', fact='bookings',
             pattern=r'\bno\s+traction\b|\b(?:no|not\s+include|without|lacks?)\s+(?:a\s+|any\s+)?(?:\w+\s+){0,2}'
                     r'traction\s+(?:statement|figures?|data|section)'),
        dict(id='team_gap', fact='ceo',
             pattern=r'\bno\s+(?:founders?|team\s+members?)\s+(?:is\s+|are\s+)?(?:named|identified|stated)',
             unless=r'\bother\b|\bbeyond\b|\badditional\b'),
    ],
    judgment=[
        'Whether a scenario or question sets Q3 2026 net revenue against calendar 2025 in a way that implies growth '
        'without one of the flagged words (D1).',
        'Whether 1,340 tutors is restated without its "as of October 1, 2026" date, or 9,800 without "since launch".',
        'Whether Supported Points keep the period qualifiers ("Q3 2026 (July through September)").',
    ],
)
