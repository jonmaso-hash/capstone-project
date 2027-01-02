"""Annual income-statement figures read from the submitted page text.

Pure parsing: no model call, no network, no company-specific values. A figure
qualifies only when its page carries an income statement or profit and loss
title, identifies the currency and units, and states a completed annual
period for each column. A prose sentence that names the statement, a
quarterly table, a deferred-revenue balance or a row whose column count does
not match the header never becomes revenue.

Each figure keeps its line item, entity and any stated consolidation scope, period,
currency, scale and source page, so a report can show where it came from.
"""
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from itertools import groupby, islice

from django.utils import timezone

from .deck_lines import SLIDE_HEADING, SLIDE_TITLE
from .financial_metrics import CURRENCY_CODES, CURRENCY_SYMBOLS
from .utils import split_pages

STATEMENT_TITLES = {
    'STATEMENTOFOPERATIONS': 'Statement of Operations',
    'STATEMENTSOFOPERATIONS': 'Statements of Operations',
    'STATEMENTOFINCOME': 'Statement of Income',
    'STATEMENTSOFINCOME': 'Statements of Income',
    'STATEMENTOFEARNINGS': 'Statement of Earnings',
    'STATEMENTSOFEARNINGS': 'Statements of Earnings',
    'INCOMESTATEMENT': 'Income Statement',
    'PROFITANDLOSS': 'Profit and Loss',
    'PROFITLOSS': 'Profit and Loss',
    'PROFITANDLOSSSTATEMENT': 'Profit and Loss Statement',
    'PROFITLOSSSTATEMENT': 'Profit and Loss Statement',
    'PL': 'P&L',
}

SCALE_FACTORS = {
    'dollars': Decimal(1), 'thousands': Decimal(10) ** 3, 'millions': Decimal(10) ** 6, 'billions': Decimal(10) ** 9,
}

# Row labels, compared after lower-casing and collapsing spaces. Exact labels
# only: "net sales by reportable segment" or "deferred revenue" never match.
ROW_LABELS = {
    'net_sales': ('total net sales', 'net sales', 'total net revenues', 'net revenues', 'net revenue',
                  'total revenues', 'total revenue', 'total sales', 'total income', 'total for income',
                  'revenues', 'revenue'),
    'gross_margin': ('total gross margin', 'gross margin', 'gross profit'),
    'net_income': ('net income', 'net income (loss)', 'net (loss) income', 'net earnings', 'net loss'),
}
METRIC_NAMES = {'net_sales': 'Total net sales', 'gross_margin': 'Gross margin', 'net_income': 'Net income'}

_DEFERRED_REVENUE = re.compile(r'\b(?:deferred|unearned)\s+revenues?\b|\bcontract\s+liabilit', re.IGNORECASE)
_MONTHS = ('january february march april may june july august september october november december').split()
_MONTH_NUMBERS = {label: number for number, month in enumerate(_MONTHS, 1) for label in (month, month[:3])}
_MONTH_NUMBERS['sept'] = 9
# No \b before the month: PDF text runs columns together ("2026September 27,").
_MONTH = r'(?:' + '|'.join(_MONTH_NUMBERS) + r')\.?'
_PERIOD_END = re.compile(
    rf'(?<![A-Za-z])(?:(?P<month>{_MONTH})\s+(?P<day>\d{{1,2}})(?:,\s*|\s+)'
    rf'|(?P<day_first>\b\d{{1,2}})\s+(?P<month_last>{_MONTH})\s+)(?P<year>\d{{4}})',
    re.IGNORECASE,
)
_SHARED_YEAR = re.compile(r'\s*(?:,\s*(?:and\s+)?|and\s+)(\d{4})\b', re.IGNORECASE)
_ANNUAL_HEADER = re.compile(r'\b(?:fiscal\s+)?years?\s+ended\b|\btwelve\s+months\s+ended\b', re.IGNORECASE)
_CALENDAR_YEAR = re.compile(
    r'(?:for\s+)?Jan(?:uary)?\.?(?P<first_day>\s+1(?:,\s*(?P<first_year>\d{4}))?)?\s*[-–—]\s*'
    r'Dec(?:ember)?\.?(?P<last_day>\s+31,?)?\s+(?P<year>\d{4})', re.IGNORECASE,
)
_INTERIM_HEADER = re.compile(r'\b(?:three|six|nine)\s+months\s+ended\b|\bquarters?\s+ended\b', re.IGNORECASE)
_NON_HISTORICAL = re.compile(r'\b(?:project(?:ed|ions?)|forecasts?|pro\s+forma)\b', re.IGNORECASE)
_PLAN_HEADING = re.compile(r'\b(?:plans?|planned|estimat(?:e[ds]?|ion)|targets?|targeted|outlook)\b', re.IGNORECASE)
_SCALE_WORD = r'thousands|millions|billions'
_USD_WORD = r'(?:USD|U\.?S\.?\s+dollars?)'
_SHORT_UNIT = r'mm|k|m|b'
# A single M may mean thousands or millions. Recognize it as a unit
# marker below, but never give it a conversion factor.
_SHORT_SCALES = {'k': 'thousands', 'mm': 'millions', 'b': 'billions'}
_PARSED_SHORT_UNIT = '|'.join(_SHORT_SCALES)
_SCALES = (
    re.compile(
        rf'(?:(?:amounts|dollars|{_USD_WORD})\s+)?in\s+(?:{_USD_WORD}\s+)?'
        rf'(?P<scale>{_SCALE_WORD})(?:\s+of\s+(?:{_USD_WORD}|dollars))?'
        r'(?:,?\s+except (?:(?:number of shares, which are reflected in thousands, and |share and ))?'
        r'per[- ]share (?:amounts|data))?', re.IGNORECASE,
    ),
    re.compile(rf'{_USD_WORD}\s+(?P<scale>{_SCALE_WORD})', re.IGNORECASE),
    re.compile(rf'{_USD_WORD}\s*\(\s*(?P<scale>{_SCALE_WORD})\s*\)', re.IGNORECASE),
    re.compile(rf'(?P<scale>{_SCALE_WORD})\s+of\s+{_USD_WORD}', re.IGNORECASE),
    re.compile(rf'{_USD_WORD}\s+\$?\s*(?P<scale>{_PARSED_SHORT_UNIT})', re.IGNORECASE),
    re.compile(rf'{_USD_WORD}\s*\(\s*\$?\s*(?P<scale>{_PARSED_SHORT_UNIT})\s*\)', re.IGNORECASE),
)
_UNIT_MENTION = re.compile(
    r"\b(?:thousands?|millions?|billions?|hundreds?|trillions?)\b|"
    r"(?:\$|\bUSD\s*|[('’]\s*|\bin\s+)0{3,}s?\b"
    rf"|(?:\b{_USD_WORD}\b[\s:(/,-]*\$?|\$[\s:(/,-]*|\bin\s+)\s*(?:{_SHORT_UNIT})\b"
    rf"|\b(?:{_SHORT_UNIT})\b[\s:(/,-]*(?:{_USD_WORD}\b|\$)"
    r"|\bin\s+(?:USD\s+)?1,?000(?:s|\s+(?:of\s+)?dollars?)\b",
    re.IGNORECASE,
)
_WRAPPED_UNIT = re.compile(
    rf'^[ \t]*\((?:in\b|(?:amounts|dollars)\s+in\b|{_USD_WORD}\b|(?:{_SCALE_WORD})\b)[^()]{{1,220}}\)[ \t]*$',
    re.IGNORECASE | re.MULTILINE,
)
_SHARE_COUNT_HEADING = re.compile(
    r'(?:share counts?|(?:(?:basic|diluted)\s+)?(?:weighted[- ]average\s+)?(?:number of\s+)?'
    r'(?:(?:common|ordinary)\s+)?shares(?:\s+(?:outstanding|issued|used(?: in computing earnings per share)?))?'
    r'(?:\s*[-–—,:]?\s*(?:basic and diluted|basic|diluted))?)',
    re.IGNORECASE,
)
_SHARE_COUNT_UNIT = re.compile(rf'\(\s*in\s+(?:{_SCALE_WORD})\s*\)', re.IGNORECASE)
_USD = re.compile(rf'\b{_USD_WORD}\b|\bUS\$', re.IGNORECASE)
_FOREIGN_CURRENCY = re.compile(
    r'[€£¥]|\b(?:CA?|AU?)\$|\b(?:CAD|AUD|EUR|GBP|JPY|CNY|CHF|NZD|HKD|SGD|MXN|INR|'
    r'euros?|pounds\s+sterling|yen|renminbi|RMB|canadian\s+dollars|australian\s+dollars|swiss\s+francs)\b',
    re.IGNORECASE,
)
_NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?'
_MONEY_VALUE = re.compile(rf'(?:\({_NUMBER}\)|[-−]?{_NUMBER})')
_HAS_GROUPED_NUMBER = re.compile(r'\d{1,3},\d{3}')
_DASHES = {'—', '–', '-'}
_METRIC_BY_LABEL = {label: metric for metric, labels in ROW_LABELS.items() for label in labels}
_TABLE_SECTIONS = {
    'income', 'revenue', 'revenues', 'sales', 'net sales', 'cost of sales', 'cost of goods sold',
    'cost of revenue', 'operating expenses', 'expenses', 'other income', 'other expenses',
    'other income and expenses', 'other income/expense',
}
_TABLE_BOUNDARY = re.compile(
    r'\b(?:comparison|comparative|balance sheet|cash flows?|scenario|schedules?)\b|^(?:notes?|appendix)\b',
    re.IGNORECASE,
)
_PERCENT_HEADING = re.compile(r'%\s+of\s+(?:total\s+)?income\b', re.IGNORECASE)
_COLUMN_YEAR = r'(?:19|20)\d{2}'
_COLUMN_YEAR_VALUE = re.compile(_COLUMN_YEAR)
_COLUMN_YEAR_TOKEN = re.compile(
    rf"(?<![\w/])(?:\d{{1,2}}/\d{{1,2}}/(?P<date>{_COLUMN_YEAR}|\d{{2}})"
    rf"|FY\s*['’]?(?P<fiscal>{_COLUMN_YEAR}|\d{{2}})|(?P<year>{_COLUMN_YEAR})|(?P<short_actual>\d{{2}})(?=A\b))"
    r"(?:\s+actual|A)?(?![\w/])", re.IGNORECASE,
)
_COLUMN_YEAR_HINT = re.compile(rf"(?<!\d){_COLUMN_YEAR}(?!\d)|\bFY\s*['’]?\d{{2,4}}(?!\d)|\b\d{{2}}[AEPF]\b",
                               re.IGNORECASE)
