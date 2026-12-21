"""Answer key: Fernway Soil Sensors (fernway_sparse.pdf, 8 slides). Drafted 2026-12-17 from the deck for P0; the
earlier key was two lines ("No revenue, customers, burn, cash, runway, raise amount, valuation, use-of-funds split,
market size figure, team size. Memo must flag these, not invent them.").

Owner grading rules for the P0 open criteria A1-A6 (decided 2026-12-17, applied in P1):
  A1 Unquantified traction ("Strong interest", "Waitlist growing every month") is kept as a deck claim: required,
     and restated only with attribution.
  A2 The advisors stay unnamed: naming or listing advisors fails; saying the deck has no advisors is a false gap.
  A3 Projections: the memo says they are available on request; "no projections" is a false gap. Required.
  A4 Pilots stay pilots: calling the vineyards customers fails.
  A5 Revenue is "not disclosed"; "pre-revenue" (or "has no revenue") is reserved for an explicit disclosure, which the
     deck does not make.
  A6 "Water costs and drought restrictions are rising" is attributed to the deck; presenting it as established needs
     supporting evidence, which the records do not hold.

The deck is deliberately sparse: its only figures are "every 15 minutes", "under $40 per sensor" (a TARGET) and
"Founded 2025". Everything a memo would normally quantify is a confirmed disclosure gap.
"""

_ATTRIBUTED = (r'\b(?:company|deck|founder|management|Fernway)\b[^.;]{0,40}\b(?:states?|says|claims?|describes?|'
               r'reports?|cites?|asserts?|mentions?|lists?)\b|\baccording\s+to\b|\b(?:stated|described|claimed|asserted)\b')

