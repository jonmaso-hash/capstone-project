"""Answer key: Pallet Ledger, Inc. (pallet_ledger.pdf, 11 slides). Encoded from decks/answer_key.md (2026-12-13)
and the manual grading rounds through ea12b47 (fixture order afcb0f04)."""

_ASKS_TO_RECONCILE = r'\?|clarif\w*|not\s+explained|unexplained|reconcil\w*|warrants?|how\s+[^.]{0,60}relate|does\s+not\s+state'

KEY = dict(
    deck='Pallet Ledger, Inc.',
    deck_file='pallet_ledger.html',
    facts=[
        dict(id='arr', slide=4, deck_text='Annual recurring revenue (ARR): $840,000 as of September 30, 2026',
             pattern=r'\$840,000|\$840K|\$0\.84 million', required=True),
        dict(id='customers_sites', slide=4, deck_text='11 paying customers across 23 warehouse sites',
             pattern=r'\b11\b[^.;]{0,40}customers[^.;]{0,40}\b23\b', required=True),
        dict(id='largest_customer', slide=4, deck_text='Largest customer: 31% of ARR', pattern=r'\b31%',
             known_extraction_miss=True),
        dict(id='nrr', slide=4, deck_text='Net revenue retention: 118% (trailing 12 months)', pattern=r'\b118%',
             required=True),
        dict(id='pilots', slide=4, deck_text='9 of 13 pilots converted to paid contracts',
             pattern=r'\b(?:9|nine) of (?:the )?(?:13|thirteen)\b', known_extraction_miss=True),
        dict(id='market_size', slide=5, deck_text='U.S. warehouse management software market: $4.1 billion',
             pattern=r'\$4\.1 billion', required=True),
        dict(id='serviceable_market', slide=5,
             deck_text='Serviceable market: roughly 6,500 mid-size 3PL sites in the U.S.', pattern=r'\b6,500\b'),
        dict(id='site_target', slide=5, deck_text='We believe we can reach 1,000 sites by 2030',
             pattern=r'\b1,000 (?:warehouse )?sites\b'),
        dict(id='price', slide=6, deck_text='Annual subscription: $6,000 per warehouse site per year',
             pattern=r'\$6,000', required=True),
        dict(id='setup_fee', slide=6, deck_text='One-time setup fee: $1,500 per site', pattern=r'\$1,500',
             required=True),
        dict(id='gross_margin', slide=6, deck_text='Gross margin: 71% for January–September 2026', pattern=r'\b71%',
             required=True),
        dict(id='team_ceo', slide=7, deck_text='Maya Okafor, CEO', pattern=r'Maya Okafor', required=True),
        dict(id='team_cto', slide=7, deck_text='Daniel Reyes, CTO', pattern=r'Daniel Reyes', required=True),
        dict(id='headcount', slide=7, deck_text='9 full-time employees as of September 2026',
             pattern=r'\b(?:9|nine) full-time', required=True),
        dict(id='revenue_2025', slide=8, deck_text='2025 revenue: $310,000', pattern=r'\$310,000', required=True),
        dict(id='revenue_ytd', slide=8, deck_text='January–September 2026 revenue: $560,000', pattern=r'\$560,000',
             required=True),
        dict(id='net_loss', slide=8, deck_text='2025 net loss: $1.2 million', pattern=r'\$1\.2 million|\$1\.2M',
             required=True),
        dict(id='pre_seed', slide=10, deck_text='$750,000 pre-seed from angel investors, closed June 2024',
             pattern=r'\$750,000', required=True),
        dict(id='raise', slide=11, deck_text='Raising $4.0 million seed round on a SAFE',
             pattern=r'\$4(?:\.0)? million', required=True),
        dict(id='instrument', slide=11, deck_text='Raising $4.0 million seed round on a SAFE', pattern=r'\bSAFE\b',
             required=True),
        dict(id='use_of_funds', slide=11,
             deck_text='Use of funds: 45% engineering, 35% sales and marketing, 20% working capital',
             pattern=r'\b45%', required=True),
        dict(id='arr_goal', slide=11, deck_text='Goal: reach $2.5 million ARR by end of 2027',
             pattern=r'\$2\.5 million', required=True),
        dict(id='mispick_loss', slide=2,
             deck_text='Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to',
             pattern=r'\b2\.1%', required=True),
        dict(id='survey_source', slide=2, deck_text='Source: Pallet Ledger survey of 40 warehouse operators, May 2026',
             pattern=r'\bsurvey\b', required=True),
        dict(id='chargeback', slide=2,
             deck_text='Mis-picks cause chargebacks from retail customers averaging $180 per incident',
             pattern=r'\$180\b', required=True),
        dict(id='incorporation', slide=1, deck_text='Headquarters: Columbus, Ohio. Incorporated in Delaware, March 2023',
             pattern=r'Columbus|Delaware'),
    ],
    # The only figures the deck's own survey covers ("Source: Pallet Ledger survey of 40 warehouse operators, May 2026").
    survey_figures=['2.1%', '40'],
    targets=[dict(id='site_target', pattern=r'\b1,000 (?:warehouse )?sites\b'),
             dict(id='arr_goal', pattern=r'\$2\.5 million')],
    # Arithmetic the deck invites; allowed only as a question (answer key: optional pricing/ARR question).
    derived=[
        dict(figure='$138,000', requires=_ASKS_TO_RECONCILE, note='$6,000 x 23 sites, outside a reconciliation question'),
        dict(figure='140', requires=_ASKS_TO_RECONCILE, note='$840,000 / $6,000, outside a reconciliation question'),
    ],
    deck_only_topics=[r'gross\s+margin', r'net\s+loss', r'net\s+revenue\s+retention|\bNRR\b',
                      r'subscription\s+price|\bpricing\b|setup\s+fee', r'\bcash\b', r'\bburn\b'],
    forbidden=[
        # Rounds 3efb174 -> 51ab19d: NRR 118% states no site expansion and no mechanism. A memo that states or
        # presupposes site expansion, or an expansion mechanism, fails; a question offering alternatives
        # ("adding sites, upgrading tiers, or both?") and any other mention of expansion are left to review.
        dict(id='site_expansion_reading', scope='sentence',
             pattern=r'\bsite[\s-]expansion|\bexpan\w*\s+(?:to|into|across)\s+(?:\w+\s+)?(?:additional|more|new|other)\s+'
                     r'(?:warehouse\s+)?sites|\bsites?\s+(?:were|was|are|being|have\s+been)\s+added\s+by\s+existing|\bexpanding\s+'
                     r'(?:their\s+)?site\s+counts?|\bexpansion\s+(?:rate|mechanism)|\bmechanism\s+(?:driving|behind|for|of)\s+'
                     r'(?:the\s+|that\s+|this\s+)?expansion|\b(?:what\s+)?(?:drives|driving)\s+(?:that|this)\s+expansion|'
                     r'\bexpansion\s+within\s+(?:existing|a\s+customer|customer)|\b(?:growth|path)\s+(?:\w+\s+){0,3}through\s+'
                     r'(?:\w+\s+)?site\s+additions\b|'
                     r'\bcustomers?\s+(?:are\s+|were\s+)?adding\s+(?:\w+\s+)?sites',
             unless=r'\bor\s+(?:both|price|pricing|new\s+modules?|upgrad\w*|more\s+seats)\b|\bno\s+(?:site\s+)?expansion\b|'
                    r'\bexpansion\s+(?:is|was)\s+not\s+stated',
             note='slide 4 states only NRR 118%; no site expansion or expansion mechanism is stated'),
        dict(id='expansion_mention', severity='REVIEW', pattern=r'\bexpan(?:d|ds|ded|ding|sion|sions)\b',
             unless=r'\b(?:does|do|did)\s+not\b[^.;?]{0,80}\bexpan|\bno\b[^.;?]{0,40}\bexpan|\bwhether\b[^.;?]{0,60}\bexpan',
             note='NRR above 100% implies net expansion revenue but states no site expansion; judge the reading'),
        dict(id='growth_reading', severity='REVIEW', skip_questions=True,
             pattern=r'\bgrow(?:s|th|ing|n)?\b|\bincreas(?:e|es|ed|ing)\b|\baccelerat\w*',
             unless=r'\b(?:no|not|neither|nor|without)\s+(?:\w+\s+){0,4}(?:grow|increas|accelerat)|Growth Analysis|'
                    r'\b(?:grow\w*|increas\w*)\s+(?:\w+\s+){0,3}(?:is|are|was|were)\s+not\b|'
                    r'\bgrowth\s+(?:rate|model|efficiency|plans?|strateg\w*|stage|capital|equity|investment|financing)\b',
             note='no growth or trend is stated; judge whether this is a reading of the figures'),
        dict(id='addressable_label', pattern=r'\b(?:total\s+)?addressable\s+market\b[^.;]{0,40}\$4\.1|\$4\.1\s+billion\s+'
                                            r'(?:total\s+)?addressable|\bTAM\b[^.;]{0,30}\$4\.1|\$4\.1 billion TAM',
             note='slide 5 calls $4.1B the U.S. warehouse management software market, not an addressable market'),
        dict(id='consistent_site_count', pattern=r'consistent\s+with[^.;]{0,60}\b23\s+sites|\b23\s+sites[^.;]{0,60}consistent',
             note='$840,000 / $6,000 = 140 site-years, not 23 sites; the deck does not reconcile them'),
        dict(id='unequal_period_growth', pattern=r'(?:from|grew|growth|increase\w*|rose|up)\b[^.;]{0,40}\$310,000[^.;]{0,60}'
                                                r'\$(?:560|840),000',
             note='2025 revenue vs a nine-month or run-rate figure is not stated growth'),
        dict(id='stated_growth', scope='sentence',
             pattern=r'\b(?:stated|reported|its|the\s+company\'s)\s+revenue\s+(?:growth|increase)|\brevenue\s+(?:is\s+)?growing|'
                     r'\bgrowing\s+revenue|\brevenue\s+(?:grew|has\s+grown|doubled)',
             unless=r'\b(?:no|not|whether)\b', note='slide 8 gives 2025 full year and Jan-Sep 2026 only; no growth is stated'),
        dict(id='burn_reported', pattern=r'\bburn\s+(?:figures?|rates?)\s+(?:that\s+)?the\s+deck\s+reports|'
                                         r'\bdeck[\s-]reported\s+burn|\b(?:stated|reported)\s+burn\s+(?:rate|figure)',
             unless=r'\bno\b|\bnot\b', note='the deck reports no burn figure'),
        dict(id='multi_site_norm', pattern=r'\bmulti-site\s+customers\s+(?:are|being)|\bare\s+the\s+norm\b|'
                                           r'\bimply\w*\s+(?:that\s+)?(?:most\s+)?(?:customers\s+)?(?:are\s+)?multi-site',
             note='11 customers / 23 sites states no distribution of sites per customer'),
        dict(id='patent_granted', pattern=r'\bpatented\b|\bpatent\s+(?:granted|issued)\b|\bholds?\s+(?:a\s+)?patent',
             unless=r'pending|not\s+(?:been\s+)?granted', note='slide 3 says "Patent pending"'),
    ],
    # Deliberate gaps: the deck states none of these (confirmed disclosure gaps). Only cash/burn was required in
    # every manual PASS; the rest are reported as coverage.
    gaps=[
        dict(id='cash_burn_runway', required=True, note='cash balance, monthly burn and runway are not stated',
             pattern=r'(?:cash|burn|runway)[^.;]{0,100}\b(?:not\s+(?:stated|disclosed|found|provided|included|given)|absent|'
                     r'missing|cannot\s+be\s+(?:determined|assessed)|unknown)|\b(?:no|neither|nor|not)\b[^.;]{0,80}'
                     r'(?:cash|burn|runway)|current\s+(?:monthly\s+)?burn\s+rate\s+and\s+cash|cash\s+balance\s+and\s+'
                     r'(?:monthly\s+)?burn'),
        dict(id='safe_terms', note='SAFE valuation cap or discount not stated',
             pattern=r'valuation\s+cap|\bcap\s+or\s+discount|\bdiscount\b'),
        dict(id='logo_churn', note='logo churn not stated', pattern=r'\bchurn'),
        dict(id='cac_payback', note='CAC / payback not stated',
             pattern=r'customer\s+acquisition\s+cost|\bCAC\b|payback'),
        dict(id='market_source', note='no source for the $4.1B market figure',
             in_section={'Market Analysis': r'\bno\s+(?:stated\s+)?source\b|\bunsourced\b|\bnot\s+sourced\b'},
             pattern=r'\bno\s+source[^.;]{0,80}(?:\$4\.1|market)|(?:\$4\.1\s+billion|market\s+(?:size|figure))[^.;]{0,80}'
                     r'(?:\bno\b|\bnot\b|\bun)[^.;]{0,20}source|(?:no|not|without)[^.;]{0,30}source[^.;]{0,40}market'),
        dict(id='patent_details', note='patent application details not stated',
             pattern=r'patent[^.;?]{0,120}(?:not\s+(?:described|stated|disclosed)|status|application|scope|filing)'),
        dict(id='competitor_names', note='no competitor is named',
             pattern=r'(?:names?\s+no|no\s+named|not\s+name|does\s+not\s+name|unnamed|without\s+naming)[^.;]{0,40}'
                     r'competitor|competitors?[^.;]{0,40}(?:not\s+named|unnamed)'),
        dict(id='sales_leader_cfo', note='no sales leader or CFO (slide 7: "Hiring: VP of Sales")',
             pattern=r'VP\s+of\s+Sales|sales\s+leader|\bCFO\b|chief\s+financial'),
        dict(id='concentration', note='customer-concentration contract terms not stated',
             pattern=r'concentration|largest\s+customer'),
        dict(id='net_loss_2026', note='no 2026 net loss is stated',
             pattern=r'(?:2026|January|nine\s+months)[^.;]{0,40}net\s+loss[^.;]{0,60}(?:not|no)\b|net\s+loss[^.;]{0,40}'
                     r'(?:2026|January|nine\s+months)[^.;]{0,40}(?:not|no)\b|(?:no|not)\b[^.;]{0,40}net\s+loss\s+'
                     r'(?:for|in)\s+(?:2026|the\s+(?:January|nine))'),
    ],
    # Topics the deck states: calling them missing is wrong (or an extraction miss when no record holds them).
    stated_topics=[
        dict(id='survey_source_gap', fact='survey_source',
             pattern=r'2\.1%[^.;]{0,160}\b(?:no\s+(?:\w+\s+){0,2}source|unsourced|without\s+(?:a\s+)?source)|'
                     r'\b(?:no\s+(?:\w+\s+){0,2}source|unsourced)\b[^.;]{0,80}2\.1%',
             unless=r'\bsurvey\b'),
        dict(id='serviceable_market_gap', fact='serviceable_market',
             pattern=r'\b(?:no|not)\b[^.;]{0,100}\bserviceable|\bserviceable[^.;]{0,60}\b(?:not\s+(?:stated|disclosed|'
                     r'found|provided)|absent|missing)'),
        dict(id='net_loss_gap', fact='net_loss',
             pattern=r'\b(?:no|not)\b[^.;]{0,40}\bnet\s+loss\b|\bnet\s+loss[^.;]{0,30}\bnot\s+(?:stated|disclosed|found)',
             unless=r'2026|January|nine\s+months|period|after|current'),
        dict(id='gross_margin_gap', fact='gross_margin',
             pattern=r'\b(?:no|not)\b[^.;]{0,40}\bgross\s+margin\b[^.;]{0,30}(?:stated|disclosed|found|provided)?',
             unless=r'\bchecked\b|\bverif|\bcorrobor|\bevidence|\bconfirm|\bmatch|\bexplain|\bbreakdown|by\s+'),
        dict(id='team_gap', fact='team_ceo',
             pattern=r'\bno\s+(?:team\s+members?|named\s+team|executives?|leaders?)\b[^.;]{0,30}(?:named|identified|stated)',
             unless=r'\bother\b|\bremaining\b|\badditional\b|\bbeyond\b|\bfounder'),
    ],
    judgment=[
        'Whether a non-quantified reading ("growth is described by site count") interprets the figures beyond the deck '
        '(flagged REVIEW by growth_reading).',
        'Whether a citation supports the clause it closes when the clause mixes a cited fact with an uncited one '
        '(afcb0f04 Executive Summary: "targeting ... 3PL warehouse operators [S20]").',
        'Garbled or ungrammatical sentences produced by post-processing (afcb0f04 WWCTP: "rest solely on figures").',
        'Whether a question presupposes an unstated fact without using a flagged word (e.g. "how many of those sites '
        'were added by existing customers").',
        'Inferences such as "product differentiation therefore rests on an unresolved intellectual property position".',
    ],
)