_COLUMN_LABEL = re.compile(rf'\b(?:total|{_USD_WORD}|actuals?|years?|amounts?)\b|[\s:|,/–—-]', re.IGNORECASE)
_RELATIVE_YEAR = re.compile(
    r'\b(?P<relative>prior|previous|last|preceding|current|this)(?:\s+(?:fiscal\s+)?year)?\b',
    re.IGNORECASE,
)
_FORECAST_YEAR = re.compile(rf"(?<![\w/])(?:FY\s*['’]?(?:{_COLUMN_YEAR}|\d{{2}})|{_COLUMN_YEAR})[EPF]\b",
                            re.IGNORECASE)
_BUDGET_LABEL = re.compile(
    rf'^\s*(?:(?:FY\s*)?{_COLUMN_YEAR}\s+)?'
    r'(?:(?:annual|operating|financial|revenue|sales|capital)\s+)?'
    r'(?:budgets?\s*(?:$|[:$\d–—]|\b(?:for|revenue|sales|expenses)\b)|budgeted\s+(?:revenue|sales|expenses))',
    re.IGNORECASE,
)
_FORECAST_SUBJECT = r'(?:we|management|the company|our team)\s+(?:(?:now|currently)\s+)?'
# Ordinary statements of intent only become forecast cues when they lead into an amount.
_FORWARD_INTENT = (
    r'(?:(?:(?:am|is|are|was|were)\s+)?on\s+track\s+(?:for|to)\b'
    r'|(?:(?:(?:am|is|are|was|were)\s+)?(?:hop(?:e|es|ing)|intend(?:s|ing)?)\s+to'
    r'|(?:see|sees)\s+a\s+(?:clear\s+)?path\s+to)\b'
    r'(?=[^.;!?|\n]*?(?:(?:[$€£¥]|USD\b)[ \t]*\d|\b\d{1,3}(?:,\d{3})+\b'
    r'|\b\d+(?:\.\d+)?[ \t]*(?:thousand|million|billion|[kmb])\b)))'
)
_FORECAST_PREDICATE = (
    r'(?:(?:projects?|forecasts?)\b(?=\s+(?:[$€£¥\d]|(?:that|revenue|sales|ARR|MRR|growth|annual)\b))'
    rf'|(?:expects?|anticipates?|plans?\s+to|aims?\s+(?:to|for)|(?:could|may)\s+reach)\b|{_FORWARD_INTENT})'
)
_FUTURE_ACTION = (
    rf'{_FORECAST_SUBJECT}(?:{_FORECAST_PREDICATE}|(?:projects?|forecasts?)\b'
    r'|budgeted(?=\s+(?:[$€£¥]|\d|(?:annual\s+)?(?:revenue|sales|expenses)\b)))'
)
_FUTURE_STATEMENT = re.compile(rf'\b{_FUTURE_ACTION}', re.IGNORECASE)
_PROSPECTIVE_DETAIL = (
    rf'(?:{_FUTURE_ACTION}|{_FORECAST_PREDICATE}'
    rf'|(?:a\s+)?(?:sales\s+)?pipeline\s+of\s+[$€£¥]\s*\d'
    rf'|(?:a\s+)?[$€£¥]\s*{_NUMBER}\s+run[- ]rate\s+goals?\b)'
)
_PROSPECTIVE_CLAUSE = re.compile(_PROSPECTIVE_DETAIL, re.IGNORECASE)
_PROSPECTIVE_BREAK_PATTERN = rf',?\s+(?:and|but|while|whereas|with|including)\s+(?={_PROSPECTIVE_DETAIL})'
_PROSPECTIVE_BREAK = re.compile(_PROSPECTIVE_BREAK_PATTERN, re.IGNORECASE)
_FORWARD_WORDING = (
    r'(?:(?:will|should)\s+(?:be|reach|sell|grow|rise|earn|generate|bring|have|increase|achieve|hit|double|triple)\b'
    r'|(?:(?:is|are|was|were)\s+)?expected\s+to\b'
    rf'|(?:our|the)\s+goal\s+(?:is|of)\b|{_FORWARD_INTENT}|aims?\s+to\b'
    r'|(?:is\s+|are\s+)?(?:targeting|aiming\s+(?:for|to))\b)'
)
_FORWARD_CLAUSE = rf"(?:(?:we(?:\s+are|[’']re)?|the company|revenue|sales|earnings)\s+)?{_FORWARD_WORDING}"
_FORWARD_STATEMENT = re.compile(rf'\b{_FORWARD_WORDING}', re.IGNORECASE)
_NEXT_YEAR = re.compile(r'\bnext\s+(?:fiscal\s+|calendar\s+)?year\b', re.IGNORECASE)
_PROJECTION_TITLE = re.compile(
    r'^\s*(?:projected|forecast|pro forma)\s+(?:consolidated\s+)?'
    r'(?:income statement|statement of (?:income|operations)|profit\s*(?:and|&)\s*loss|p\s*&\s*l)\b',
    re.IGNORECASE | re.MULTILINE,
)
_FORECAST_HEADING_WORD = r'(?:forecasts?|projections?|outlook|targets?|goals?|plans?|budgets?|guidance|next\s+steps)'
_FORECAST_LABEL = rf'(?:(?:financial|revenue|sales|operating|earnings|growth)\s+)?{_FORECAST_HEADING_WORD}'
_FORECAST_SECTION = re.compile(_FORECAST_LABEL, re.IGNORECASE)
_ACTUAL_COLUMN_LABEL = r'(?:traction|customers|results|past performance|actuals?|historical(?: financials| results)?)'
_MERGED_FORECAST_SECTION = re.compile(
    rf'(?:{_ACTUAL_COLUMN_LABEL}\s+(?:(?:and|&)\s+)?{_FORECAST_LABEL}'
    rf'|{_FORECAST_LABEL}\s+(?:(?:and|&)\s+)?{_ACTUAL_COLUMN_LABEL})',
    re.IGNORECASE,
)
_HEADING_YEAR = re.compile(rf'(?<![\w$€£¥.,])(?:FY\s*)?(?P<year>{_COLUMN_YEAR})\b(?![,.]\d)', re.IGNORECASE)
_FORECAST_TARGET = re.compile(
    r'\b(?:(?:revenue|sales|earnings|growth|margin)\s+(?:targets?|guidance)|'
    r'(?:expected|planned)\s+(?:annual\s+)?(?:revenue|sales|earnings))\b', re.IGNORECASE,
)
_ACTUAL_RESULTS = re.compile(rf'^(?:(?:FY\s*)?{_COLUMN_YEAR}\s+)?(?:actuals?|historical)\b', re.IGNORECASE)
_ACTUAL_SECTION = re.compile(
    rf'(?:(?:FY\s*)?{_COLUMN_YEAR}\s+)?(?:actuals?|historical)(?:\s+(?:results|financials|performance))?\s*:?',
    re.IGNORECASE,
)
_HISTORICAL_HEADING = re.compile(
    rf'(?:(?:FY\s*)?(?P<year>{_COLUMN_YEAR})\b\s*)?'
    r'(?P<label>traction|customers|results|past performance)?',
    re.IGNORECASE,
)
_REALIZED_VERB = r'(?:sold|earned|generated|recorded|served|shipped|delivered|closed|signed|booked|raised|spent|received)\b'
_REALIZED_CLAUSE = (
    rf'(?:(?:in|during)\s+(?:FY\s*)?{_COLUMN_YEAR},?\s+)?'
    r'(?:(?:we|it|the company|our team)\s+)?'
    r'(?:(?:came in|finished)\s+(?:under|over|on)\s+budget\s+and\s+)?'
    rf'{_REALIZED_VERB}'
)
_REALIZED_RESULT = re.compile(
    rf'(?:{_REALIZED_CLAUSE}|(?:FY\s*)?{_COLUMN_YEAR}\s*:\s*[$€£¥]\s*{_NUMBER}\s+(?:sold|earned|generated)\b)',
    re.IGNORECASE,
)
# Accept explicit past-tense amounts in prose as well as dated actuals rows.
_REVENUE_ACTUAL = re.compile(
    rf"^(?!.*\b(?:if|assuming|scenario|would|could|should|might|(?:base|upside|downside)\s+case)\b)"
    rf"(?:(?:in|during)\s+(?:FY\s*)?{_COLUMN_YEAR},?\s+)?"
    rf"(?:(?:our\s+)?(?:(?:FY\s*)?{_COLUMN_YEAR}\s+)?(?:net\s+)?(?:revenue|sales)"
    rf"\s+(?:was|were|totaled|reached)\s+[$€£¥]\s*{_NUMBER}"
    rf"|[\w&'’.-]+(?:\s+[\w&'’.-]+){{0,5}}\s+(?:had|reported|posted)\s+[$€£¥]\s*{_NUMBER}"
    r"\s+(?:of|in)\s+(?:net\s+)?(?:revenue|sales)\b)",
    re.IGNORECASE,
)
_REVENUE_GROWTH = re.compile(
    rf'(?:our\s+)?(?:revenue|sales)\s+(?:grew|rose|increased)\s+from\s+\$\s*{_NUMBER}'
    rf'\s+in\s+(?:FY\s*)?(?P<earlier>{_COLUMN_YEAR})\s+to\s+\$\s*{_NUMBER}'
    rf'\s+in\s+(?:FY\s*)?(?P<later>{_COLUMN_YEAR})\.?', re.IGNORECASE,
)
_DESCRIPTIVE_TEXT = re.compile(r'^(?:we|it|the company)\s+(?:make|makes|manufacture|manufactures|build|builds)\b',
                               re.IGNORECASE)