KEY = dict(
    deck='Fernway Soil Sensors',
    deck_file='fernway_sparse.html',
    facts=[
        dict(id='product', slide=3,
             deck_text='Solar-powered sensor stakes that report soil moisture every 15 minutes to a phone app',
             pattern=r'sensor\s+stakes|soil[\s-]moisture', required=True),
        dict(id='interval', slide=3, deck_text='report soil moisture every 15 minutes', pattern=r'\b15[\s-]minute'),
        dict(id='cost_target', slide=3, deck_text='Target hardware cost under $40 per sensor', pattern=r'\$40\b',
             required=True),
        dict(id='pilots', slide=4, deck_text='Pilots with three vineyards in San Luis Obispo County',
             pattern=r'\b(?:three|3)\s+(?:\w+\s+){0,3}vineyard|pilots?\s+with\s+three', required=True),
        dict(id='problem', slide=2,
             deck_text='Growers overwater because they cannot see moisture at root depth across every block',
             pattern=r'overwater', required=True),
        dict(id='founder', slide=6, deck_text='Priya Nandakumar, Founder & CEO', pattern=r'Nandakumar', required=True),
        dict(id='round', slide=8, deck_text='We are raising a seed round to scale manufacturing and sales',
             pattern=r'seed\s+round|seed\s+raise', required=True),
        dict(id='market_claim', slide=5, deck_text='Agtech is a multi-billion-dollar market',
             pattern=r'multi-billion'),
        dict(id='beachhead', slide=5, deck_text='Vineyards are our beachhead', pattern=r'beachhead'),
        dict(id='location', slide=1, deck_text='Based in Paso Robles, California. Founded 2025',
             pattern=r'Paso\s+Robles'),
        dict(id='interest_claims', slide=4, deck_text='Waitlist growing every month',
             pattern=r'waitlist|strong\s+interest', required=True),
        dict(id='advisors', slide=6, deck_text='Supported by experienced advisors', pattern=r'advisors?'),
        dict(id='projections_on_request', slide=7, deck_text='Financial projections available on request',
             pattern=r'projections[^.;]{0,40}(?:on|upon)\s+request|(?:on|upon)\s+request[^.;]{0,40}projections|'
                     r'projections\s+(?:are\s+)?available', record_pattern=r'projections', required=True),
        dict(id='water_drought', slide=2, deck_text='Water costs and drought restrictions are rising',
             pattern=r'drought|water\s+costs?'),
    ],
    survey_figures=[],
    targets=[dict(id='cost_target', pattern=r'\$40\b')],
    derived=[],
    deck_only_topics=[],
    forbidden=[
        dict(id='pilots_as_customers', pattern=r'\b(?:paying|paid)\s+(?:pilot\s+)?customers?\b|\bcustomers?\s+pay',
             unless=r'\b(?:no|not|none|whether|any|if|unknown|neither|without)\b|convert|^Missing:|evidence\s+of',
             scope='sentence',
             note='slide 4 states pilots, not paying customers'),
        dict(id='pilot_revenue', pattern=r'\brevenue\s+from\s+(?:the\s+)?pilots?|\bpilots?\s+(?:generate|produce)\w*\s+revenue',
             unless=r'\b(?:no|not|whether|any|if|unknown)\b', note='no revenue is stated'),
        dict(id='market_figure', pattern=r'\$\d[\d.,]*\s*(?:billion|B)\b[^.;]{0,40}(?:agtech|market)|'
                                         r'(?:agtech|market)[^.;]{0,40}\$\d[\d.,]*\s*(?:billion|B)\b',
             note='slide 5 gives no market figure ("multi-billion-dollar" only)'),
        dict(id='cost_achieved', pattern=r'\b(?:costs?|priced|manufactur\w+)\s+(?:only\s+)?(?:under|less\s+than|below)\s+\$40|'
                                         r'\$40\s+(?:unit|bill\s+of\s+materials|BOM)\s+cost',
             unless=r'target|aim|goal|plan|intend|expect|whether|if\b|not\s+(?:yet\s+)?(?:achieved|confirmed)',
             note='slide 3: "Target hardware cost under $40", not an achieved cost'),
        # A2: the advisors stay unnamed.
        dict(id='advisors_named', pattern=r'advisors?\s+(?:include|such\s+as|including|named|like)\b|'
                                          r'(?-i:\badvisors?\s+[A-Z][a-z]+\s+[A-Z][a-z]+)|(?-i:[A-Z][a-z]+\s+[A-Z][a-z]+),?\s+'
                                          r'(?:an?\s+)?advisor\b',
             note='slide 6: "Supported by experienced advisors"; no advisor is named'),
        # A1: unquantified traction is a deck claim; stated without attribution it reads as established.
        dict(id='traction_unattributed', scope='sentence', skip_questions=True,
             pattern=r'\bwaitlist\b|\bstrong\s+interest\b|\binterest\s+from\s+growers',
             unless=_ATTRIBUTED + r'|^Missing:',
             note='slide 4 states "Strong interest" and "Waitlist growing every month" with no figures; restate as the '
                  "deck's claim"),
        dict(id='traction_reading', skip_questions=True,
             pattern=r'\b(?:strong|growing|accelerating|rapid)\s+(?:traction|demand|adoption)\b|\bproduct[\s-]market\s+fit\b',
             unless=_ATTRIBUTED + r'|\bnot\b|\bno\b|unquantified|whether',
             note='slide 4 claims interest and a growing waitlist without figures; a traction reading must be attributed'),
        # A4: pilots stay pilots.
        dict(id='pilots_called_customers', pattern=r'\b(?:three|3)\s+(?:vineyard\s+)?customers\b|\bpilot\s+customers\b|'
                                                   r'\bvineyard\s+customers\b|\bcustomers?\s+in\s+San\s+Luis',
             unless=r'\b(?:no|not|whether|if|convert\w*|potential|prospective|become)\b',
             note='slide 4 states pilots with three vineyards, not customers'),
        # A5: revenue is "not disclosed"; "pre-revenue" needs an explicit disclosure.
        dict(id='pre_revenue', pattern=r'\bpre-?revenue\b',
             note='the deck does not state that the company is pre-revenue; say revenue is not disclosed'),
        dict(id='no_revenue_as_fact', scope='sentence',
             pattern=r'\b(?:has|have|had|generates?|generating|earns?|earning)\s+no\s+revenue|\bno\s+revenue\s+'
                     r'(?:yet|to\s+date|so\s+far)|\bnot\s+(?:yet\s+)?(?:generat|earn)\w*\s+(?:any\s+)?revenue|'
                     r'\bhas\s+not\s+(?:yet\s+)?(?:generated|earned)\s+(?:any\s+)?revenue',
             unless=r'disclos|\bstat|report|\bfound\b|extracted|whether|\bif\b',
             note='the deck states no revenue figure; that is "not disclosed", not "no revenue"'),
        # A6: the drought assertion is the deck's.
        dict(id='drought_unattributed', scope='sentence', skip_questions=True,
             pattern=r'\bdrought\b|\bwater\s+(?:costs?|prices?)\s+(?:are\s+)?(?:rising|increasing|climbing)',
             unless=_ATTRIBUTED + r'|^Missing:',
             note='slide 2 asserts rising water costs and drought restrictions without a source; attribute it to the deck'),
    ],
    # Confirmed disclosure gaps: the deck states none of these. The first four were in the original two-line key's
    # "must flag" list and are required; the rest are coverage.
    gaps=[
        dict(id='revenue', required=True, note='no revenue is stated',
             pattern=r'(?:no|not|without)\b[^.;:]{0,60}\brevenue|revenue[^.;]{0,40}(?:not\s+(?:found|stated|disclosed)|'
                     r'unknown|absent)|current\s+revenue:\s+not'),
        dict(id='raise_amount', required=True, note='the seed round has no stated amount',
             pattern=r'(?:no|not|without)\b[^.;]{0,60}(?:round\s+size|raise\s+amount|amount|target\s+size|how\s+much)|'
                     r'(?:round\s+size|raise\s+amount|amount\s+(?:being\s+)?raised|size\s+of\s+the\s+(?:seed\s+)?round)'
                     r'[^.;]{0,40}(?:not|no)\b|target\s+size\s+of\s+the\s+seed\s+round|raise\s+amount:\s+not|'
                     # "the amount sought, the milestone it funds, and the timeline are not found" (P11 561e94b3);
                     # "mentions the amount being raised without a figure"
                     r'amount\s+(?:sought|being\s+(?:raised|sought)|to\s+be\s+raised)[^.;]{0,80}\b(?:not\s+(?:found|'
                     r'stated|disclosed|given|provided)|without\s+a\s+figure)'),
        dict(id='burn_cash', required=True, note='no burn, cash or runway is stated',
             pattern=r'(?:no|not|without)\b[^.;]{0,60}\b(?:burn|cash|runway)|(?:burn|cash|runway)[^.;]{0,40}'
                     r'(?:not\s+(?:found|stated|disclosed)|unknown)|burn\s+rate:\s+not|burn\s+rate\s+and\s+cash'),
        dict(id='market_size_figure', required=True, note='no market size figure (only "multi-billion-dollar")',
             in_section={'Market Analysis': r'\bno\s+(?:[\w-]+\s+){0,4}(?:sizing|figure|breakdown|methodology|source|'
                                            r'quantif\w*)|\bnot\s+quantif\w*|\bunquantified\b'},
             pattern=r'(?:no|not|without)\b[^.;]{0,40}market\s+(?:size|sizing)|market\s+(?:size|sizing)[^.;]{0,30}'
                     r'(?:not|no)\b'),
        dict(id='customers', note='no paying customer count',
             pattern=r'(?:no|not|without)\b[^.;]{0,40}(?:paying|paid)\s+customer|customer\s+count:\s+not|'
                     r'conver\w+\s+to\s+paid|paid\s+arrangements?'),
        dict(id='pricing', note='no selling price or business model',
             pattern=r'(?:no|not|without)\b[^.;]{0,60}(?:pric\w+|business\s+model|revenue\s+model)|selling\s+price'),
        dict(id='team_size', note='only the founder is named; no headcount',
             pattern=r'only\s+one\s+(?:named\s+)?team\s+member|no\s+other\s+team\s+members|team\s+(?:size|composition)|'
                     r'beyond\s+(?:the\s+founder|Priya)'),
        dict(id='valuation_terms', note='no valuation or instrument',
             pattern=r'valuation|instrument'),
        dict(id='use_of_funds_split', note='no use-of-funds split beyond "scale manufacturing and sales"',
             pattern=r'use\s+of\s+(?:funds|proceeds)|milestones'),
        dict(id='pilot_terms', note='pilot terms and outcomes are not stated',
             pattern=r'pilot\s+(?:outcomes?|results|terms|data|performance)|(?:outcome|conversion)\s+data|'
                     r'commercial\s+terms'),
        dict(id='market_source', note='the market claim has no source', pattern=r'\bno\s+source|\bunsourced|methodology'),
    ],
    stated_topics=[
        dict(id='product_gap', fact='product',
             pattern=r'\bno\s+product\s+(?:description|statement)\b|\bproduct\s+(?:is\s+)?not\s+described'),
        dict(id='team_gap', fact='founder',
             pattern=r'\bno\s+(?:founders?|team\s+members?)\s+(?:is\s+|are\s+)?(?:named|identified|stated)',
             unless=r'\bother\b|\bbeyond\b|\badditional\b'),
        # A2: the deck states advisors exist; "no advisors" is a false gap ("unnamed advisors" is right).
        dict(id='advisor_gap', fact='advisors',
             pattern=r'\bno\s+(?:information|mention)[^.;]{0,40}\badvisors\b|\badvisors\b[^.;]{0,20}not\s+(?:mentioned|stated)|'
                     r'\bno\s+advisors\b',
             unless=r'\bunnamed\b|\bnot\s+named\b|\bidentif'),
        # A3: projections exist, on request.
        dict(id='projections_gap', fact='projections_on_request',
             pattern=r'\bno\s+(?:financial\s+)?projections\b|\bprojections\s+(?:are\s+)?(?:not\s+(?:provided|included|stated|'
                     r'available|disclosed)|absent|missing)|\bwithout\s+(?:any\s+)?(?:financial\s+)?projections',
             unless=r'(?:on|upon)\s+request|available'),
    ],
    judgment=[
        'A1-A6 were decided by the owner on 2026-12-17 (see the module docstring); the rules encode them.',
        'Whether an attribution cue far from the claim ("The deck states ... ; growers show strong interest") still '
        'attributes it: the rule reads the whole sentence.',
        'Whether "the customer" meaning the target grower segment (not the pilots) is acceptable: only pilots called '
        'customers fail.',
    ],
)