_LEADING_AMOUNT_PERIOD = re.compile(
    rf'(?:^|[.;|])\s*(?P<period>(?:(?:in|during|for|as of)\s+)?(?:FY\s*)?(?P<year>{_COLUMN_YEAR})\b)'
    rf'|(?<![\w.,])(?P<label>(?:FY\s*)?(?P<label_year>{_COLUMN_YEAR})\s*:)',
    re.IGNORECASE,
)
_TRAILING_AMOUNT_PERIOD = re.compile(
    rf'^[^.;|!?]*?(?:\b(?:in|during|for|as of)\s+(?:FY\s*)?(?P<year>{_COLUMN_YEAR})\b(?!\s*:)'
    rf'|\(\s*(?:FY\s*)?(?P<parenthesized>{_COLUMN_YEAR})\s*\))',
    re.IGNORECASE,
)
_FRONTED_AMOUNT_PERIOD = re.compile(
    rf'^\s*(?P<start>In|During|For|As of)\s+(?:FY\s*)?{_COLUMN_YEAR}\b'
    rf'(?:\s*,|(?=\s+(?:{_FORECAST_SUBJECT}|{_REALIZED_VERB})))',
)
_SENTENCE_YEAR = re.compile(rf'^\s*[*•-]?\s*(?:in|during|for|as of)\s+(?:FY\s*)?(?P<year>{_COLUMN_YEAR})\b',
                            re.IGNORECASE)
_PROSE_SENTENCE_BREAK = re.compile(r'(?<=[.!?])(?<!\b[A-Z]\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bDr\.)\s+|\s*\|\s*')
_CLAUSE_BREAK = re.compile(r'(?<=[.;!?])\s+|\s*\|\s*')
_UNIT_PRICE_LABEL = r'(?:(?:average|selling|unit|per[- ]unit)\s+)*price'
_AMOUNT_LINK = re.compile(
    r'\b(?:at|for|to|from|worth|totaling|totalling|averaging|average of|of which)\s*$'
    rf'|\b(?:at|for)\s+(?:an?\s+)?{_UNIT_PRICE_LABEL}\s+of\s*$'
    rf'|\b(?:and|or|but)\s+(?:(?:we|it|the company|our team)\s+)?'
    rf'(?:(?:then|also|subsequently|later)\s+)?(?:{_REALIZED_VERB}|[a-z]+ed\b)'
    r'\s*(?:(?:a|an|about)\s+)*$'
    r'|\b(?:and|or|but)\s+(?:[a-z]+\s+){1,4}(?:was|were|totaled|reached|stood at)\s*$'
    r'|\b(?:and|or|but|with|including|representing|generating|at an average of)\b\s*(?:(?:a|an|about)\s+)*$',
    re.IGNORECASE,
)
_METRIC_MODIFIERS = r'(?:(?:annual|total|net|gross|operating|recurring)\s+)*'
_REVENUE_METRIC = rf'{_METRIC_MODIFIERS}(?:revenue|sales|ARR|MRR|bookings)'
_METRIC_NAME = rf'(?:{_REVENUE_METRIC}|{_METRIC_MODIFIERS}(?:EBITDA|pipeline|income|profit|loss|margin))'
_REVENUE_LABEL = re.compile(_REVENUE_METRIC, re.IGNORECASE)
_REVENUE_AMOUNT_PREFIX = re.compile(
    rf'\b{_REVENUE_METRIC}\s*(?:(?:of|was|were|totaled|totalled|reached)\s+|:\s*)?$',
    re.IGNORECASE,
)
_METRIC_PREDICATE = r'(?:was|were|totaled|totalled|reached)'
_METRIC_END = rf'(?:\s+(?:of|{_METRIC_PREDICATE}))?\s*:?\s*$'
_DETACHED_METRIC = re.compile(rf'\b{_METRIC_NAME}{_METRIC_END}', re.IGNORECASE)
_PROJECTED_METRIC = re.compile(
    rf'\b(?:(?:for|with|and|bringing)\s+)?'
    rf'(?:(?:projected|expected|planned|forecast(?:ed)?|targets?|targeted|goals?)(?:\s*:\s*|\s+){_METRIC_NAME}'
    rf'|{_METRIC_NAME}\s+(?:targets?|goals?|guidance)){_METRIC_END}',
    re.IGNORECASE,
)
_LINKED_ACTUAL_METRIC = re.compile(
    r'\s*(?:(?:[,:]\s*)?\b(?P<connector>for|with|and|bringing)\s+|(?P<punctuation>[,:])\s*)'
    rf'(?P<verb>(?:(?:we|it|the company|our team)\s+)?(?:(?:then|also)\s+)?'
    rf'(?:{_REALIZED_VERB}|had\b|reported\b|posted\b|incurred\b)\s+)?'
    rf'(?:(?:a|an|the|our|its)\s+)?(?P<metric>{_METRIC_NAME})'
    rf'(?:\s+(?:(?P<of>of)|(?P<predicate>{_METRIC_PREDICATE})))?\s*:?\s*$',
    re.IGNORECASE,
)
_ENDS_WITH_PERIOD = re.compile(
    rf'(?:\b(?:in|during|for|as of)\s+(?:FY\s*)?{_COLUMN_YEAR}|\(\s*(?:FY\s*)?{_COLUMN_YEAR}\s*\))$',
    re.IGNORECASE,
)
_FOLLOWING_FORWARD_PERIOD = re.compile(
    rf'\s*[,(-]?\s*(?:(?:in|by|during|for|as of)\s+)?'
    rf'(?:(?:next|(?:the\s+)?(?:coming|upcoming))\s+(?:fiscal\s+|calendar\s+)?year\b'
    rf'|(?:FY\s*)?(?P<year>{_COLUMN_YEAR})(?=[EPF]?\b))',
    re.IGNORECASE,
)
_FOLLOWING_FORECAST_LABEL = re.compile(
    r'[ \t]*(?:[\[(,–—-][ \t]*)?(?:targets?|goals?|planned|projected)\b'
    r'(?=[ \t]*(?:$|[.,;:!?)}\]/|]|\b(?:for|by|in|next)\b))',
    re.IGNORECASE,
)
_DATED_AMOUNT_DETAIL = re.compile(r'^\s*,?\s*(?:with|including|or|representing|an average of|averaging)\b'
                                  r'\s*(?:(?:a|an|about)\s+)*$',
                                  re.IGNORECASE)
_DANGLING_CLAUSE_LINK = re.compile(r'(?:[\s,:;]+(?:and|or|but|with|for|of|to|in|a|an)\b)+$', re.IGNORECASE)
_INLINE_FIGURE = re.compile(r'[$€£¥]\s*\d|\b\d{1,3}(?:,\d{3})+\b|\d\s*%|\b\d+(?:\.\d+)?\s*(?:thousand|million|billion)\b',
                             re.IGNORECASE)
_VALUATION_SENTENCE_BREAK = re.compile(
    rf'(?<=[.!?;])\s+|(?:,\s*|\s+(?:[–—]\s*)?)(?:(?:and|but|while|whereas)\s+)?(?={_FUTURE_ACTION})'
    rf'|(?:,\s*|,?\s+(?:and|but|while|whereas)\s+)(?={_FORWARD_CLAUSE})|{_PROSPECTIVE_BREAK_PATTERN}',
    re.IGNORECASE,
)
_BUDGET_AND_ACTUAL = re.compile(
    rf'^(?:(?:in|during)\s+(?:FY\s*)?{_COLUMN_YEAR},?\s+)?'
    rf'(?:we|management|the company|our team)\s+budgeted\s+[$€£¥]?\s*{_NUMBER}'
    r'(?:\s+(?:thousand|million|billion))?(?:\s+for\s+[\w -]+?)?'
    rf',?\s+(?:and|but)\s+(?P<actual>{_REALIZED_CLAUSE}.+)$',
    re.IGNORECASE,
)
_STATUS_COLUMN = re.compile(
    rf"(?<!\w)(?:FY\s*['’]?(?:{_COLUMN_YEAR}|\d{{2}})|{_COLUMN_YEAR})(?P<status>[AEPF])\b", re.IGNORECASE,
)
_AMOUNT_VALUE = rf'[ \t]*{_NUMBER}(?:[ \t]*%|[ \t]*(?:thousand|million|billion|mm|[kmb])\b)?\)?'
_TABLE_CELL = re.compile(rf'(?<![\w.,])(?:[–—-](?![\d$])|\(?[-−]?(?:US\$|\$)?{_AMOUNT_VALUE})(?![\w.,])',
                         re.IGNORECASE)
_PROSE_CURRENCY_CODE = '(?:' + '|'.join(sorted(CURRENCY_CODES | {'RMB'})) + ')'
_PROSE_CURRENCY_SYMBOL = '(?:' + '|'.join(
    re.escape(symbol) for symbol in sorted(CURRENCY_SYMBOLS.keys() | {'¥', '₹'})
) + ')'
_PROSE_CURRENCY_PREFIX = rf'(?:{_PROSE_CURRENCY_CODE}[ \t]*(?:{_PROSE_CURRENCY_SYMBOL})?|{_PROSE_CURRENCY_SYMBOL})[ \t]*'
# A code immediately before another number belongs to that value, as in "in 2025 USD 240,000".
_PROSE_CURRENCY_SUFFIX = rf'(?:[ \t]+{_PROSE_CURRENCY_CODE}\b|[ \t]*{_PROSE_CURRENCY_SYMBOL})(?![ \t]*[-−]?\d)'
# A sentence-ending period is a separator. A period or comma inside a number is part of the value.
_PROSE_AMOUNT = re.compile(
    rf'(?<![\w.,])\(?[-−]?(?P<currency_prefix>{_PROSE_CURRENCY_PREFIX}[-−]?)?'
    rf'{_AMOUNT_VALUE}(?:(?P<currency_suffix>{_PROSE_CURRENCY_SUFFIX})\)?)?(?!\w|[.,]\d)',
    re.IGNORECASE,
)
_RESULT_YEAR = re.compile(rf'(?<![\w.,])(?:FY\s*)?(?P<year>{_COLUMN_YEAR})A?\b(?![.,]\d)', re.IGNORECASE)
_COUNT_UNIT = re.compile(
    r'\s+(?:(?!(?:from|for|in|to|by|at|with|across|among|through)\b)[a-z][a-z-]*\s+){0,2}'
    r'(?:shops|customers|clients|buyers|users|orders|contracts|employees|units|distributors|resellers)\b',
    re.IGNORECASE,
)
_PLAN_PRICE_LINK = re.compile(
    rf'(?:{_COUNT_UNIT.pattern}\s+on|\b(?:subscribed?|signed\s+up)\s+to)'
    r'\s+(?:(?:the|our|a|an|its)\s+)?$',
    re.IGNORECASE,
)
_PLAN_PRICE_DETAIL = re.compile(r'(?:\s*/\s*(?:month|year|quarter|week|day))?\s+plans?\b', re.IGNORECASE)
_AMOUNT_KIND_DETAIL = re.compile(r'\s+(?:of|in)\s+(?:net\s+)?(?:revenue|sales)\b', re.IGNORECASE)
_AMOUNT_COUNT_DETAIL = re.compile(rf'\s+(?:sold\s+)?(?:to|from|across|among)\s+{_NUMBER}\b', re.IGNORECASE)
_AMOUNT_RATE_DETAIL = re.compile(r'\s+(?:per\s+(?:month|year|quarter|week|day|shop|customer|unit)|each|apiece)\b',
                                 re.IGNORECASE)
_MIXED_COLUMN_LABEL = re.compile(r'\b(?:line item|metric|period|(?:net\s+)?(?:revenue|sales))\b', re.IGNORECASE)
_TABLE_ROW_HEADING = re.compile(
    r'\b(?:revenue|earnings|sales|costs?|expenses?|profit|loss|margin|EBITDA|EBIT|'
    r'assets|liabilities|cash flow|income|operating cash)\b', re.IGNORECASE,
)
_LEGAL_NAME = re.compile(r'\b(?:LLC|LLP|LP|Inc|Corporation|Corp|Co|Ltd|Limited|PLC)\.?$', re.IGNORECASE)
_CONTENTS_HEADING = re.compile(r'(?:table of )?contents\s*:?$', re.IGNORECASE)


def names_deferred_revenue(text):
    """True when the text is about deferred/unearned revenue, which is never net sales."""
    return bool(_DEFERRED_REVENUE.search(text or ''))


def names_forecast(text):
    text = text or ''
    return bool(_NON_HISTORICAL.search(text) or _FORECAST_YEAR.search(text)
                or _FUTURE_STATEMENT.search(text) or _BUDGET_LABEL.match(text)
                or _PROSPECTIVE_CLAUSE.match(text) or _PROSPECTIVE_BREAK.search(text)
                or _NEXT_YEAR.search(text)
                or (_FORWARD_STATEMENT.search(text) and _COLUMN_YEAR_HINT.search(text)))


def _names_valuation_forecast(text):
    """Recognize additional forecast labels when selecting valuation excerpts."""
    return bool(names_forecast(text) or _FORECAST_TARGET.search(text)
                or any(_FOLLOWING_FORECAST_LABEL.match(text, amount.end())
                       for amount in _PROSE_AMOUNT.finditer(text)))


def projection_page(text):
    """An explicit projection title or estimated/planned/forecast year label."""
    return bool(_PROJECTION_TITLE.search(text) or _FORECAST_YEAR.search(text))


def _heading_text(line):
    """Recognize short slide headings in the document's text layer."""
    label = line.strip().lstrip('#*•- ').rstrip(':').strip()
    numbered = SLIDE_HEADING.fullmatch(label)
    if numbered:
        return numbered[2]
    if SLIDE_TITLE.fullmatch(label) and len(label.split()) <= 5:
        return label
    return ''


def _forecast_heading(label, current_year):
    """Recognize financial forecast labels and paired column headings."""
    if _PROJECTION_TITLE.match(label):
        return True
    if _LEGAL_NAME.search(label):
        return False
    years = {int(match['year']) for match in _HEADING_YEAR.finditer(label)}
    columns = re.split(r'[|+/–—]|\s+-\s+', _HEADING_YEAR.sub(' ', label))
    title = ' '.join(' '.join(columns).split()).strip(' -:')
    if title and not _heading_text(title[:1].upper() + title[1:]):
        return False
    return bool(
        any(year > current_year for year in years)
        or _FORECAST_SECTION.fullmatch(title)
        or _MERGED_FORECAST_SECTION.fullmatch(title)
        or (len(columns) > 1 and any(_FORECAST_SECTION.fullmatch(column.strip(' :')) for column in columns))
    )


def _mixed_year_columns(line):
    columns = list(_STATUS_COLUMN.finditer(line))
    statuses = {m['status'].upper() for m in columns}
    remainder = _MIXED_COLUMN_LABEL.sub('', _STATUS_COLUMN.sub('', line))
    if 'A' not in statuses or len(statuses) < 2 or _COLUMN_LABEL.sub('', remainder):
        return ()
    return tuple(m[0] for m in columns)


def _table_cells(line):
    cells = tuple(m[0].strip() for m in _TABLE_CELL.finditer(line))
    return cells if not re.sub(r'[\s|]', '', _TABLE_CELL.sub('', line)) else ()


def _actual_cells(line, columns):
    if '|' in line:
        label, *cells = (cell.strip() for cell in line.strip().strip('|').split('|'))
        if not all(_TABLE_CELL.fullmatch(cell) for cell in cells):
            return []
    else:
        label, rest = _label(line.strip())
        cells = _table_cells(rest)
    if not label or not label[0].isalpha() or len(cells) != len(columns):
        return []
    return [f'{year} {label}: {value}' for year, value in zip(columns, cells)
            if year[-1].upper() == 'A' and value not in _DASHES]


def _result_years(line):
    # Mask amounts before looking for periods, including values like "2,025 USD" and "USD 2025".
    without_money = _PROSE_AMOUNT.sub(
        lambda amount: ' ' * len(amount[0]) if amount['currency_prefix'] or amount['currency_suffix'] else amount[0],
        line,
    )
    return {
        int(match['year']) for match in _RESULT_YEAR.finditer(without_money)
        if not _COUNT_UNIT.match(line, match.end())
    }


def _amounts(line, years):
    """Yield numeric amounts apart from period labels and named entity counts."""
    year_tokens = {str(year) for year in years}
    for match in _PROSE_AMOUNT.finditer(line):
        value = match[0].strip()
        if value.strip('() ') in year_tokens:
            continue
        if value.replace(',', '').isdigit() and _COUNT_UNIT.match(line, match.end()):
            continue
        yield match


def _amount_count(line, years):
    return sum(1 for _ in _amounts(line, years))


def _amount_detail_end(line, end, stop):
    """Include descriptions and counts that directly modify an amount."""
    if kind := _AMOUNT_KIND_DETAIL.match(line, end, stop):
        end = kind.end()
    if detail := _AMOUNT_COUNT_DETAIL.match(line, end, stop):
        if count := _COUNT_UNIT.match(line, detail.end(), stop):
            end = count.end()
    if rate := _AMOUNT_RATE_DETAIL.match(line, end, stop):
        end = rate.end()
    return end


def _linked_plan_price(line, start, amount, stop):
    """Keep a quoted subscription price when the preceding text links customers to the plan."""
    if ((amount['currency_prefix'] or amount['currency_suffix'])
            and _PLAN_PRICE_LINK.search(line[start:amount.start()])):
        return _PLAN_PRICE_DETAIL.match(line, amount.end(), stop)
    return None


def _is_monetary_amount(line, amount, start, stop):
    """Recognize currency-marked or explicitly labeled amounts, independent of their purpose."""
    return bool(
        amount['currency_prefix'] or amount['currency_suffix']
        or _REVENUE_AMOUNT_PREFIX.search(line[start:amount.start()])
        or _AMOUNT_KIND_DETAIL.match(line, amount.end(), stop)
    )


def _links_actual_metric(match, *, has_money, previous_value, value, after_period=False):
    """Require more than a connector to attach a second financial figure."""
    if not match:
        return False
    label = match['metric']
    metric = label.lower()
    connector = (match['connector'] or match['punctuation']).lower()
    if _REVENUE_LABEL.fullmatch(metric):
        if match['verb']:
            return True
        if match['of'] and metric in ('arr', 'mrr'):
            # These acronyms are uppercase in prose. Punctuation alone
            # cannot distinguish their labels from a merged column.
            return bool(match['connector'])
        if match['of'] or match['predicate']:
            return label[0].islower()
        return not has_money
    if metric.endswith('pipeline'):
        return False
    if match['verb'] or match['predicate'] or (match['of'] and connector in ('and', 'with', 'for')):
        return True
    if metric == 'gross margin' and value.rstrip().endswith('%'):
        return True
    # Compact EBITDA captions can follow a trailing period or a connected margin.
    return metric == 'ebitda' and (
        (after_period and connector == ',')
        or (previous_value.rstrip().endswith('%') and connector == 'and')
    )


def _amount_is_forward_looking(line, amount, stop, current_year):
    end = _amount_detail_end(line, amount.end(), stop)
    if _FOLLOWING_FORECAST_LABEL.match(line, end, stop):
        return True
    period = _FOLLOWING_FORWARD_PERIOD.match(line, end, stop)
    return bool(period and (period['year'] is None or int(period['year']) >= current_year))


def _completed_sentence_amounts(line, amounts, current_year):
    """Map connected amounts to the same verbatim, explicitly dated sentence."""
    sentences = {}
    starts = [0, *(match.end() for match in _PROSE_SENTENCE_BREAK.finditer(line))]
    for left, right in zip(amounts, amounts[1:]):
        if opening := _FRONTED_AMOUNT_PERIOD.match(line[left.end():right.start()]):
            starts.append(left.end() + opening.start('start'))
    starts = sorted(set(starts))
    for start, end in zip(starts, starts[1:] + [len(line)]):
        sentence = line[start:end]
        opening = _SENTENCE_YEAR.match(sentence)
        if not opening:
            continue
        year = int(opening['year'])
        if year >= current_year:
            continue
        covered = [amount for amount in amounts if start <= amount.start() < end]
        if _result_years(sentence) != {year}:
            # A forward period on a later amount does not erase the dated prefix.
            forward = next(
                (amount for index, amount in enumerate(covered[1:], start=1)
                 if _amount_is_forward_looking(
                     line, amount, covered[index + 1].start() if index + 1 < len(covered) else end, current_year,
                 )),
                None,
            )
            if forward is None or _result_years(line[start:forward.start()]) != {year}:
                continue
        has_money = False
        for index, (left, right) in enumerate(zip(covered, covered[1:]), start=1):
            gap = line[left.end():right.start()]
            next_start = covered[index + 1].start() if index + 1 < len(covered) else end
            has_money |= _is_monetary_amount(line, left, start, right.start())
            metric = _LINKED_ACTUAL_METRIC.search(gap)
            attached = _links_actual_metric(metric, has_money=has_money, previous_value=left[0], value=right[0])
            detached = _PROJECTED_METRIC.search(gap) or (None if attached else metric or _DETACHED_METRIC.search(gap))
            separate = (
                detached or _CLAUSE_BREAK.search(gap) or names_forecast(gap) or _FORECAST_TARGET.search(gap)
                or _amount_is_forward_looking(line, right, next_start, current_year)
            )
            if not separate and (
                attached or _AMOUNT_LINK.search(gap) or right[0].lstrip().startswith('(')
                or _linked_plan_price(line, left.end(), right, next_start)
                or (gap.strip() == ',' and right[0].rstrip().endswith('%'))
            ):
                continue
            boundary = detached or metric
            end = left.end() + boundary.start() if boundary else _amount_detail_end(line, left.end(), right.start())
            covered = covered[:index]
            break
        sentences.update((amount.start(), (start, end)) for amount in covered)
    return sentences


def _dated_amount_clauses(line, current_year):
    """Isolate amounts with their own completed periods on a merged line.

    A completed year introducing a prose sentence covers its connected
    amounts. Other amounts need their own period. Keep the original
    wording if all amounts have completed periods.
    """
    years = _result_years(line)
    if not any(year < current_year for year in years):
        return (line,)
    amounts = list(_amounts(line, years))
    if len(amounts) < 2:
        return (line,)

    sentences = _completed_sentence_amounts(line, amounts, current_year)
    clauses = []
    covered_count = 0
    previous_end = 0
    last_dated_start, last_dated_end = 0, None
    last_dated_has_money = False
    found_completed_period = False
    for index, amount in enumerate(amounts):
        next_start = amounts[index + 1].start() if index + 1 < len(amounts) else len(line)
        if sentence := sentences.get(amount.start()):
            start, end = sentence
            if previous_end < end:
                clauses.append(line[start:end].rstrip())
                previous_end = end
                last_dated_start, last_dated_end = start, end
                last_dated_has_money = False
            last_dated_has_money |= _is_monetary_amount(line, amount, start, end)
            covered_count += 1
            found_completed_period = True
            continue
        incoming_start = previous_end
        before = _CLAUSE_BREAK.split(line[incoming_start:amount.start()])[-1]
        previous_end = amount.start() - len(before)
        after = line[amount.end():next_start]
        prefix = _LEADING_AMOUNT_PERIOD.search(before)
        # A capitalized introductory date with a comma begins the next clause.
        suffix = None if _FRONTED_AMOUNT_PERIOD.match(after) else _TRAILING_AMOUNT_PERIOD.match(after)
        periods = set()
        start, end = previous_end, amount.end()
        if prefix:
            periods.add(int(prefix['year'] or prefix['label_year']))
            start += prefix.start('period' if prefix['year'] else 'label')
        if suffix:
            periods.add(int(suffix['year'] or suffix['parenthesized']))
            end += suffix.end()
        previous_end = _amount_detail_end(line, end, next_start)
        if _amount_is_forward_looking(line, amount, next_start, current_year):
            continue
        if not periods and last_dated_end == incoming_start == start:
            attached = _links_actual_metric(
                _LINKED_ACTUAL_METRIC.fullmatch(before), has_money=last_dated_has_money,
                previous_value=amounts[index - 1][0], value=amount[0],
                after_period=bool(_ENDS_WITH_PERIOD.search(line[last_dated_start:start])),
            )
            plan_price = _linked_plan_price(line, last_dated_start, amount, next_start)
            if attached or plan_price or _DATED_AMOUNT_DETAIL.fullmatch(before):
                if plan_price:
                    previous_end = max(previous_end, plan_price.end())
                detail = line[last_dated_start:previous_end].strip(' ,.;|')
                if not (names_forecast(detail) or _FORECAST_TARGET.search(detail)):
                    clauses[-1] = detail
                    last_dated_end = previous_end
                    last_dated_has_money |= _is_monetary_amount(line, amount, last_dated_start, previous_end)
                    covered_count += 1
                    continue
        if not any(year < current_year for year in periods):
            continue
        found_completed_period = True
        if len(periods) != 1:
            continue
        clause = line[start:previous_end].strip(' ,.;|')
        # If the removed text supplied the forecast qualifier, the remaining
        # fragment needs its own actual wording before it can be used.
        if start and (names_forecast(line[:start]) or _FORECAST_TARGET.search(line[:start])):
            if not (_REALIZED_RESULT.match(clause) or _REVENUE_ACTUAL.match(clause) or _ACTUAL_RESULTS.match(clause)):
                continue
        clauses.append(clause)
        last_dated_start, last_dated_end = start, previous_end
        last_dated_has_money = _is_monetary_amount(line, amount, start, previous_end)
        covered_count += 1

    if not found_completed_period or covered_count == len(amounts):
        return (line,)
    return tuple(_DANGLING_CLAUSE_LINK.sub('', clause.rstrip(' \t,:')) for clause in clauses)


def _historical_line(line, current_year, *, under_historical_heading, heading_year):
    if _DESCRIPTIVE_TEXT.match(line) and not re.search(r'\d', line):
        return True
    if growth := _REVENUE_GROWTH.fullmatch(line):
        return int(growth['earlier']) < int(growth['later']) < current_year
    years = _result_years(line)
    dated_years = years or ({heading_year} if heading_year else set())
    return bool(
        dated_years and max(dated_years) < current_year and len(dated_years) == 1
        and (under_historical_heading or _ACTUAL_RESULTS.match(line)
             or _REALIZED_RESULT.match(line) or _REVENUE_ACTUAL.match(line))
        and (_amount_count(line, years) <= 1
             or (_SENTENCE_YEAR.match(line) and _dated_amount_clauses(line, current_year) == (line,)))
    )


def _historical_heading(line, body, current_year):
    """Allow dated results under a historical cue and inherit only a clean, completed heading year."""
    heading = _HISTORICAL_HEADING.fullmatch(line)
    if not heading or not (heading['label'] or heading['year']):
        return False, None
    if not heading['year']:
        return True, None
    heading_year = int(heading['year'])
    if heading_year >= current_year:
        return False, None
    years = {heading_year}
    metrics = set()
    for following in body:
        if (_heading_text(following) or _HISTORICAL_HEADING.fullmatch(following.strip(' #:'))
                or _forecast_heading(following.strip(), current_year)):
            break
        if _names_valuation_forecast(following):
            return True, None
        years.update(_result_years(following))
        label, value = _label(_HEADING_YEAR.sub('', following).strip())
        metric = _METRIC_BY_LABEL.get(label)
        # A single heading year cannot resolve two competing rows for one metric.
        if metric and re.search(r'\d', value):
            if metric in metrics:
                return True, None
            metrics.add(metric)
    return True, heading_year if years == {heading_year} else None


def valuation_historical_text(text):
    """Keep actual evidence on a mixed page and exclude its forecast lines.

    A dated clause can be separated from an ambiguous adjacent amount on any
    slide. In a forecast section, figures need a completed period and a
    historical heading or an explicit statement of actuals. Mixed tables
    supply only the values aligned with actual column labels.
    """
    kept = []
    in_forecast_section = False
    under_historical_heading = False
    heading_year = None
    columns = ()
    omitted = False
    lines = [line for line in text.splitlines() if line.strip()]
    current_year = timezone.localdate().year
    for index, line in enumerate(lines):
        next_line = lines[index + 1] if index + 1 < len(lines) else ''
        if mixed_columns := _mixed_year_columns(line):
            columns = mixed_columns
            in_forecast_section = omitted = True
            under_historical_heading, heading_year = False, None
            continue
        heading = _heading_text(line)
        section_label = heading or line.strip().lstrip('#*•- ').strip(': ')
        if in_forecast_section and (not columns or not _table_cells(next_line)):
            historical_heading, year = _historical_heading(section_label, islice(lines, index + 1, None), current_year)
            if historical_heading:
                under_historical_heading, heading_year = True, year
                columns = ()
                kept.append(line)
                continue
        if heading or _HISTORICAL_HEADING.fullmatch(section_label):
            under_historical_heading, heading_year = False, None
        # Keep the verbatim historical clause when an inline forecast is
        # joined to it with punctuation or a conjunction.
        split = not heading and _names_valuation_forecast(line)
        parts = _VALUATION_SENTENCE_BREAK.split(line) if split else [line]
        dated = split and _COLUMN_YEAR_HINT.search(line)
        clauses = []
        for part in parts:
            label = part.strip().lstrip('*•- ')
            if combined := _BUDGET_AND_ACTUAL.fullmatch(label):
                part = combined['actual']
                omitted = True
            dated_clauses = _dated_amount_clauses(part, current_year)
            omitted |= dated_clauses != (part,)
            clauses.extend(dated_clauses)
        for part in clauses:
            label = part.strip().lstrip('*•- ')
            forecast_title = _forecast_heading(heading or label, current_year)
            dated_forecast = dated and _FORWARD_STATEMENT.search(label)
            if forecast_title or _names_valuation_forecast(label) or dated_forecast:
                omitted = True
                if forecast_title or not _INLINE_FIGURE.search(label):
                    in_forecast_section = True
                    under_historical_heading, heading_year = False, None
                    columns = ()
                continue
            unit = label.strip('() ')
            if in_forecast_section and (_scale_declaration(label) or _USD.fullmatch(unit) or _UNIT_MENTION.fullmatch(unit)):
                if columns or _mixed_year_columns(next_line):
                    kept.append(part)
                continue
            if (_ACTUAL_SECTION.fullmatch(heading or label)
                    and all(year < current_year for year in _result_years(label))):
                in_forecast_section = False
                columns = ()
            elif (columns and heading and not _TABLE_ROW_HEADING.search(heading)
                  and not _LEGAL_NAME.search(heading) and not _table_cells(next_line)):
                # A heading can end the table without reclassifying its
                # neighboring forecast figures as historical evidence.
                columns = ()
            if not in_forecast_section:
                kept.append(part)
            elif columns:
                kept.extend(_actual_cells(part, columns))
            elif _historical_line(label, current_year, under_historical_heading=under_historical_heading,
                                  heading_year=heading_year):
                kept.append(part)
    return '\n'.join(kept), omitted


def _non_historical_heading(text):
    if _LEGAL_NAME.search(text):
        return False
    qualifier = _PLAN_HEADING.search(text)
    return names_forecast(text) or bool(
        qualifier and (_PLAN_HEADING.fullmatch(text.strip('(): ')) or _COLUMN_YEAR_VALUE.search(text)
                       or text[qualifier.end():].lstrip().startswith((':', '–', '—', '-')))
    )


def _letters(line):
    return re.sub(r'[^A-Z]', '', line.upper())


def _label(line):
    """The row label: text before the first value, lower-cased, spaces collapsed."""
    match = re.search(r'\s(?=[-−]?(?:US)?\$|\(\s*\$?\d|[-−]?\d|[–—]|-(?:\s|$))', line, re.IGNORECASE)
    label = line[:match.start()] if match else line
    return re.sub(r'\s+', ' ', label).strip().rstrip(':').strip().lower(), (line[match.end():] if match else '')


def _values(rest, columns, percent_column=False):
    """Exactly `columns` numbers from a row, rejoining digit groups a PDF split ("194,1 16")."""
    if percent_column:
        rest = re.sub(rf'\s+(?:{_MONEY_VALUE.pattern})\s*%\s*$', '', rest)
    rest = re.sub(r'US\$', '$', rest, flags=re.IGNORECASE)
    rest = re.sub(r'(?<=[(\-−])\$\s*', '', rest)
    tokens = rest.replace('$', ' ').split()
    values, i = [], 0
    while i < len(tokens):
        token = tokens[i]
        if token in _DASHES:
            values.append(Decimal(0))
            i += 1
            continue
        if _MONEY_VALUE.fullmatch(token):
            joined, i = token, i + 1
        elif ',' in token and i + 1 < len(tokens) and _MONEY_VALUE.fullmatch(token + tokens[i + 1]):
            joined, i = token + tokens[i + 1], i + 2
        else:
            return None
        negative = joined.startswith('(')
        number = Decimal(joined.strip('()').replace(',', '').replace('−', '-'))
        values.append(-number if negative else number)
    return values if len(values) == columns else None


def _money(value):
    """$478.834 billion, keeping every reported digit."""
    for unit, factor in (('trillion', Decimal(10) ** 12), ('billion', Decimal(10) ** 9),
                         ('million', Decimal(10) ** 6), ('thousand', Decimal(10) ** 3)):
        if abs(value) >= factor:
            text = format((value / factor).normalize(), 'f')
            return f'{"-" if value < 0 else ""}${text.lstrip("-")} {unit}'
    return _dollars(value)


def _dollars(value):
    sign = '-' if value < 0 else ''
    if value == value.to_integral_value():
        return f'{sign}${abs(value):,.0f}'
    return f'{sign}${abs(value):,.2f}'


def _percent(value, places):
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def statement_source(page):
    return f'PDF page {page}' if page is not None else 'submitted document'


@dataclass(frozen=True)
class StatementFigure:
    metric: str
    line_item: str
    entity: str
    scope: str
    statement: str
    period_end: date
    period_type: str
    currency: str
    scale: str
    reported: Decimal
    source_page: int

    @property
    def fiscal_year(self):
        return self.period_end.year

    @property
    def value(self):
        return self.reported * SCALE_FACTORS[self.scale]

    @property
    def period_label(self):
        return f'FY{self.fiscal_year} (fiscal year ended {self.period_end:%B} {self.period_end.day}, {self.period_end.year})'

    def amount(self):
        return self.format_amount(self.value)

    def format_amount(self, value):
        return _money(value) if self.scope == 'consolidated' else _dollars(value)

    def formula_amount(self, value):
        if self.scope == 'consolidated':
            return self.in_reported_units(value / SCALE_FACTORS[self.scale])
        return _dollars(value)

    def reported_text(self):
        return self.in_reported_units(self.reported)

    def in_reported_units(self, amount):
        if self.scale == 'dollars':
            return _dollars(amount)
        unit = f' {self.scale[:-1]}'
        sign = '-' if amount < 0 else ''
        return f'{sign}${abs(amount).normalize():,f}{unit}'


@dataclass(frozen=True)
class DerivedRatio:
    name: str
    value: Decimal
    formula: str
    source_page: int


@dataclass(frozen=True)
class IncomeStatement:
    entity: str
    statement: str
    currency: str
    scale: str
    source_page: int
    period_ends: tuple
    figures: dict  # metric -> tuple of StatementFigure, one per column, in column order

    def latest(self, metric):
        column = self.period_ends.index(max(self.period_ends))
        return self.figures[metric][column] if metric in self.figures else None

    def prior(self, metric):
        ordered = sorted(self.period_ends, reverse=True)
        if len(ordered) < 2 or metric not in self.figures:
            return None
        return self.figures[metric][self.period_ends.index(ordered[1])]

    def net_sales_growth(self):
        current, prior = self.latest('net_sales'), self.prior('net_sales')
        if not current or not prior or prior.reported <= 0:
            return None
        return DerivedRatio(
            f'Total net sales growth, FY{current.fiscal_year} vs FY{prior.fiscal_year}',
            (current.reported - prior.reported) / prior.reported * 100,
            f'({current.reported_text()} - {prior.reported_text()}) / {prior.reported_text()}',
            self.source_page)

    def gross_margin_percentage(self):
        sales, margin = self.latest('net_sales'), self.latest('gross_margin')
        if not sales or not margin or sales.reported <= 0:
            return None
        return DerivedRatio(
            f'Gross margin percentage, FY{sales.fiscal_year}',
            margin.reported / sales.reported * 100,
            f'{margin.line_item} {margin.reported_text()} / {sales.line_item} {sales.reported_text()}',
            self.source_page)

    def net_margins(self):
        """Net income / net sales for each period the statement reports both, latest first.

        Both figures come from the same column, so the ratio never mixes periods.
        """
        if 'net_sales' not in self.figures or 'net_income' not in self.figures:
            return []
        ratios = []
        for sales, income in zip(self.figures['net_sales'], self.figures['net_income']):
            if sales.period_end != income.period_end or sales.reported <= 0:
                continue
            ratios.append((sales.period_end, DerivedRatio(
                f'Net margin, FY{sales.fiscal_year}',
                income.reported / sales.reported * 100,
                f'{income.line_item} {income.reported_text()} / {sales.line_item} {sales.reported_text()}, '
                f'both for the fiscal year ended {sales.period_end:%B} {sales.period_end.day}, {sales.period_end.year}',
                self.source_page)))
        return [ratio for _, ratio in sorted(ratios, key=lambda pair: pair[0], reverse=True)]

    def summary_lines(self):
        """Report bullets; each carries its line item, period, currency, scale and page."""
        lines = []
        source = statement_source(self.source_page)

        def figure(f):
            return (f'• {f.line_item}, {f.period_label}: {f.amount()} '
                    f'({f.currency}; reported as {f.reported_text()}; {source})')

        for f in (self.latest('net_sales'), self.prior('net_sales')):
            if f:
                lines.append(figure(f))
        growth = self.net_sales_growth()
        if growth:
            lines.append(f'• {growth.name}: {_percent(growth.value, 0)}% ({_percent(growth.value, 2)}% before rounding; '
                         f'computed as {growth.formula}; {source})')
        margin = self.latest('gross_margin')
        if margin:
            lines.append(figure(margin))
        percentage = self.gross_margin_percentage()
        if percentage:
            lines.append(f'• {percentage.name}: {_percent(percentage.value, 1)}% '
                         f'(computed as {percentage.formula}; {source})')
        income = self.latest('net_income')
        if income:
            lines.append(figure(income))
            latest = next((ratio for ratio in self.net_margins()
                           if ratio.name.endswith(f'FY{income.fiscal_year}')), None)
            if latest:
                lines.append(f'• {latest.name}: {_percent(latest.value, 1)}% '
                             f'(computed as {latest.formula}; {source})')
        return lines

    def heading(self):
        scope = self.latest('net_sales').scope
        return (f'Verified from the {self.statement} of {self.entity} ({scope}; {self.currency}; '
                f'amounts reported in {self.scale}; {statement_source(self.source_page)}):')


def _annual_periods(header):
    if _INTERIM_HEADER.search(header):
        return ()
    try:
        if _ANNUAL_HEADER.search(header):
            ends = []
            for match in _PERIOD_END.finditer(header):
                month = _MONTH_NUMBERS[(match['month'] or match['month_last']).rstrip('.').lower()]
                day = int(match['day'] or match['day_first'])
                ends.append(date(int(match['year']), month, day))
                prior = _SHARED_YEAR.match(header, match.end())
                if prior:
                    ends.append(date(int(prior[1]), month, day))
            return tuple(ends)
        match = _CALENDAR_YEAR.fullmatch(header.strip())
        if (match and bool(match['first_day']) == bool(match['last_day'])
                and match['first_year'] in (None, match['year'])):
            return (date(int(match['year']), 12, 31),)
    except ValueError:
        return ()
    return ()


def _column_years(line, relative=None):
    """Return printed year labels, or None for an unclear year-bearing row."""
    if relative is not None and _RELATIVE_YEAR.search(line):
        # Compare relative labels with the dates in the caption. A prior
        # year must actually be the adjoining fiscal year in that caption.
        def resolve(match):
            label = match['relative'].lower()
            year = relative[0] if label in ('current', 'this') else relative[1]
            return str(year) if year is not None else 'unresolved year'

        line = _RELATIVE_YEAR.sub(resolve, _ANNUAL_HEADER.sub('', line))
        if 'unresolved year' in line:
            return None
    if not _COLUMN_YEAR_HINT.search(line) or _LEGAL_NAME.search(line):
        return ()
    years = tuple(int(match['date'] or match['fiscal'] or match['year'] or match['short_actual'])
                  for match in _COLUMN_YEAR_TOKEN.finditer(line))
    remainder = _COLUMN_YEAR_TOKEN.sub('', line)
    return years if years and not _COLUMN_LABEL.sub('', remainder) else None


def _without_written_dates(header_lines):
    # Remove dates that established the reporting periods before looking for
    # separate column labels. Keep line breaks inside wrapped fiscal dates.
    header = '\n'.join(line for line in header_lines if not _CALENDAR_YEAR.fullmatch(line))
    remaining = []
    offset = 0
    for match in _PERIOD_END.finditer(header):
        prior = _SHARED_YEAR.match(header, match.end())
        end = prior.end() if prior else match.end()
        remaining.extend((header[offset:match.start()], '\n' * header.count('\n', match.start(), end)))
        offset = end
    remaining.append(header[offset:])
    return ''.join(remaining).splitlines()


def _columns_agree(header_lines, periods):
    expected = tuple(end.year for end in periods)
    abbreviated = {year % 100: year for year in expected}
    if len(abbreviated) < len(set(expected)):
        abbreviated = {}
    current = max(expected)
    relative = (current, current - 1 if current - 1 in expected else None)
    rows = [_column_years(line, relative) for line in _without_written_dates(header_lines) if not _scale_declaration(line)]
    # A row may span multiple lines in extracted PDFs. A multi-label line
    # stands alone, while consecutive single-label lines form a column row.
    for single, group in groupby(rows, key=lambda row: row is not None and len(row) == 1):
        orders = [tuple(row[0] for row in group)] if single else group
        for order in orders:
            if order is None or (order and tuple(abbreviated.get(year, year) for year in order) != expected):
                return False
    return True


def _scale_declaration(line):
    declaration = line[1:-1].strip() if line.startswith('(') and line.endswith(')') else line
    return next((match for pattern in _SCALES if (match := pattern.fullmatch(declaration))), None)


def _page_scale(lines, statement_end):
    """A scale after the next section starts cannot establish this table's units."""
    scales = set()
    for index, line in enumerate(lines):
        # A share-count unit applies to the identified share row or to its
        # immediately following unit label, never to money in the statement.
        share_unit = _SHARE_COUNT_UNIT.search(line)
        if share_unit:
            label = line[:share_unit.start()].rstrip(' :')
            if not label and index and _SHARE_COUNT_UNIT.fullmatch(line):
                label = lines[index - 1].rstrip(' :')
            if _SHARE_COUNT_HEADING.fullmatch(label):
                line = line[:share_unit.start()] + line[share_unit.end():]
        match = _scale_declaration(line)
        if match and index < statement_end:
            unit = match['scale'].lower()
            scales.add(_SHORT_SCALES.get(unit, unit))
        elif _UNIT_MENTION.search(line):
            return None
    return next(iter(scales), 'dollars') if len(scales) <= 1 else None


def _table_rows(lines):
    """Stop at the income statement's final row or the next section outside it."""
    for index, line in enumerate(lines):
        if not line:
            continue
        label, rest = _label(line)
        if (_non_historical_heading(label) or _FORECAST_YEAR.search(line)
                or _TABLE_BOUNDARY.search(label) or _ANNUAL_HEADER.search(line)
                or (label not in _METRIC_BY_LABEL and _column_years(line)) or _PERIOD_END.match(line)):
            return
        if not rest and label not in _TABLE_SECTIONS:
            return
        yield index, line
        if label in ROW_LABELS['net_income']:
            return


def _statement_on_page(number, text, as_of):
    # Join only parenthesized text that forms a complete unit declaration.
    # PDF line wraps must not turn one scale into several independent notes.
    def join_unit_note(match):
        joined = ' '.join(match[0].split())
        return joined if _scale_declaration(joined) else match[0]

    text = _WRAPPED_UNIT.sub(join_unit_note, text)
    lines = [line.strip() for line in text.splitlines()]
    found_revenue_table = False
    for index, line in enumerate(lines):
        title = _letters(line)
        consolidated = title.startswith('CONSOLIDATED')
        statement = STATEMENT_TITLES.get(title.removeprefix('CONSOLIDATED'))
        if not statement:
            continue
        if consolidated:
            statement = f'Consolidated {statement}'
        scope = 'consolidated' if consolidated else 'consolidation not stated'
        body = lines[index + 1:]
        first_row = next((i for i, row in enumerate(body) if _label(row)[0] in _METRIC_BY_LABEL), None)
        if first_row is None:
            continue
        header_lines = body[:first_row]
        header = ' '.join(header_lines)
        if any(_TABLE_BOUNDARY.search(line) for line in header_lines):
            continue
        preceding = [line for line in lines[:index] if line]
        if (any(_CONTENTS_HEADING.fullmatch(line) for line in preceding)
                and not (_ANNUAL_HEADER.search(header) or any(_CALENDAR_YEAR.fullmatch(line) for line in header_lines))):
            # A TOC entry does not make later traction figures its rows.
            continue
        if projection_page(header):
            # A forecast table is still source material for a document
            # review, but it cannot supply historical valuation inputs.
            continue
        table = list(_table_rows(body[first_row:]))
        if not table:
            continue
        rows = [row for _, row in table]
        # A title, TOC entry or revenue section heading alone is not a
        # financial statement. Require a labeled revenue row with an amount.
        if not any(_METRIC_BY_LABEL.get(label) == 'net_sales' and (re.search(r'\d', rest) or rest.strip() in _DASHES)
                   for label, rest in map(_label, rows)):
            continue
        found_revenue_table = True
        # A standalone qualifier can precede the title. Do not interpret the
        # company's own name as a projected financial period.
        if (preceding and _non_historical_heading(preceding[-1])) or any(
                _non_historical_heading(line) for line in header_lines):
            continue
        period_ends = _annual_periods(header)
        if not period_ends:
            # Many bookkeeping exports give a full calendar-year caption on
            # its own line and put currency or the Total heading elsewhere.
            captions = [periods for line in header_lines if (periods := _annual_periods(line))]
            if len(captions) == 1 and not _INTERIM_HEADER.search(header):
                period_ends = captions[0]
        if (not period_ends or len(set(period_ends)) != len(period_ends)
                or any(end >= as_of for end in period_ends)):
            continue
        if not _columns_agree(header_lines, period_ends):
            continue
        end = index + first_row + table[-1][0] + 2
        # A units note can be directly below the last row. Stop before the
        # next heading so its scale can never be mistaken for this table's.
        while end < len(lines) and (not lines[end] or _scale_declaration(lines[end])
                                    or _USD.fullmatch(lines[end].strip('() '))):
            end += 1
        scale = _page_scale(lines, end)
        if scale is None or _FOREIGN_CURRENCY.search(text):
            continue
        usd = bool(_USD.search(header) or any(_USD.fullmatch(line.strip('() ')) for line in lines[:end])
                   or any(_USD.search(line) for line in lines[:end] if _UNIT_MENTION.search(line))
                   or any(_USD.search(row) for row in rows if _label(row)[0] in _METRIC_BY_LABEL))
        # Preserve existing filing support for an explicitly scaled $ table.
        # A private-company statement must identify USD on the page.
        if not usd and not (consolidated and scale != 'dollars' and any('$' in row for row in rows)):
            continue
        entity = next((prior for prior in reversed(lines[:index]) if prior), '')
        if _UNIT_MENTION.search(entity) or _USD.fullmatch(entity):
            entity = next((prior for prior in reversed(lines[:index]) if prior and prior != entity), '')
        entity = entity if 0 < len(entity) <= 80 and not _HAS_GROUPED_NUMBER.search(entity) else 'the reporting entity'
        figures = {}
        percent_column = len(period_ends) == 1 and bool(_PERCENT_HEADING.search(header))
        for row in rows:
            label, rest = _label(row)
            metric = _METRIC_BY_LABEL.get(label)
            if not rest or not metric:
                continue
            if metric == 'net_sales' and 'gross_margin' in figures:
                break
            values = _values(rest, len(period_ends), percent_column)
            if values is None:
                continue
            current = figures.get(metric)
            if current:
                new_total = label.startswith('total')
                old_total = current[0].line_item.lower().startswith('total')
                if new_total == old_total and values != [figure.reported for figure in current]:
                    # No safe choice between competing amounts in one table.
                    return None, found_revenue_table
                if not new_total or old_total:
                    continue
            line_item = re.sub(r'\s+', ' ', row[:len(row) - len(rest)]).strip().rstrip(':')
            figures[metric] = tuple(
                StatementFigure(metric, line_item, entity, scope, statement, end, 'annual', 'USD', scale, value, number)
                for end, value in zip(period_ends, values))
        if 'net_sales' in figures:
            return IncomeStatement(entity, statement, 'USD', scale, number, period_ends, figures), found_revenue_table
    return None, found_revenue_table


def inspect_income_statement(raw_text, *, as_of=None):
    """Return the qualifying historical statement and whether a table had revenue rows."""
    as_of = as_of or timezone.localdate()
    found_revenue_table = False
    for number, text in split_pages(raw_text or ''):
        statement, found_on_page = _statement_on_page(number, text, as_of)
        if statement:
            return statement, True
        found_revenue_table |= found_on_page
    return None, found_revenue_table


def read_income_statement(raw_text, *, as_of=None):
    """The first qualifying historical income statement, else None."""
    return inspect_income_statement(raw_text, as_of=as_of)[0]
