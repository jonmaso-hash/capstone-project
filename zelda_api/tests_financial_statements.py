"""Consolidated financials survive from a filing's pages into the saved valuation report.

Regression for sandbox order d76ea12f: an Apple FY2026 10-K produced a valuation
built on "$14.8 billion" of revenue, which was the filing's deferred revenue
balance, while the consolidated statement of operations on PDF page 35 never
reached the report. The fixture is that filing's extracted text for pages 1,
35, 42 and 44. Production code holds no Apple values.
"""
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from .financial_statements import (
    inspect_income_statement, names_deferred_revenue, names_forecast, read_income_statement, valuation_historical_text,
)
from .intelligence_pipeline import ZeldaIntelligencePipelineV2
from .utils import page_marker, split_pages
from .valuation_gate import gate_valuation, govern_net_margin
from .vector_models import BusinessValuationReport, DocumentChunk, DocumentSource, IntelligenceInsight

FIXTURE = (Path(__file__).parent / 'fixtures' / 'sec_10k_income_statement_pages.txt').read_text(encoding='utf-8')
PAGES = dict(split_pages(FIXTURE))


def pages(*numbers, edit=None):
    text = ''.join(page_marker('page', n) + '\n' + PAGES[n] + '\n' for n in numbers)
    return edit(text) if edit else text


def statement_page(header='Years Ended', dates='December 31, 2025 December 31, 2024', scale='(In thousands)',
                   rows='Total revenues $ 12,500 $ 10,000\nGross profit 5,000 4,000\nNet income $ 1,250 $ 900'):
    return (page_marker('page', 7) + '\nExample Holdings, Inc.\nCONSOLIDATED STATEMENTS OF INCOME\n'
            f'{scale}\n{header}\n{dates}\n{rows}\n')


def private_company_statement(caption='January – December 2025', currency='USD', revenue='$240,000.50'):
    return (f'{page_marker("page", 1)}\nExample Tooling LLC\nProfit and Loss\n{caption}\n{currency}\nTotal\n'
            f'Total Revenue {revenue}\nGross Profit 96,000.00\nNet Income ($12,000.25)\n')


class IncomeStatementParsingTests(SimpleTestCase):
    def test_apple_10k_statement_keeps_figures_and_provenance(self):
        statement = read_income_statement(FIXTURE)
        sales, prior = statement.latest('net_sales'), statement.prior('net_sales')
        income, margin = statement.latest('net_income'), statement.latest('gross_margin')

        self.assertEqual(sales.value, Decimal('478834000000'))
        self.assertEqual(prior.value, Decimal('416161000000'))
        self.assertEqual(income.value, Decimal('132175000000'))
        self.assertEqual(sales.amount(), '$478.834 billion')
        self.assertEqual(prior.amount(), '$416.161 billion')
        self.assertEqual(income.amount(), '$132.175 billion')
        self.assertEqual(round(statement.net_sales_growth().value), 15)
        self.assertEqual(round(statement.gross_margin_percentage().value, 1), Decimal('48.8'))
        for figure in (sales, prior, income, margin):
            with self.subTest(figure=figure.metric):
                self.assertEqual((figure.entity, figure.scope, figure.currency, figure.scale, figure.source_page,
                                  figure.period_type), ('Apple Inc.', 'consolidated', 'USD', 'millions', 35, 'annual'))
                self.assertEqual(figure.statement, 'Consolidated Statements of Operations')
        self.assertEqual((sales.line_item, sales.period_end, prior.period_end),
                         ('Total net sales', date(2026, 9, 26), date(2025, 9, 27)))
        self.assertEqual(sales.period_label, 'FY2026 (fiscal year ended September 26, 2026)')

    def test_deferred_revenue_page_never_yields_net_sales(self):
        self.assertIn('deferred revenue of $14.8 billion', PAGES[42])
        self.assertIsNone(read_income_statement(pages(42)))
        self.assertTrue(names_deferred_revenue('the Company had total deferred revenue of $14.8 billion'))
        self.assertFalse(names_deferred_revenue('Total net sales $ 478,834'))

    def test_deferred_revenue_row_never_qualifies_as_net_sales(self):
        self.assertIsNone(read_income_statement(statement_page(rows='Deferred revenue $ 14,800 $ 13,700')))
        self.assertIsNotNone(read_income_statement(statement_page()))  # positive control

    def test_prose_naming_the_statement_is_not_the_statement(self):
        self.assertIn('Consolidated Statements of Operations.', PAGES[44])
        self.assertIsNone(read_income_statement(pages(1, 42, 44)))

    def test_unknown_or_interim_period_never_qualifies_as_annual_revenue(self):
        cases = {
            'no period dates': lambda t: re.sub(r'September \d+,\s*\d{4}', '', t),
            'no annual header': lambda t: t.replace('Years Ended', ''),
            'quarterly header': lambda t: t.replace('Years Ended', 'Three Months Ended'),
        }
        self.assertIsNotNone(read_income_statement(pages(35)))  # positive control
        for name, edit in cases.items():
            with self.subTest(name):
                self.assertIsNone(read_income_statement(pages(35, edit=edit)))

    def test_unknown_scale_or_currency_is_rejected(self):
        self.assertIsNone(read_income_statement(pages(35, edit=lambda t: re.sub(r'\(In millions[^)]*\)', '', t))))
        self.assertIsNone(read_income_statement(pages(35, edit=lambda t: t.replace('$', ''))))
        self.assertIsNone(read_income_statement(statement_page(scale='(In thousands of euros)')))

    def test_public_filing_dollar_scale_notes_and_share_units(self):
        for edit in (
            lambda text: text.replace('(In millions,', '(In millions of dollars,'),
            lambda text: text.replace('(In millions,', '(Dollars in millions,'),
            lambda text: text.replace('Shares used in computing earnings per share:',
                                      'Shares used in computing earnings per share (in thousands):'),
            lambda text: text.replace('Shares used in computing earnings per share:',
                                      'Shares used in computing earnings per share:\n(in thousands)'),
            lambda text: text.replace('Shares used in computing earnings per share:',
                                      'Weighted-average number of common shares outstanding (in thousands):'),
            lambda text: text.replace('which are reflected in thousands, and per-share amounts',
                                      'which are reflected in\nthousands, and\nper-share amounts'),
        ):
            with self.subTest(edit=edit):
                statement = read_income_statement(pages(35, edit=edit))
                self.assertIsNotNone(statement)
                self.assertEqual(statement.latest('net_sales').value, Decimal('478834000000'))

    def test_scale_and_split_digit_groups(self):
        statement = read_income_statement(statement_page(rows='Total revenues $ 12,5 00 $ 10,000\nNet income $ 1,250 $ 900'))
        self.assertEqual(statement.latest('net_sales').value, Decimal('12500000'))
        self.assertEqual(statement.latest('net_sales').amount(), '$12.5 million')
        self.assertEqual(statement.latest('net_sales').entity, 'Example Holdings, Inc.')

    def test_row_with_wrong_column_count_is_dropped(self):
        statement = read_income_statement(statement_page(rows='Total revenues $ 12,500 $ 10,000\nNet income $ 1,250'))
        self.assertIsNotNone(statement.latest('net_sales'))
        self.assertIsNone(statement.latest('net_income'))

    def test_private_p_and_l_in_whole_us_dollars_keeps_fiscal_period_and_cents(self):
        for caption in ('January – December 2025', 'Jan - Dec 2025', 'For the Year Ended Dec. 31, 2025',
                        'January 1 – December 31, 2025', 'For the Year Ended 31 December 2025'):
            with self.subTest(caption=caption):
                statement = read_income_statement(private_company_statement(caption=caption))
                sales = statement.latest('net_sales')
                self.assertEqual(sales.value, Decimal('240000.50'))
                self.assertEqual(sales.period_end, date(2025, 12, 31))
                self.assertEqual((sales.currency, sales.scale, sales.scope, sales.source_page),
                                 ('USD', 'dollars', 'consolidation not stated', 1))
                self.assertEqual(statement.latest('net_income').value, Decimal('-12000.25'))
                self.assertEqual(sales.amount(), '$240,000.50')
                self.assertEqual(statement.latest('net_income').amount(), '-$12,000.25')

        scaled = read_income_statement(private_company_statement(currency='Amounts in USD thousands'))
        self.assertEqual(scaled.latest('net_sales').value, Decimal('240000500'))

    def test_private_p_and_l_refuses_unknown_currency_scale_or_non_historical_period(self):
        for caption, currency in (
            ('January – December 2025', ''),
            ('January – December 2025', 'CAD'),
            ('January – December 2025', 'USD ($000s)'),
            ('January – December 2025', 'USD, in hundreds'),
            ('January – December 2025', 'USD, figures appear to be in thousands'),
            ('January – September 2025', 'USD'),
            ('Year Ended February 30, 2025', 'USD'),
            ('Budget for the Year Ended December 31, 2025', 'USD'),
        ):
            with self.subTest(caption=caption, currency=currency):
                self.assertIsNone(read_income_statement(private_company_statement(caption, currency)))

    def test_unit_declarations_above_in_and_below_the_table_are_honored(self):
        original = private_company_statement(currency='', revenue='240')
        for raw in (
            original.replace('Profit and Loss\n', '(Thousands of U.S. dollars)\nProfit and Loss\n'),
            original.replace('Total\n', 'USD (thousands)\nTotal\n'),
            original + '(Thousands of U.S. dollars)\n',
        ):
            with self.subTest(raw=raw):
                figure = read_income_statement(raw).latest('net_sales')
                self.assertEqual(figure.value, Decimal('240000'))
                self.assertEqual(figure.entity, 'Example Tooling LLC')
        for footnote in ('Some amounts are in millions.', 'Amounts may be in thousands.'):
            with self.subTest(footnote=footnote):
                self.assertIsNone(read_income_statement(private_company_statement() + footnote))
        self.assertIsNone(read_income_statement(original + 'USD (thousands)\n(In millions)'))
        self.assertIsNone(read_income_statement(
            private_company_statement() + '\n2026 Forecast\n(Thousands of U.S. dollars)\nTotal Revenue 900\n'
        ))

    def test_explicit_usd_shorthand_is_scaled_and_ambiguous_shorthand_withheld(self):
        for currency, revenue in (
            ('(USD K)', 240000), ('USD ($K)', 240000), ('USD (k)', 240000),
            ('USD $MM', 240000000), ('(USD mm)', 240000000),
        ):
            with self.subTest(currency=currency):
                statement = read_income_statement(private_company_statement(currency=currency, revenue='240'))
                self.assertIsNotNone(statement)
                self.assertEqual(statement.latest('net_sales').value, Decimal(revenue))
        for currency in ('USD K or MM', 'USD: (K)', 'USD / MM', 'USD\n$ (MM)', 'USD\nK USD', '(USD M)', 'USD $M'):
            with self.subTest(currency=currency):
                self.assertIsNone(read_income_statement(private_company_statement(currency=currency, revenue='240')))

        scale = read_income_statement(private_company_statement(currency='USD\n(Dollars in thousands)', revenue='240'))
        self.assertEqual(scale.latest('net_sales').value, Decimal('240000'))

    def test_quickbooks_total_income_and_percentage_column(self):
        raw = private_company_statement().replace('Total\n', 'Total % of Income\n').replace(
            'Total Revenue $240,000.50', 'Income\nTotal Income $240,000.50 100.00%'
        ).replace('Gross Profit 96,000.00', 'Gross Profit 96,000.00 40.00%')
        statement = read_income_statement(raw)
        self.assertEqual(statement.latest('net_sales').value, Decimal('240000.50'))
        self.assertEqual(round(statement.gross_margin_percentage().value, 1), Decimal('40.0'))

    def test_shared_year_end_date_applies_to_both_amount_columns(self):
        raw = private_company_statement(caption='Years ended December 31, 2025 and 2024').replace(
            'Total Revenue $240,000.50', 'Total Revenue $240,000.50 $200,000'
        )
        statement = read_income_statement(raw)
        self.assertEqual(statement.latest('net_sales').value, Decimal('240000.50'))
        self.assertEqual(statement.prior('net_sales').period_end, date(2024, 12, 31))
        self.assertEqual(statement.prior('net_sales').value, Decimal('200000'))

    def test_explicit_column_year_order_must_agree_with_the_annual_caption(self):
        for year_order in ('2024 2025', '2024\n2025', 'FY 2024 | FY 2025', '2024 Actual 2025 Actual',
                           'FY24 FY25', '2024A 2025A', '24A 25A', 'Total 2024 2025', '12/31/2024 12/31/2025',
                           'USD 2024 2025', '2024 – 2025'):
            with self.subTest(year_order=year_order):
                raw = private_company_statement(caption=f'Years ended December 31, 2025 and 2024\n{year_order}').replace(
                    'Total Revenue $240,000.50', 'Total Revenue $200,000 $240,000.50'
                )
                self.assertIsNone(read_income_statement(raw))
                corrected = raw.replace('2025 and 2024', '2024 and 2025')
                statement = read_income_statement(corrected)
                self.assertEqual(statement.latest('net_sales').value, Decimal('240000.50'))
                self.assertEqual(round(statement.net_sales_growth().value), 20)

        unclear = private_company_statement(
            caption='Years ended December 31, 2025 and 2024\n2025?? 2024 Actual',
            revenue='$240,000.50 $200,000',
        )
        self.assertIsNone(read_income_statement(unclear))

    def test_relative_column_labels_cannot_reverse_the_annual_caption(self):
        for heading in ('Prior Year / Current Year', 'Previous Fiscal Year | This Year', 'Last Year\nCurrent Year'):
            with self.subTest(heading=heading):
                raw = private_company_statement(caption=f'Years ended December 31, 2025 and 2024\n{heading}',
                                                revenue='$200,000 $240,000.50')
                self.assertEqual(inspect_income_statement(raw), (None, True))
                corrected = raw.replace('2025 and 2024', '2024 and 2025')
                statement = read_income_statement(corrected)
                self.assertIsNotNone(statement)
                self.assertEqual(statement.latest('net_sales').value, Decimal('240000.50'))
                self.assertEqual(round(statement.net_sales_growth().value), 20)

        inline = private_company_statement(caption='Years ended December 31, 2025 and 2024  Prior Year Current Year',
                                           revenue='$200,000 $240,000.50')
        self.assertEqual(inspect_income_statement(inline), (None, True))
        unclear = private_company_statement(caption='Year ended December 31, 2025\nPrior Year')
        self.assertEqual(inspect_income_statement(unclear), (None, True))

    def test_forecast_year_suffixes_do_not_count_as_a_rejected_historical_table(self):
        for suffix in ('E', 'P', 'F'):
            with self.subTest(suffix=suffix):
                raw = private_company_statement(caption=f'2023{suffix} 2024{suffix} 2025{suffix}',
                                                revenue='$200,000 $240,000 $400,000')
                self.assertEqual(inspect_income_statement(raw), (None, False))

    def test_plan_estimate_target_or_outlook_are_not_actuals(self):
        for heading in ('2025 Plan', 'Estimated', 'Target for 2025', 'Outlook', 'Estimate: Annual results'):
            with self.subTest(heading=heading):
                statement = private_company_statement(caption=f'{heading}\nYear Ended December 31, 2025')
                self.assertIsNone(read_income_statement(statement))
        for company in ('Target Corporation', 'Outlook Media 2020 LLC'):
            with self.subTest(company=company):
                actuals = private_company_statement().replace('Example Tooling LLC', company)
                self.assertIsNotNone(read_income_statement(actuals))

    def test_reporting_period_must_have_ended_before_the_report_date(self):
        raw = private_company_statement(caption='Year Ended December 31, 2028')
        self.assertIsNone(read_income_statement(raw, as_of=date(2028, 12, 30)))
        self.assertIsNone(read_income_statement(raw, as_of=date(2028, 12, 31)))
        self.assertIsNotNone(read_income_statement(raw, as_of=date(2029, 1, 1)))

    def test_later_tables_cannot_overwrite_an_earlier_revenue_row_in_plain_text(self):
        raw = private_company_statement().replace(page_marker('page', 1), '').replace(
            'Total Revenue', 'Revenue'
        ).replace('Net Income ($12,000.25)\n', '')
        for heading in ('2026 Forecast', 'Comparison table', 'Notes to the accounts'):
            with self.subTest(heading=heading):
                statement = read_income_statement(raw + f'\n{heading}\nTotal revenue 900,000\n')
                self.assertEqual(statement.latest('net_sales').value, Decimal('240000.50'))
                self.assertEqual(round(statement.gross_margin_percentage().value, 1), Decimal('40.0'))


MISSING_MULTIPLE = 'An enterprise-value-to-revenue multiple stated in the submitted documents'


def claude_reply(**fields):
    body = {'business_overview': 'Overview.', 'financial_summary': 'Model summary.', 'risk_report': '1. Risk.',
            'valuation_summary': 'Model valuation text.', 'valuation_low': 88800000000,
            'valuation_high': 148000000000, 'multiple_basis': None, 'confidence': 60, **fields}
    response = mock.Mock()
    response.content = [mock.Mock(text=json.dumps(body))]
    return response


class ValuationNarrativeGuardTests(SimpleTestCase):
    def test_model_valuation_calculations_are_removed_from_risk_prose(self):
        for sentence in (
            'The 2x to 4x comparable implies a valuation range of $480,000 to $4,800,000.',
            'Applying the 2x–4x multiple to $240,000 gives $480,000 to $960,000.',
            'The business would be worth about $720,000.',
            'The business could be valued at $720,000.',
            'The comparable yields an enterprise value of $960,000.',
            'The estimate spans $480,000 to $4,800,000 depending on the basis.',
            'Using the 2x–4x range on the $1,200,000 ARR suggests $2,400,000 to $4,800,000.',
            'At a 3x multiple, that is roughly $720,000.',
            'Multiplied by the 2x–4x comparables, $240,000 translates to $480,000–$960,000.',
            'A 2x–4x multiple on $240,000 puts the business at $480,000 to $960,000.',
            'The cited range would put enterprise value between $480,000 and $960,000.',
            'That would value Harbor Tools at $480,000 to $960,000.',
            'Buyers paying 2x–4x revenue would pay $480,000 to $960,000 for the business.',
            'Against the $1,200,000 ARR, the same multiples point to $2.4 million–$4.8 million.',
        ):
            with self.subTest(sentence=sentence):
                risk = 'The ARR period is unclear.'
                source = 'FY2025 revenue was $240,000. The deck separately shows $1,200,000 of ARR.'
                report = gate_valuation({'risk_report': f'{sentence} {risk}'}, {}, None, source)
                self.assertEqual(report['risk_report'], risk)
                self.assertIsNone(report['valuation_low'])
                self.assertIsNone(report['valuation_high'])

    def test_guard_keeps_disclosed_funding_terms_and_other_source_facts(self):
        for sentence in (
            'The financing closed at a stated $3,000,000 post-money valuation.',
            'The SAFE specifies a $5,000,000 valuation cap.',
            'The seller lists an asking price of $950,000.',
            'The deck reports $240,000 in FY2025 revenue and a $49 subscription plan.',
            'Comparable acquisitions closed at 2x to 4x EV/Revenue.',
            'The company signed a contract worth $100,000 in 2025.',
            'Order values span $25 to $100 across the three pricing tiers.',
        ):
            with self.subTest(sentence=sentence):
                report = gate_valuation({'financial_summary': sentence}, {}, None, sentence)
                self.assertEqual(report['financial_summary'], sentence)

    def test_grounded_amounts_survive_reformatting_and_multiple_language(self):
        source = ('Revenue was $120,000 in FY2024 and $240,000 in FY2025. '
                  'The seed round closed at a $3,000,000 post-money valuation.')
        facts = {'verified_financials': ['Filed annual revenue was $1,200,000.']}
        for sentence in (
            'Revenue rose 2x from $120,000 in 2024 to $240,000 in 2025, which implies strong demand.',
            'The 2x historical comparison uses annual revenue of $1.2 million.',
            'The round closed at a valuation of $3 million.',
            'The round closed at a US$3M post-money valuation.',
        ):
            with self.subTest(sentence=sentence):
                report = gate_valuation({'risk_report': sentence}, facts, None, source)
                self.assertEqual(report['risk_report'], sentence)

    def test_revenue_bullet_keeps_stated_amount_and_source_stated_derivation(self):
        sentence = 'Revenue (2025): $240,000, derived from 400 shops on a $49 plan.'
        source = 'In 2025, 400 shops paid for our $49 plan, for revenue of $240,000.'
        report = gate_valuation({'financial_summary': sentence}, {}, None, source)
        self.assertEqual(report['financial_summary'], 'Revenue (2025): $240,000.')
        report = gate_valuation({'financial_summary': sentence}, {}, None, sentence)
        self.assertEqual(report['financial_summary'], sentence)


class ValuationReportGateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('valuation_gate_owner', password='x')
        self.pipeline = ZeldaIntelligencePipelineV2()

    def generate(self, raw_text, reply):
        doc = DocumentSource.objects.create(filename='filing.pdf', source_entity='Subject Co', uploaded_by=self.user,
                                            document_type='business_valuation', raw_text_full=raw_text)
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = reply
            result = self.pipeline._generate_valuation_report(doc, {'confidence': 0.5})
            call = anthropic.return_value.messages.create.call_args
            prompt = call.kwargs['messages'][0]['content'] if call else ''
        self.assertNotIn('error', result)
        return BusinessValuationReport.objects.get(document=doc), prompt

    def test_filing_without_multiple_basis_shows_verified_summary_and_no_range(self):
        report, prompt = self.generate(FIXTURE, claude_reply())

        self.assertIsNone(report.valuation_low)
        self.assertIsNone(report.valuation_high)
        for text in ('$478.834 billion', 'FY2026 (fiscal year ended September 26, 2026)', '$416.161 billion',
                     'FY2025 (fiscal year ended September 27, 2025)', ': 15% (', '48.8%', '$132.175 billion',
                     'reported as $478,834 million', 'Consolidated Statements of Operations of Apple Inc.',
                     'consolidated; USD; amounts reported in millions; PDF page 35'):
            with self.subTest(text=text):
                self.assertIn(text, report.financial_summary)
        self.assertNotIn('14.8', report.financial_summary)
        for text in ('No numeric valuation is given', 'Method:', 'Assumptions: none applied', 'Missing inputs:',
                     MISSING_MULTIPLE, '$478.834 billion'):
            with self.subTest(text=text):
                self.assertIn(text, report.valuation_summary)
        self.assertIn('$478.834 billion', prompt)
        self.assertNotIn('"revenue": "$14.8', prompt)

    def test_fabricated_multiple_basis_is_not_a_basis(self):
        reply = claude_reply(multiple_basis={
            'quote': 'Large technology companies trade at 6x to 10x enterprise value to revenue.'})
        report, _ = self.generate(FIXTURE, reply)
        self.assertIsNone(report.valuation_low)
        self.assertIn(MISSING_MULTIPLE, report.valuation_summary)

    def evidence(self, *sentences):
        return FIXTURE + page_marker('page', 90) + '\n' + '\n'.join(sentences) + '\n'

    def assert_withheld(self, report):
        self.assertIsNone(report.valuation_low)
        self.assertIsNone(report.valuation_high)
        self.assertIn('No numeric valuation is given', report.valuation_summary)
        self.assertIn(MISSING_MULTIPLE, report.valuation_summary)
        self.assertNotIn('Estimated enterprise value', report.valuation_summary)
        self.assertEqual(report.range_basis_label, '')
        self.assertIn('$478.834 billion', report.financial_summary)

    def test_supported_ev_revenue_multiple_gives_a_computed_enterprise_value_range(self):
        quote = 'Comparable hardware companies trade at EV/Revenue multiples of 6.0x to 7.5x trailing revenue.'
        report, _ = self.generate(self.evidence(quote), claude_reply(multiple_basis={'quote': quote}))
        self.assertEqual(report.valuation_low, Decimal('2873004000000'))   # 478,834 million x 6.0
        self.assertEqual(report.valuation_high, Decimal('3591255000000'))  # 478,834 million x 7.5
        summary = report.valuation_summary
        for text in ('Estimated enterprise value (EV/Revenue) for Subject Co: $2.873004 trillion to $3.591255 trillion.',
                     'This is enterprise value, not equity value',
                     'Formula: enterprise value = Total net sales, FY2026 (fiscal year ended September 26, 2026) '
                     '× EV/Revenue multiple.',
                     '• Low: $478,834 million × 6.0x = $2,873,004 million',
                     '• High: $478,834 million × 7.5x = $3,591,255 million',
                     '• Total net sales: Consolidated Statements of Operations of Apple Inc. (USD; reported in millions; '
                     'PDF page 35).',
                     f'• EV/Revenue multiple of 6.0x to 7.5x, quoted from the submitted documents (PDF page 90): "{quote}"'):
            with self.subTest(text=text):
                self.assertIn(text, summary)
        self.assertEqual(report.range_basis_label, 'Estimated enterprise value (EV/Revenue)')

    def test_supported_multiple_is_found_in_the_evidence_without_a_model_quote(self):
        report, _ = self.generate(self.evidence('Precedent transactions closed at 7x EV/Sales on annual net sales.'),
                                  claude_reply(multiple_basis=None))
        self.assertEqual(report.valuation_low, Decimal('3351838000000'))
        self.assertEqual(report.valuation_low, report.valuation_high)
        self.assertIn('(PDF page 90): "Precedent transactions closed at 7x EV/Sales', report.valuation_summary)

    def test_private_p_and_l_produces_saved_range_and_chart_from_a_stated_multiple(self):
        from billing.models import ZeldaOrder

        multiple = f'{page_marker("page", 2)}\nComparable transactions closed at 2x to 4x EV/Revenue.\n'
        report, _ = self.generate(private_company_statement() + multiple, claude_reply())

        self.assertEqual(report.valuation_low, Decimal('480001.00'))
        self.assertEqual(report.valuation_high, Decimal('960002.00'))
        self.assertIn('Total Revenue, FY2025', report.financial_summary)
        self.assertIn('• High: $240,000.50 × 4x = $960,002', report.valuation_summary)
        self.assertIn('$480,001 to $960,002', report.valuation_summary)
        self.assertIn('PDF page 2', report.valuation_summary)

        document = report.document
        document.valuation_tier = 'full'
        document.save(update_fields=['valuation_tier'])
        order = ZeldaOrder.objects.create(
            user=self.user, source_document=document, valuation_document=document, product='valuation',
            reports=['valuation'], amount=99, status='ready', paid_at=timezone.now(),
        )
        self.client.force_login(self.user)
        page = self.client.get(reverse('billing:zelda_report', args=[order.pk, 'valuation']))
        self.assertContains(page, 'Estimated valuation range')
        self.assertContains(page, 'Valuation generated')
        self.assertEqual(page.context['report_chart']['rows'],
                         [('Low estimate', Decimal('480001.00')), ('High estimate', Decimal('960002.00'))])

    def test_scales_later_tables_and_future_periods_do_not_produce_wrong_saved_ranges(self):
        multiple = f'{page_marker("page", 2)}\nComparable transactions closed at 2x to 4x EV/Revenue.\n'
        scaled = private_company_statement(currency='(Thousands of U.S. dollars)', revenue='240')
        forecast = private_company_statement().replace('Total Revenue', 'Revenue') + '\n2026 Forecast — Total revenue 900,000\n'
        future = private_company_statement(caption='Year Ended December 31, 2099')
        for raw, low, high, shown, absent in (
            (scaled, 480000, 960000, '$240,000', None),
            (forecast, 480001, 960002, '40.0%', '10.7%'),
            (future, None, None, 'No numeric valuation is given', '$240,000.50'),
        ):
            with self.subTest(raw=raw):
                report, prompt = self.generate(raw + multiple, claude_reply())
                self.assertEqual((report.valuation_low, report.valuation_high), (low, high))
                self.assertIn(shown, report.financial_summary + report.valuation_summary)
                if absent:
                    self.assertNotIn(absent, report.financial_summary + report.valuation_summary + prompt)

    def test_rejected_statements_cannot_put_future_or_reversed_figures_in_any_report_section(self):
        multiple = f'{page_marker("page", 2)}\nComparable transactions closed at 2x to 4x EV/Revenue.\n'
        for raw in (
            private_company_statement(caption='Year Ended December 31, 2099'),
            private_company_statement(caption='Years Ended December 31, 2025 and 2024\n2024 2025',
                                      revenue='$200,000 $240,000.50'),
            private_company_statement(caption='Outlook\nYear Ended December 31, 2025'),
        ):
            with self.subTest(raw=raw):
                report, prompt = self.generate(raw + multiple, claude_reply(
                    business_overview='Revenue was $240,000.50.',
                    financial_summary='Revenue was $240,000.50 and net loss was $12,000.25.',
                    risk_report='Revenue declined and the company is operating at a loss.',
                ))
                self.assertIsNone(report.valuation_low)
                self.assertIsNone(report.valuation_high)
                self.assertEqual(prompt, '')
                self.assertIn('No historical figures could be verified', report.financial_summary)
                report_text = ' '.join([report.business_overview, report.financial_summary,
                                        report.risk_report, report.valuation_summary])
                for inaccurate in ('$240,000.50', '$12,000.25', 'operating at a loss', 'Revenue declined'):
                    self.assertNotIn(inaccurate, report_text)

    def test_usd_k_produces_the_scaled_saved_range(self):
        multiple = f'{page_marker("page", 2)}\nComparable transactions closed at 2x to 4x EV/Revenue.\n'
        report, _ = self.generate(private_company_statement(currency='(USD K)', revenue='240') + multiple,
                                  claude_reply())
        self.assertEqual((report.valuation_low, report.valuation_high), (480000, 960000))
        self.assertIn('$480,000 to $960,000', report.valuation_summary)

    def test_contents_entry_without_revenue_rows_keeps_the_normal_model_review(self):
        raw = (f'{page_marker("page", 1)}\nHarbor Tools LLC\nContents\nProfit and Loss\nTraction\n'
               f'{page_marker("page", 2)}\nHarbor Tools serves 15 industrial customers.\n'
               'Comparable transactions closed at 2x to 4x EV/Revenue.')
        for evidence in (raw, raw.replace('Traction\n', 'Traction\nRevenue $12,000\n')):
            with self.subTest(evidence=evidence):
                report, prompt = self.generate(evidence, claude_reply(
                    business_overview='Harbor Tools makes industrial equipment.',
                    financial_summary='This deck discusses traction.',
                    risk_report='Customer concentration is unclear.',
                ))
                self.assertTrue(prompt)
                self.assertEqual(report.business_overview, 'Harbor Tools makes industrial equipment.')
                self.assertEqual(report.financial_summary, 'This deck discusses traction.')
                self.assertEqual(report.risk_report, 'Customer concentration is unclear.')
                self.assertIsNone(report.valuation_low)

    def test_deck_review_receives_page_text_without_extracted_insights(self):
        raw = (f'{page_marker("page", 1)}\nHarbor Tools LLC\nContents\nProfit and Loss\nTraction\n'
               f'{page_marker("page", 2)}\nHarbor Tools makes spindle kits for machine shops.\n'
               'It sold $240,000 of kits to 85 machine shops.\n'
               'Comparable transactions closed at 2x to 4x EV/Revenue.')
        report, prompt = self.generate(raw, claude_reply(
            business_overview='Harbor Tools makes spindle kits.',
            financial_summary='Company-reported sales of $240,000 to 85 machine shops (page 2). Period unstated.',
        ))
        self.assertIn('Text from page 2:', prompt)
        self.assertIn('Harbor Tools makes spindle kits for machine shops.', prompt)
        self.assertIn('It sold $240,000 of kits to 85 machine shops.', prompt)
        self.assertIn('Company-reported sales', report.financial_summary)
        self.assertIsNone(report.valuation_low)
        self.assertIsNone(report.valuation_high)

    def test_projection_table_gets_a_document_review_without_using_projected_amounts_as_actuals(self):
        raw = (f'{page_marker("page", 1)}\nHarbor Tools makes spindle kits.\n'
               f'{page_marker("page", 2)}\nHarbor Tools LLC\nIncome Statement\nUSD\n2026E 2027P 2028F\n'
               'Total Revenue $900,000 $999,999 $1,500,000\n')
        doc = DocumentSource.objects.create(filename='deck.pdf', source_entity='Harbor Tools',
                                            uploaded_by=self.user, document_type='business_valuation',
                                            raw_text_full=raw)
        chunk = DocumentChunk.objects.create(document=doc, chunk_index=1, page_number=2, token_count=12,
                                             raw_text='Total Revenue $900,000 $999,999 $1,500,000')
        insight = IntelligenceInsight.objects.create(document=doc, category='Revenue', confidence_score=95,
                                                     insight_text='Total Revenue $999,999')
        insight.source_chunks.add(chunk)
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = claude_reply(business_overview='Harbor Tools makes kits.')
            self.assertNotIn('error', self.pipeline._generate_valuation_report(doc, {'confidence': 0.5}))
            request = anthropic.return_value.messages.create.call_args.kwargs
            prompt = request['messages'][0]['content']
        self.assertIn('Zelda filtered forecasts and amounts without a clear period', request['system'])
        self.assertIn('Harbor Tools makes spindle kits.', prompt)
        self.assertNotIn('omitted forecast lines', prompt.lower())
        self.assertNotIn('Forecast lines omitted from historical evidence.', prompt)
        self.assertIn('Text from page 2:\nHarbor Tools LLC\nIncome Statement\nUSD', prompt)
        self.assertNotIn('$999,999', prompt)
        self.assertNotIn('$900,000', prompt)
        report = BusinessValuationReport.objects.get(document=doc)
        self.assertEqual(report.business_overview, 'Harbor Tools makes kits.')
        self.assertIsNone(report.valuation_low)

    def test_mixed_slide_supplies_its_actual_sales_and_customers_without_the_forecast(self):
        actual = '2025 actual revenue was $240,000 from 85 machine shops.'
        forecast = '2026E revenue target: $1,200,000.'
        cases = (
            f'{actual}\n{forecast}',
            f'{forecast}\n{actual}',
            f'{actual} {forecast}',
            f'{actual.rstrip(".")}; {forecast}',
            f'Projected Income Statement\n2026E 2027E\nRevenue $1,200,000 $2,000,000\nActual Results\n{actual}',
            f'Projected Income Statement\n{actual}\nRevenue $1,200,000 $2,000,000',
        )
        for body in cases:
            with self.subTest(body=body):
                raw = f'{page_marker("page", 2)}\nTraction and outlook\n{body}\n'
                doc = DocumentSource.objects.create(filename='mixed.pdf', source_entity='Harbor Tools',
                                                    uploaded_by=self.user, document_type='business_valuation',
                                                    raw_text_full=raw)
                chunk = DocumentChunk.objects.create(
                    document=doc, chunk_index=0, page_number=2, token_count=20, raw_text=body,
                )
                forecast_insight = IntelligenceInsight.objects.create(
                    document=doc, category='Revenue', confidence_score=95, insight_text='Revenue $1,200,000',
                )
                forecast_insight.source_chunks.add(chunk)
                with mock.patch('anthropic.Anthropic') as anthropic:
                    anthropic.return_value.messages.create.return_value = claude_reply(
                        financial_summary='Company-reported 2025 revenue was $240,000 from 85 machine shops (page 2).',
                    )
                    self.assertNotIn('error', self.pipeline._generate_valuation_report(doc, {'confidence': 0.5}))
                    prompt = anthropic.return_value.messages.create.call_args.kwargs['messages'][0]['content']
                self.assertIn('Text from page 2:', prompt)
                self.assertIn(actual.rstrip('.'), prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertNotIn('$2,000,000', prompt)
                self.assertNotIn('Forecast lines omitted from historical evidence.', prompt)
                report = BusinessValuationReport.objects.get(document=doc)
                self.assertIn('85 machine shops', report.financial_summary)
                self.assertIsNone(report.valuation_low)

    def test_model_calculations_are_removed_but_stated_customer_prices_survive(self):
        raw = (f'{page_marker("page", 2)}\n2025 actual revenue was $240,000 from 85 shops.\n'
               'It grew 20%. Support plans cost $50 per customer.\n'
               '2026E forecast revenue per customer is $2,800.\n')
        report, _ = self.generate(raw, claude_reply(
            financial_summary='Revenue rose 20%. This implies approximately $2,824 per customer. '
                              'Support plans cost $50 per customer.',
            risk_report='Revenue was $240,000 from 85 shops. Estimated revenue was $2,800 per customer. '
                        'Implied prior-year revenue was approximately $200,000. Customer concentration is unclear.',
        ))
        self.assertIn('Revenue rose 20%.', report.financial_summary)
        self.assertIn('$50 per customer', report.financial_summary)
        self.assertNotIn('$2,824', report.financial_summary)
        self.assertIn('Customer concentration is unclear.', report.risk_report)
        self.assertIn('$240,000 from 85 shops', report.risk_report)
        self.assertNotIn('$2,800', report.risk_report)
        self.assertNotIn('$200,000', report.risk_report)

    def test_valuation_prompt_preserves_metric_labels_and_omits_instruction_commentary(self):
        source = ('Company-reported 2025 revenue was $240,000. '
                  '400 shops paid for the $49 plan. '
                  'Reported ARR was $1,200,000 with its measurement period unstated.')
        raw = f'{page_marker("page", 2)}\nTraction\n{source}'
        doc = DocumentSource.objects.create(filename='deck.pdf', source_entity='Subject Co',
                                            uploaded_by=self.user, document_type='business_valuation',
                                            raw_text_full=raw)
        financial = ('Revenue (2025): $240,000.\nARR (period unstated): $1,200,000.\n'
                     'Implied approximate customer/order count: Not calculated — per absolute rules, '
                     'no derived metrics are presented.')
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = claude_reply(financial_summary=financial)
            result = self.pipeline._generate_valuation_report(doc, {'confidence': 0.5})
            request = anthropic.return_value.messages.create.call_args.kwargs
        self.assertNotIn('error', result)
        self.assertIn('Describe a calculation only if the submitted document itself', request['system'])
        self.assertIn('Omit all references to this prompt, its rules, its instructions', request['system'])
        prompt = request['messages'][0]['content']
        self.assertIn('Reserve the Revenue bullet for stated revenue or net sales.', prompt)
        self.assertIn('"ARR (period unstated)"', prompt)
        report = BusinessValuationReport.objects.get(document=doc)
        self.assertEqual(report.financial_summary, 'Revenue (2025): $240,000.\nARR (period unstated): $1,200,000.')

    def test_forecast_sections_and_clauses_keep_separately_reported_actuals(self):
        sales = 'We sold $240,000 to 85 machine shops in 2025.'
        cases = (
            ('Forecast\nUSD\n2026 revenue: $1,200,000\nTraction\n' + sales, sales),
            ('Outlook\n2026 revenue: $1,200,000\nCustomers\n' + sales, sales),
            ('Revenue Budget: $1,200,000\nIn 2025 we came in under budget and sold $240,000 to 85 machine shops.',
             'In 2025 we came in under budget and sold $240,000 to 85 machine shops.'),
            ('In 2025 we budgeted carefully and sold $240,000. We budgeted $1,200,000 for next year.',
             'In 2025 we budgeted carefully and sold $240,000.'),
            ('We budgeted $50,000 for marketing and sold $240,000 in 2025.',
             'sold $240,000 in 2025.'),
            ('2025 revenue was $240,000 and we project $1.2 million in 2026.', '2025 revenue was $240,000'),
            ('2025 revenue was $240,000, and we expect $1.2 million in 2026.', '2025 revenue was $240,000'),
            ('Forecast\nSold $240,000 in 2025, on track for $1.2 million in 2026.', 'Sold $240,000 in 2025'),
        )
        for body, actual in cases:
            with self.subTest(body=body):
                raw = f'{page_marker("page", 2)}\nHarbor Tools LLC\n{body}'
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='Company-reported revenue of $240,000 in 2025 (page 2).',
                ))
                self.assertIn(actual, prompt)
                self.assertNotIn('$50,000', prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertNotIn('$1.2 million', prompt)
                self.assertIn('Company-reported revenue of $240,000', report.financial_summary)
                self.assertIsNone(report.valuation_low)

    def test_neutral_subheadings_do_not_end_the_forecast_section(self):
        forecasts = (
            'Financial Forecast\nKey Assumptions\n2026 revenue $1,200,000\n2027 revenue $2,000,000',
            'Projections\nBase Case\nRevenue of $1.2 million in 2026 with 40% margins',
            'Forecast\nUnit Economics\n2026: $1,200,000',
            'Forecast\nGrowth Path\nWe will sell $1.2 million in 2026',
            'Forecast\nGo-To-Market\n2026 revenue $1,200,000',
            'Forecast\nTeam\nRevenue of $1.2 million in 2026',
        )
        for forecast in forecasts:
            with self.subTest(forecast=forecast):
                raw = (f'{page_marker("page", 2)}\n{forecast}\nTraction\n'
                       'We sold $240,000 to 85 machine shops in 2025.\n'
                       'Growth Path\n2027 revenue $2,000,000\n'
                       'Actual Results\nNet loss $12,000')
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='Company-reported 2025 revenue of $240,000 and a net loss of $12,000 (page 2).',
                ))
                self.assertIn('We sold $240,000 to 85 machine shops in 2025.', prompt)
                self.assertIn('Net loss $12,000', prompt)
                for projected in ('$1,200,000', '$2,000,000', '$1.2 million', '40% margins'):
                    self.assertNotIn(projected, prompt)
                self.assertIn('Company-reported 2025 revenue of $240,000', report.financial_summary)
                self.assertIsNone(report.valuation_low)

    def test_dated_forward_wording_does_not_reach_the_valuation_prompt(self):
        for forecast in ('Revenue will reach $1.2 million in 2026.', 'Our goal is $1.2 million in 2026.',
                         "We're on track for $1.2 million in 2026.", 'We aim to sell $1.2 million in 2026.',
                         'We aim to sell $1.2 million.'):
            with self.subTest(forecast=forecast):
                for separator in ('. ', ' and '):
                    raw = f'{page_marker("page", 2)}\n2025 revenue was $240,000{separator}{forecast}'
                    report, prompt = self.generate(raw, claude_reply(
                        financial_summary='Company-reported 2025 revenue was $240,000 (page 2).',
                    ))
                    self.assertIn('2025 revenue was $240,000', prompt)
                    self.assertNotIn('$1.2 million', prompt)
                    self.assertIsNone(report.valuation_low)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_merged_columns_only_supply_the_unambiguous_dated_actual(self, _localdate):
        actual = 'Sold $240,000 to 85 shops in 2025'
        cases = (
            ('Traction 2026 Forecast', 'Revenue $1,200,000'),
            ('Traction 2026 Forecast', '2026 Forecast Revenue $1,200,000'),
            ('Traction Outlook', 'Revenue $1,200,000'),
            ('Traction 2026 Target', 'Revenue $1,200,000'),
            ('Traction 2026 Goals', 'Revenue $1,200,000'),
            ('Traction | FY 2026 Plan', 'Revenue $1,200,000'),
            ('Traction | 2027 Roadmap', 'Revenue $1,200,000'),
            ('Traction 2027', 'Revenue $1,200,000'),
            ('traction + outlook', 'Revenue $1,200,000'),
            ('Traction Guidance', 'Revenue $1,200,000'),
            ('Traction Next Steps', 'Revenue $1,200,000'),
            ('Traction 2026', 'Revenue $1,200,000'),
            ('Traction 2026 Forecast', '\nRevenue $1,200,000'),
            ('Traction Guidance', 'Pipeline $1,200,000'),
            ('Traction Vision', 'Revenue $1,200,000'),
            ('Milestones Outlook', 'Revenue $1,200,000'),
            ('Traction Roadmap', 'Revenue $1,200,000'),
            ('Traction Expansion', 'Sales $1,200,000'),
            ('Results Year 2', 'Revenue $1,200,000'),
            ('Traction Where We Are Going', 'Pipeline $1,200,000'),
            ('Our Traction Our Plan', 'Revenue $1,200,000'),
            ('', 'Annual Revenue $1,200,000'),
        )
        for heading, tail in cases:
            body = f'{heading}\n{actual} {tail}'
            raw = f'{page_marker("page", 2)}\n{body}'
            with self.subTest(heading=heading, tail=tail):
                doc = DocumentSource.objects.create(
                    filename='two-columns.pdf', source_entity='Harbor Tools', uploaded_by=self.user,
                    document_type='business_valuation', raw_text_full=raw,
                )
                chunk = DocumentChunk.objects.create(
                    document=doc, chunk_index=0, page_number=2, token_count=20, raw_text=body,
                )
                insight = IntelligenceInsight.objects.create(
                    document=doc, category='Revenue', confidence_score=95, insight_text='Revenue $1,200,000',
                )
                insight.source_chunks.add(chunk)
                with mock.patch('anthropic.Anthropic') as anthropic:
                    anthropic.return_value.messages.create.return_value = claude_reply(
                        financial_summary='Company-reported 2025 revenue of $240,000 from 85 shops (page 2).',
                    )
                    self.assertNotIn('error', self.pipeline._generate_valuation_report(doc, {'confidence': 0.5}))
                    request = anthropic.return_value.messages.create.call_args.kwargs
                    prompt = request['messages'][0]['content']
                self.assertIn(actual, prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertIn('Zelda filtered forecasts and amounts without a clear period', request['system'])
                self.assertNotIn('Zelda filtered forecasts', prompt)
                report = BusinessValuationReport.objects.get(document=doc)
                self.assertIn('$240,000', report.financial_summary)
                self.assertIsNone(report.valuation_low)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_ordinary_plan_and_goal_titles_keep_reported_revenue(self, _localdate):
        company_revenue = 'Harbor Tools had $240,000 of revenue in 2025 from 85 machine shops.'
        reported_revenue = 'Revenue was $240,000 in 2025 from 85 machine shops.'
        cases = (
            ('Business Plan', company_revenue),
            ('Our Goals', reported_revenue),
            ('Pricing Plans', reported_revenue),
            ('Customer Goals', reported_revenue),
            ('Mission and Goals', reported_revenue),
            ('Onboarding Targets', reported_revenue),
            ('Travel Budget', reported_revenue),
            ('Traction 2026', 'YTD revenue was $240,000 from 85 machine shops.'),
            ('Traction 2026', '2025 revenue: $240,000 from 85 machine shops'),
        )
        for heading, actual in cases:
            with self.subTest(heading=heading):
                raw = f'{page_marker("page", 2)}\n{heading}\n{actual}'
                report, prompt = self.generate(raw, claude_reply(financial_summary=actual))
                self.assertIn(f'{heading}\n{actual}', prompt)
                self.assertEqual(report.financial_summary, actual)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_merged_row_filter_preserves_explicitly_dated_revenue(self, _localdate):
        cases = (
            'In 2025 revenue $240,000 from 85 machine shops.',
            'Sold $200,000 in 2024. In 2025 Revenue $240,000.',
            'Sold $240,000 in 2025 Revenue $200,000 in 2024.',
            'Sold $240,000 in 2025 Revenue $200,000 (FY2024).',
            'Revenue grew from $200,000 in 2024 to $240,000 in 2025.',
        )
        for row in cases:
            with self.subTest(row=row):
                raw = f'{page_marker("page", 2)}\nTraction 2026\n{row}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(row, prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_merged_amounts_require_a_completed_period_in_either_order(self, _localdate):
        actual = 'Sold $240,000 to 85 shops in 2025'
        leading_date = '2025: $240,000 sold to 85 shops'
        prefixed_prose = 'In 2025, Harbor Tools had $240,000 of revenue from 85 shops'
        cases = [
            (f'{actual} {trailing}', actual, excluded)
            for trailing, excluded in (
                ('Revenue of $1.2 million', '$1.2 million'),
                ('ARR $1,200,000', '$1,200,000'),
                ('$1,200,000', '$1,200,000'),
                ('Bookings $1,200,000', '$1,200,000'),
                ('Goal: $1,200,000', '$1,200,000'),
            )
        ] + [
            (f'Revenue $1,200,000 {actual}', actual, '$1,200,000'),
            (f'{leading_date} Revenue $1,200,000', leading_date, '$1,200,000'),
            (f'Revenue $1,200,000 {leading_date}', leading_date, '$1,200,000'),
            (f'Revenue $1,200,000 {prefixed_prose}', prefixed_prose, '$1,200,000'),
        ]
        for row, expected, excluded in cases:
            with self.subTest(row=row):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{row}'
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='Company-reported 2025 revenue was $240,000.',
                ))
                self.assertIn(expected, prompt)
                self.assertNotIn(excluded, prompt)
                self.assertEqual(report.financial_summary, 'Company-reported 2025 revenue was $240,000.')

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_merged_row_can_keep_multiple_dated_amounts_after_filtering_undated_ones(self, _localdate):
        actual = 'Sold $240,000 to 85 shops in 2025'
        dated_margin = 'Gross margin 42% in 2025'
        raw = (f'{page_marker("page", 2)}\nTraction Vision\nRevenue $1.2 million {actual} '
               f'Bookings $2,000,000 {dated_margin} EBITDA $30,000')
        _, prompt = self.generate(raw, claude_reply())
        for retained in (actual, dated_margin):
            self.assertIn(retained, prompt)
        for excluded in ('$1.2 million', '$2,000,000', '$30,000'):
            self.assertNotIn(excluded, prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_introductory_completed_year_covers_the_full_history_sentence(self, _localdate):
        sentences = (
            'In 2025 we sold 4,000 inserts at $60 each for $240,000 in revenue.',
            'In 2025, we signed 85 shops and booked $240,000 in revenue.',
            'In 2025 we raised $500,000 and sold $240,000 of tooling.',
        )
        for title in ('Traction', 'Financial Goals'):
            for sentence in sentences:
                with self.subTest(title=title, sentence=sentence):
                    raw = f'{page_marker("page", 2)}\n{title}\n{sentence}'
                    report, prompt = self.generate(raw, claude_reply(
                        financial_summary='Company-reported 2025 revenue was $240,000.',
                    ))
                    self.assertIn(sentence, prompt)
                    self.assertIn('$240,000', report.financial_summary)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_merged_row_leaves_independent_pricing_and_dated_details_intact(self, _localdate):
        cases = (
            'Basic plan $49 per month; 85 shops subscribed in 2025',
            'Sold $240,000 in 2025, or $2,824 per shop.',
            'Sold $240,000 in 2025, with a 40% gross margin.',
            'Revenue was $180,000 (2024) and $240,000 (2025).',
        )
        for row in cases:
            with self.subTest(row=row):
                raw = f'{page_marker("page", 2)}\nTraction\n{row}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(row, prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_merge_filter_respects_sentence_boundaries_and_standalone_amounts(self, _localdate):
        sentence = 'In 2025 we raised $500,000 and sold $240,000 of tooling.'
        actual = 'Sold $240,000 to 85 shops in 2025'
        introductory = 'In 2025 we sold $240,000 to 85 shops'
        cases = (
            (f'{sentence} Revenue $1,200,000', sentence),
            (f'Revenue $1,200,000 per month; {actual}', actual),
            (f'{introductory} Revenue of $1,200,000', introductory),
            (f'{introductory} and forecast ARR of $1,200,000', introductory),
        )
        for row, retained in cases:
            with self.subTest(row=row):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{row}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'Traction Vision\n{retained}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertNotIn('per month;', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_introductory_year_does_not_cover_a_detached_metric_label(self, _localdate):
        base = 'In 2025 we sold $240,000'
        cases = (
            ('Traction Vision', f'{base} to shops and distributors', 'Revenue $1,200,000'),
            ('Traction Vision', 'In 2025, we sold $240,000 with 85 shops', 'Revenue of $1.2 million'),
            ('Traction Vision', f'{base} to shops including resellers', 'Bookings $1,200,000'),
            ('Traction Vision', 'For 2025 we booked $240,000 from shops and distributors', 'Annual Revenue $1,200,000'),
            ('Traction Outlook', f'• {base} to 85 shops and 3 distributors', 'ARR $1,200,000'),
            ('Traction Outlook', f'• {base} to shops and resellers', 'ARR $1,200,000'),
        )
        for heading, actual, detached in cases:
            with self.subTest(heading=heading, actual=actual, detached=detached):
                raw = f'{page_marker("page", 2)}\n{heading}\n{actual} {detached}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertNotIn('$1.2 million', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_introductory_year_stops_at_a_linked_forward_looking_clause(self, _localdate):
        actual = 'In 2025 we sold $240,000'
        for outlook in (
            'and project $1,200,000 in revenue.',
            'and expect $1,200,000 next year.',
            'and plan to reach $1,200,000',
            'with a pipeline of $1,200,000',
            'and aim for $1,200,000',
            'with a $1,200,000 run rate goal',
            'and anticipate $1,200,000',
            'and could reach $1,200,000 at scale',
            'and may reach $1,200,000 at scale',
            'and are on track for $1,200,000.',
            'and are on track for\n$1,200,000.',
            "and we're on track to reach $1,200,000.",
            'and hope to hit $1,200,000.',
            'and are hoping to hit $1,200,000.',
            'and intend to reach $1,200,000.',
            'and see a path to $1,200,000.',
        ):
            with self.subTest(outlook=outlook):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{actual} {outlook}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_unquantified_intent_does_not_put_historical_rows_in_forecast_scope(self, _localdate):
        intent = 'The company intends to expand its distribution network.'
        actual = 'FY2025: $240,000 in sales.'
        raw = f'{page_marker("page", 2)}\nCompany update\n{intent}\n{actual}'
        _, prompt = self.generate(raw, claude_reply())
        self.assertIn(f'{intent}\n{actual}', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_prose_punctuation_does_not_hide_unanchored_amounts(self, _localdate):
        actual = 'In 2025 we sold $240,000'
        for row in (
            f'{actual}. Our ARR is $1,200,000.',
            f'{actual} Revenue $1,200,000.',
            f'Revenue $1,200,000. {actual}.',
        ):
            with self.subTest(row=row):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{row}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(actual, prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_linked_actual_figures_stay_intact_before_sentence_punctuation(self, _localdate):
        for actual in (
            'In 2025 we had revenue of $240,000 and EBITDA of $30,000.',
            'In 2025 we sold $240,000 and EBITDA was $30,000.',
            'In 2025 we sold $240,000, gross margin 40% and EBITDA $30,000.',
            'In 2025 we sold $240,000 with net revenue of $200,000 in 2025.',
            'In 2025 we sold $240,000 and gross profit of $60,000.',
            'In 2025 we sold $240,000 of which $60,000 was from repeat buyers.',
            'In 2025 we sold $240,000 and then spent $180,000.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_dated_sentences_keep_attached_revenue_and_income_figures(self, _localdate):
        for actual in (
            'In 2025 we sold 4,000 inserts for total sales of $240,000.',
            'In 2025 we sold 2,500 kits and 1,500 inserts for revenue of $240,000.',
            'In 2025 we sold $240,000 of tooling and recorded a net loss of $35,000.',
            'In 2025 we sold 4,000 inserts, revenue of $240,000.',
            'In 2025 we sold 4,000 inserts with sales of $240,000.',
            'In 2025 we sold 4,000 inserts for annual revenue of $240,000.',
            'In 2025 we sold 4,000 inserts: revenue $240,000.',
            'In 2025 we sold 4,000 inserts for total sales of €240,000.',
            'In 2025 we sold 4,000 inserts for total sales of $240,000 to 85 shops.',
            'In 2025 we sold 4,000 inserts at $60 each for $240,000 in revenue and EBITDA of $30,000.',
            'Revenue was $240,000 in 2025, EBITDA $30,000.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_projected_labels_and_sentence_breaks_end_metric_inheritance_cleanly(self, _localdate):
        sales = 'In 2025 we sold $240,000'
        count = 'In 2025 we sold 4,000 inserts'
        for mixed, actual in (
            (f'{count} for projected total sales of $1,200,000.', count),
            (f'{sales} and revenue goal of $1,200,000.', sales),
            (f'{sales} with net revenue target of $1,200,000.', sales),
            (f'{sales}: projected revenue $1,200,000.', sales),
            (f'{sales} Goal: Revenue $1,200,000.', sales),
            ('Revenue was $240,000 in 2025. And EBITDA $1,200,000.', 'Revenue was $240,000 in 2025'),
        ):
            with self.subTest(mixed=mixed):
                raw = f'{page_marker("page", 2)}\nTraction Vision\n{mixed}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_connectors_do_not_give_merged_financial_columns_a_period(self, _localdate):
        sales = 'In 2025 we sold $240,000'
        customer_sales = 'In 2025, we sold $240,000 to 85 shops'
        distributor_sales = f'{sales} to shops and distributors'
        cases = (
            (customer_sales, ', Revenue $1,200,000', '$1,200,000'),
            (f'{sales} to shops', ' with ARR $1,200,000', '$1,200,000'),
            (customer_sales, ': Revenue $1,200,000', '$1,200,000'),
            (distributor_sales, ' and Annual Revenue $1,200,000', '$1,200,000'),
            (customer_sales, ', Net Income $400,000', '$400,000'),
            (customer_sales, ', Gross Profit $600,000', '$600,000'),
            (customer_sales, ', Sales $1,200,000', '$1,200,000'),
            (customer_sales, ' with MRR of $1,200,000 next year.', '$1,200,000'),
            (customer_sales, ' and Bookings of $1,200,000', '$1,200,000'),
            (sales, ' with net revenue of $1,200,000 by 2027.', '$1,200,000'),
            ('Revenue was $240,000 in 2025', ', Net Income $400,000.', '$400,000'),
        )
        for heading in ('Traction Vision', 'Traction Outlook'):
            for actual, tail, excluded in cases:
                with self.subTest(heading=heading, tail=tail):
                    raw = f'{page_marker("page", 2)}\n{heading}\n{actual}{tail}'
                    report, prompt = self.generate(raw, claude_reply(
                        financial_summary='Company-reported sales were $240,000 in 2025 (page 2).',
                    ))
                    self.assertIn(f'\n{actual}\n', prompt)
                    self.assertNotIn(excluded, prompt)
                    self.assertIn('$240,000', report.financial_summary)
                    self.assertIsNone(report.valuation_low)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_merged_revenue_columns_cannot_inherit_dates_from_monetary_totals(self, _localdate):
        cases = (
            ('we shipped $240,000 of tooling to 85 shops', 'Revenue'),
            ('we recorded $240,000 from 85 shops', 'Revenue'),
            ('we sold 4,000 inserts worth $240,000', 'ARR'),
            ('we delivered $240,000 in orders', 'Revenue'),
            ('we closed $240,000 of business', 'Sales'),
            ('our 85 shops bought $240,000', 'Bookings'),
            ('we made $240,000 selling tooling', 'Revenue'),
            ('we billed $240,000', 'MRR'),
            ('we shipped 240,000 USD of tooling', 'Revenue'),
            ('we billed USD 240,000', 'Revenue'),
            ('we billed CHF 240,000', 'Revenue'),
            ('we billed 240,000€', 'Revenue'),
            ('we billed USD 2024', 'Revenue'),
            ('we billed 2024 USD', 'Revenue'),
            ('net revenue was $240,000 per month', 'ARR'),
        )
        for body, label in cases:
            actual = f'In 2025 {body}'
            with self.subTest(actual=actual, label=label):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}, {label} $1,200,000'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_stated_revenue_stays_linked_after_unit_prices_and_non_revenue_amounts(self, _localdate):
        for actual in (
            'In 2025 we sold 4,000 inserts, revenue of $240,000.',
            'In 2025 we sold 4,000 inserts at USD 60 each, revenue of $240,000.',
            'In 2025 we charged 60 USD per month, revenue of $240,000.',
            'In 2025 we recorded a net loss of $35,000, revenue of $240,000.',
            'In 2025 we recorded $35,000 in operating costs, revenue of $240,000.',
            'In 2025 we raised $500,000, revenue of $240,000.',
            'In 2025 the company billed USD 240,000 and reported operating income of $20,000.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_prose_keeps_stated_revenue_after_other_dollar_figures(self, _localdate):
        for actual in (
            'In 2025 we took a $50,000 loan and booked revenue of $240,000.',
            'In 2025 our average order was $2,800, with revenue of $240,000.',
            'In 2025 we sold 4,000 inserts at $60, for revenue of $240,000.',
            'In 2025 we sold 4,000 inserts at $60 apiece, revenue of $240,000.',
            'In 2025 our inserts were priced at $60, with revenue of $240,000.',
            'In 2025 we invested $50,000 in equipment, revenue of $240,000.',
            'In 2025 we received a $50,000 grant and revenue of $240,000.',
            'In 2025 we sold 4,000 inserts at an average price of $60 for total sales of $240,000.',
            'In 2025 we won a $100,000 contract, bringing total sales of $240,000.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}'
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='The deck states company-reported FY2025 revenue of $240,000 (page 2).',
                ))
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertIn('$240,000', report.financial_summary)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_revenue_prose_still_excludes_forecasts_and_merged_labels(self, _localdate):
        loan = 'In 2025 we took a $50,000 loan'
        grant = 'In 2025 we received a $50,000 grant'
        sales = 'In 2025 we shipped $240,000 to 85 shops'
        cases = (
            (f'{loan} and booked revenue of $240,000', ', ARR $1,200,000'),
            ('In 2025 our average order was $2,800, with revenue of $240,000', ', Sales: $1,200,000'),
            ('In 2025 we sold 4,000 inserts at $60, for revenue of $240,000', ', Revenue of $1,200,000'),
            (loan, ', Revenue of $1,200,000'),
            (sales, ' with MRR $1,200,000'),
            (sales, ' and expect revenue of $1,200,000'),
            (loan, ' and booked revenue of $1,200,000 by 2027.'),
            (grant, ', bringing total sales of $1,200,000 next fiscal year.'),
            (grant, ', bringing total sales of $1,200,000 for the coming year.'),
            (grant, ', bringing projected total sales of $1,200,000.'),
        )
        for actual, excluded_tail in cases:
            with self.subTest(actual=actual, excluded_tail=excluded_tail):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}{excluded_tail}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_revenue_prose_does_not_depend_on_the_earlier_amounts_label(self, _localdate):
        for actual in (
            'In 2025 we won a $100,000 contract, with revenue of $240,000.',
            'In 2025 our typical order was $2,800, with revenue of $240,000.',
            'In 2025 we bought a $40,000 van and revenue of $240,000.',
            'In 2025 we signed a $35,000 lease, with revenue of $240,000.',
            'In 2025 salaries were $90,000, revenue of $240,000.',
            'In 2025 our rent was $24,000 and revenue of $240,000.',
            'In 2025 our largest deal was $95,000, with net sales of $240,000.',
            'In 2025 payroll was $75,000 and revenue of $240,000.',
            'In 2025 we had a $20,000 marketing budget, with revenue of $240,000.',
            'In 2025 we ran a $50,000 pilot, with ARR of $240,000.',
            'In 2025 we won a $100,000 contract, and revenue was $240,000.',
            'In 2025 we bought a $40,000 van and booked revenue of $240,000.',
            'In 2025 we sold $240,000 with net revenue of $200,000.',
            'In 2025 we sold $240,000 with MRR of $20,000.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_revenue_prose_requires_a_historical_link_when_other_money_is_present(self, _localdate):
        contract = 'In 2025 we won a $100,000 contract'
        pilot = 'In 2025 we ran a $50,000 pilot'
        sales = 'In 2025 we sold $240,000'
        for actual, excluded in (
            (contract, ', Revenue $1,200,000'),
            (contract, ', Revenue of $1,200,000'),
            (contract, ' and Annual Revenue: $1,200,000'),
            (contract, ': revenue $1,200,000'),
            (pilot, ' with ARR $1,200,000'),
            (sales, ', bringing Revenue $1,200,000'),
            (contract, ', bringing revenue of $1,200,000 next year.'),
            (pilot, ', with ARR of $1,200,000 for the coming year.'),
            (contract, ' and revenue was $1,200,000 by 2027.'),
            (f'{contract}, with revenue of $240,000', ', Revenue $1,200,000'),
        ):
            with self.subTest(actual=actual, excluded=excluded):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}{excluded}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2027, 1, 1))
    def test_capitalized_revenue_predicates_and_punctuation_only_acronyms_start_columns(self, _localdate):
        actual = 'In 2025 we sold $240,000 of tooling'
        for tail in (
            ', Revenue was $1,200,000',
            ', Revenue totaled $1,200,000',
            ', Annual Revenue totalled $1,200,000',
            ' Revenue reached $1,200,000',
            ', ARR of $1,200,000',
            ': MRR of $1,200,000',
        ):
            with self.subTest(tail=tail):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}{tail}'
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='The company reports $240,000 in 2025 tooling sales (page 2).',
                ))
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertIsNone(report.valuation_low)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2027, 1, 1))
    def test_connected_revenue_predicates_and_acronyms_keep_the_historical_clause(self, _localdate):
        for actual in (
            'In 2025 we took a $50,000 loan and our revenue was $240,000.',
            'In 2025 we signed a $35,000 lease, and revenue totaled $240,000.',
            'In 2025 we won a $100,000 contract, with ARR of $240,000.',
            'In 2025 our typical order was $2,800 and MRR of $20,000.',
            'In 2025 we sold $240,000 and recorded ARR of $240,000.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2027, 1, 1))
    def test_pricing_plans_do_not_mark_historical_valuation_pages_as_filtered(self, _localdate):
        standalone_revenue = 'In 2025 revenue was $240,000.'
        for body in (
            'In 2025, 400 shops paid for our $49 plan, for revenue of $240,000.',
            f'Shops subscribe to our $49 plan.\n{standalone_revenue}',
            f'We sell $49 and $199 plans.\n{standalone_revenue}',
            f'Most customers choose the $99 plan.\n{standalone_revenue}',
            f'Shops subscribe to our $49/month plan.\n{standalone_revenue}',
            'Revenue of $240,000 in 2025 from 400 shops on the $49 plan.',
            'In 2025 revenue was $240,000 from 400 shops on the $49/month plan.',
            'In 2025 we beat our $200,000 goal with revenue of $240,000.',
        ):
            with self.subTest(body=body):
                slide = f'Traction\n{body}'
                self.assertFalse(names_forecast(body))
                self.assertEqual(valuation_historical_text(slide), (slide, False))
                raw = f'{page_marker("page", 2)}\n{slide}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{slide}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2027, 1, 1))
    def test_saved_revenue_insight_that_mentions_a_plan_price_reaches_the_prompt(self, _localdate):
        sentence = 'Revenue of $240,000 in 2025 from 400 shops on the $49 plan.'
        doc = DocumentSource.objects.create(
            filename='pricing.pdf', source_entity='Harbor Tools', uploaded_by=self.user,
            document_type='business_valuation', raw_text_full=f'{page_marker("page", 2)}\nTraction\n{sentence}',
        )
        chunk = DocumentChunk.objects.create(
            document=doc, chunk_index=0, page_number=2, token_count=20, raw_text=sentence,
        )
        insight = IntelligenceInsight.objects.create(
            document=doc, category='Revenue', confidence_score=95, insight_text=sentence,
        )
        insight.source_chunks.add(chunk)
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = claude_reply()
            result = self.pipeline._generate_valuation_report(doc, {'confidence': 0.5})
            request = anthropic.return_value.messages.create.call_args.kwargs
        self.assertNotIn('error', result)
        self.assertIn(f'[Revenue | 95% confidence] {sentence}', request['messages'][0]['content'])
        self.assertNotIn('Zelda filtered forecasts', request['system'])

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2027, 1, 1))
    def test_comparable_multiples_do_not_put_implied_valuations_in_report_prose(self, _localdate):
        actual = 'In 2025 we sold $240,000 of tooling with ARR of $1,200,000.'
        raw = (f'{page_marker("page", 2)}\nTraction\n{actual}\n'
               'Comparable transactions closed at 2x to 4x EV/Revenue.')
        reply = claude_reply(
            business_overview='The business sells tooling. Estimated enterprise value is $4,800,000.',
            financial_summary='Company-reported 2025 sales were $240,000. The multiples imply $2,400,000.',
            risk_report='The 2x to 4x comparable implies a valuation range of $480,000 to $4,800,000. '
                        'The ARR period is unclear.',
            valuation_summary='Indicative valuation of $4,800,000.',
            valuation_low=480000, valuation_high=4800000,
        )
        report, prompt = self.generate(raw, reply)
        self.assertIn(actual, prompt)
        self.assertIn('The business sells tooling.', report.business_overview)
        self.assertIn('$240,000', report.financial_summary)
        self.assertIn('The ARR period is unclear.', report.risk_report)
        for field in ('business_overview', 'financial_summary', 'risk_report', 'valuation_summary'):
            for estimate in ('$480,000', '$2,400,000', '$4,800,000'):
                self.assertNotIn(estimate, getattr(report, field))
        self.assertIsNone(report.valuation_low)
        self.assertIsNone(report.valuation_high)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2027, 1, 1))
    def test_forward_labels_after_an_amount_do_not_erase_the_historical_clause(self, _localdate):
        actual = 'In 2025 we sold $240,000 of tooling'
        for forecast in (
            'revenue of $1.2M target',
            'revenue of $1,200,000 goal',
            'revenue of $1,200,000 planned',
            'revenue of $1,200,000 projected',
            'with ARR of $1,200,000 (target for FY2027)',
            'revenue of $1,200,000 — goal for 2027',
        ):
            for separator in (', ', '\n'):
                with self.subTest(forecast=forecast, separator=separator):
                    raw = f'{page_marker("page", 2)}\nTraction\n{actual}{separator}{forecast}'
                    _, prompt = self.generate(raw, claude_reply())
                    self.assertIn(f'\n{actual}\n', prompt)
                    self.assertNotIn('$1,200,000', prompt)
                    self.assertNotIn('$1.2M', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_forward_period_applies_only_to_its_own_amount(self, _localdate):
        sales = 'In 2025 we sold $240,000'
        sales_with_count = 'In 2025 we sold 4,000 inserts for sales of $240,000'
        cases = (
            (sales, ' with revenue of $1,200,000 by 2027.'),
            (sales, ', with ARR of $1,200,000 next year.'),
            (sales, ' and recorded a net loss of $1,200,000 by FY2027.'),
            (sales, ' and gross profit of $1,200,000 next fiscal year.'),
            (sales, ', with ARR of $1,200,000 in revenue next calendar year.'),
            (sales, ' with sales of $1,200,000 (2027).'),
            (sales_with_count, ', with ARR of $1,200,000 by 2027.'),
            (sales_with_count, ', with ARR of $1,200,000 next year.'),
        )
        for actual, tail in cases:
            with self.subTest(tail=tail):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}{tail}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_completed_period_covers_totals_after_counts_and_attributed_metrics(self, _localdate):
        for actual in (
            'In 2025 we sold 4,000 inserts at $60 each for total sales of $240,000.',
            'In 2025 we sold $240,000 and posted EBITDA of $30,000.',
            'In 2025 we sold $240,000 and incurred a loss of $35,000.',
            'In 2025 we sold $240,000 and reported operating income $20,000.',
            'In 2025 we sold $240,000 with gross margin of 40%.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction\n{actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 31))
    def test_reversed_merge_gives_the_introductory_year_to_the_following_clause(self, _localdate):
        for actual in (
            'In 2025 we sold $240,000 to 85 shops',
            'In 2025 we raised $500,000 and sold $240,000 of tooling.',
        ):
            with self.subTest(actual=actual):
                raw = f'{page_marker("page", 2)}\nTraction Vision\nRevenue $1,200,000 {actual}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn(f'\n{actual}\n', prompt)
                self.assertNotIn('$1,200,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_forecast_sections_accept_completed_period_revenue_stated_in_prose(self, _localdate):
        actuals = (
            'Harbor Tools had $240,000 of revenue in 2025 from 85 machine shops.',
            'Revenue was $240,000 in 2025 from 85 machine shops.',
            'In 2025, Harbor Tools had $240,000 of revenue from 85 machine shops.',
            'Harbor Tools had $240,000 of revenue in 2025 from machine shops.',
        )
        for heading, actual in zip(('Plan', 'Financial Plan', 'Revenue Targets', '2026 Goals'), actuals):
            with self.subTest(heading=heading):
                raw = (f'{page_marker("page", 2)}\n{heading}\n{actual}\nRevenue $1,200,000\n'
                       'Revenue was $2,000,000 in 2026.\n'
                       'If Harbor Tools had $3,000,000 of revenue in 2025, it could expand.')
                report, prompt = self.generate(raw, claude_reply(financial_summary=actual))
                self.assertIn(actual, prompt)
                for unsupported in ('$1,200,000', '$2,000,000', '$3,000,000'):
                    self.assertNotIn(unsupported, prompt)
                self.assertEqual(report.financial_summary, actual)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_duplicate_revenue_rows_cannot_inherit_a_heading_year(self, _localdate):
        for actual in ('Revenue $240,000', '2025 Revenue $240,000', 'FY 2025 Revenue $240,000'):
            with self.subTest(actual=actual):
                raw = (f'{page_marker("page", 2)}\nForecast\n2025 Results\n{actual}\n'
                       'Total Revenue $1,200,000')
                _, prompt = self.generate(raw, claude_reply())
                self.assertNotIn('$1,200,000', prompt)
                if '2025' in actual:
                    self.assertIn(actual, prompt)
                else:
                    self.assertNotIn('$240,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_revenue_growth_can_name_two_completed_periods_in_a_forecast_section(self, _localdate):
        actual = 'Revenue grew from $180,000 in 2024 to $240,000 in 2025.'
        raw = (f'{page_marker("page", 2)}\nForecast\n{actual}\n'
               'Revenue grew from $240,000 in 2025 to $1,200,000 in 2026.\n'
               'Revenue grew from $240,000 in 2025 to $2,000,000 in 2024.')
        _, prompt = self.generate(raw, claude_reply())
        self.assertIn(actual, prompt)
        self.assertNotIn('$1,200,000', prompt)
        self.assertNotIn('$2,000,000', prompt)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_historical_headings_restore_dated_revenue_without_reopening_forecasts(self, _localdate):
        cases = (
            ('Traction', '2025 revenue: $240,000 from 85 machine shops.'),
            ('Customers', '85 machine shops bought $240,000 of tooling from us in 2025.'),
            ('Results', 'Revenue of $240,000 in 2025.'),
            ('Past Performance', 'Our 2025 sales were $240,000.'),
            ('2025 Results', 'Revenue: $240,000.'),
            ('2025', 'Revenue: $240,000.'),
        )
        for heading, actual in cases:
            with self.subTest(heading=heading):
                raw = (f'{page_marker("page", 2)}\nOutlook\n2026 revenue $1,200,000\n'
                       f'{heading}\n{actual}\nKey Assumptions\n2026 revenue $2,000,000')
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='Company-reported 2025 revenue of $240,000 (page 2).',
                ))
                self.assertIn(f'{heading}\n{actual}', prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertNotIn('$2,000,000', prompt)
                self.assertIn('$240,000', report.financial_summary)
                self.assertIsNone(report.valuation_low)

    @mock.patch('zelda_api.financial_statements.timezone.localdate', return_value=date(2026, 12, 30))
    def test_forward_phrasing_and_ambiguous_forecast_rows_are_excluded(self, _localdate):
        cases = (
            'Revenue is expected to reach $1.2 million in 2026.',
            'Sales will double to $1.2 million in 2026.',
            'We should reach $1.2 million in 2026.',
            'Revenue of $1.2 million next year.',
            'Targeting $1.2 million in 2026.',
            'Aiming for $1.2 million in 2026.',
            'Forecast\nGenerated $1.2 million in 2026.',
            'Forecast\nSold $1.2 million with 40% margins.',
            'Forecast\nSold $1.2 million to 2025 machine shops.',
            'Forecast\nSold $1.2 million for 2025 customers.',
            'Forecast\nClosed $2,000,000 in new contracts.',
            'Forecast\nTraction\n2025 revenue: $240,000\n2026 revenue: $1.2 million',
            'Forecast\nSold $1.2 million and $2,000,000 in 2025.',
        )
        for body in cases:
            with self.subTest(body=body):
                raw = f'{page_marker("page", 2)}\nHarbor Tools makes spindle kits.\n{body}'
                _, prompt = self.generate(raw, claude_reply())
                self.assertIn('Harbor Tools makes spindle kits.', prompt)
                for excluded in ('$1.2 million', '$2,000,000', '40% margins'):
                    self.assertNotIn(excluded, prompt)
                if '$240,000' in body:
                    self.assertIn('2025 revenue: $240,000', prompt)

    def test_mixed_year_table_keeps_only_aligned_actual_cells(self):
        tables = (
            '2025A / 2026E\nUSD\nActual Revenue $240,000 $1,200,000\nCustomers 85 110\nNet income $60,000',
            'Revenue 2025A 2026E\nRevenue $240,000 $1,200,000\nCustomers 85 110\nNet income $60,000',
            '| Metric | 2026P | 2025A |\n|Revenue|$1,200,000|$240,000|\n'
            '| Customers | 110 | 85 |\n| Net income | | $60,000 |',
        )
        for table in tables:
            with self.subTest(table=table):
                raw = (f'{page_marker("page", 2)}\nHarbor Tools LLC\n{table}\nProduct\n'
                       'We make spindle kits for machine shops.')
                report, prompt = self.generate(raw, claude_reply(
                    financial_summary='Company-reported 2025 revenue of $240,000 from 85 customers (page 2).',
                ))
                self.assertRegex(prompt.lower(), r'2025a (?:actual )?revenue: \$240,000')
                self.assertIn('2025a customers: 85', prompt.lower())
                self.assertIn('We make spindle kits for machine shops.', prompt)
                self.assertNotIn('$1,200,000', prompt)
                self.assertNotIn('$60,000', prompt)
                self.assertIn('85 customers (page 2)', report.financial_summary)
                self.assertIsNone(report.valuation_low)

    def test_quote_from_a_projection_page_is_not_a_valuation_multiple(self):
        multiple = 'Comparable companies trade at 8x EV/Revenue.'
        projections = f'{page_marker("page", 2)}\nProjected Income Statement\n2027P 2028P\n{multiple}'
        report, _ = self.generate(private_company_statement() + projections,
                                  claude_reply(multiple_basis={'quote': multiple}))
        self.assertIn('FY2025', report.financial_summary)
        self.assertIsNone(report.valuation_low)
        self.assertIsNone(report.valuation_high)

    def test_forecast_clause_is_not_a_valuation_basis_even_if_quote_omits_the_qualifier(self):
        multiple = 'our enterprise value will be 8x annual revenue'
        projections = f'{page_marker("page", 2)}\nIn 2026 we expect {multiple}.\n'
        report, prompt = self.generate(private_company_statement() + projections,
                                       claude_reply(multiple_basis={'quote': multiple}))
        self.assertNotIn(multiple, prompt)
        self.assertIn('FY2025', report.financial_summary)
        self.assertIsNone(report.valuation_low)
        self.assertIsNone(report.valuation_high)

    def test_zero_or_negative_revenue_preserves_figures_without_an_enterprise_value(self):
        multiple = f'{page_marker("page", 2)}\nComparable transactions closed at 2x to 3x EV/Revenue.\n'
        for revenue in ('$0.00', '-$500.00'):
            with self.subTest(revenue=revenue):
                report, _ = self.generate(private_company_statement(revenue=revenue) + multiple, claude_reply())
                self.assertIsNone(report.valuation_low)
                self.assertIn('Total Revenue, FY2025', report.financial_summary)
                self.assertIn('Positive annual revenue', report.valuation_summary)

    def test_irrelevant_8x_quote_is_not_a_basis(self):
        quote = 'Unit shipments of the new product line grew 8x over five years.'
        report, _ = self.generate(self.evidence(quote), claude_reply(multiple_basis={'quote': quote}))
        self.assert_withheld(report)

    def test_ebitda_multiple_paired_with_revenue_is_not_a_revenue_basis(self):
        for quote in ('Comparable companies trade at 12x EV/EBITDA and grew revenue 15% last year.',
                      'Peers trade at an enterprise value of 12x EBITDA on trailing revenue of similar scale.'):
            with self.subTest(quote=quote):
                report, _ = self.generate(self.evidence(quote), claude_reply(multiple_basis={'quote': quote}))
                self.assert_withheld(report)

    def test_ambiguous_bases_are_withheld(self):
        cases = {
            'no enterprise value': 'Comparable hardware companies trade at 7.5x trailing revenue.',
            'forward multiple': 'Comparable companies trade at 6x to 7x forward EV/Revenue.',
            'equity basis': 'Peers trade at 5x price-to-sales, or 6x EV/Revenue.',
            'two separate multiples': 'Peers trade at 6x EV/Revenue while leaders trade at 9x EV/Revenue.',
            'range plus another multiple': 'Peers trade at 6x to 7x EV/Revenue and the sector leader at 11x.',
        }
        for name, quote in cases.items():
            with self.subTest(case=name):
                report, _ = self.generate(self.evidence(quote), claude_reply(multiple_basis={'quote': quote}))
                self.assert_withheld(report)

    def test_conflicting_evidence_is_withheld(self):
        raw = self.evidence('Comparable companies trade at 6x EV/Revenue on trailing net sales.',
                            'Precedent transactions closed at 9x EV/Revenue on trailing net sales.')
        report, _ = self.generate(raw, claude_reply(multiple_basis=None))
        self.assert_withheld(report)

    def test_model_bounds_that_disagree_with_the_inputs_are_never_used(self):
        quote = 'Comparable hardware companies trade at EV/Revenue multiples of 6.0x to 7.5x trailing revenue.'
        reply = claude_reply(valuation_low=88_800_000_000, valuation_high=148_000_000_000,
                             valuation_summary='Applying 6-10x to revenue of $14.8 billion gives $88.8B to $148B.',
                             multiple_basis={'quote': quote})
        report, _ = self.generate(self.evidence(quote), reply)
        self.assertEqual((report.valuation_low, report.valuation_high),
                         (Decimal('2873004000000'), Decimal('3591255000000')))
        for model_text in ('88.8', '148', '14.8', '6-10x'):
            with self.subTest(model_text=model_text):
                self.assertNotIn(model_text, report.valuation_summary)

    def test_model_bounds_without_a_basis_are_dropped(self):
        report, _ = self.generate(FIXTURE, claude_reply(valuation_low=2_873_004_000_000,
                                                        valuation_high=3_591_255_000_000))
        self.assert_withheld(report)

    def test_value_too_large_to_store_is_withheld(self):
        quote = 'Comparable companies trade at 25x EV/Revenue on trailing net sales.'
        report, _ = self.generate(self.evidence(quote), claude_reply(multiple_basis={'quote': quote}))
        self.assertIsNone(report.valuation_low)
        self.assertIn('below $10 trillion', report.valuation_summary)

    def test_no_verified_annual_revenue_means_no_range_even_with_a_quoted_multiple(self):
        quote = 'Comparable companies trade at 4x EV/Revenue on trailing revenue.'
        raw = page_marker('page', 1) + '\nCurrent Revenue: $4.5M\n' + quote + '\n'
        report, _ = self.generate(raw, claude_reply(valuation_low=1, valuation_high=2, multiple_basis={'quote': quote}))
        self.assertIsNone(report.valuation_high)
        self.assertIn('Annual revenue from a financial statement', report.valuation_summary)
        self.assertEqual(report.financial_summary, 'Model summary.')


class DeferredRevenueFactTests(TestCase):
    """The sentence extractor trims context; the fact builder must still see it."""

    def facts_for(self, sentence):
        user = get_user_model().objects.create_user(f'deferred_{abs(hash(sentence))}', password='x')
        doc = DocumentSource.objects.create(filename='f.pdf', source_entity='Subject Co', uploaded_by=user,
                                            document_type='business_valuation', raw_text_full=sentence)
        chunk = DocumentChunk.objects.create(document=doc, chunk_index=0, page_number=42, raw_text=sentence,
                                             token_count=40)
        insight = IntelligenceInsight.objects.create(document=doc, category='Revenue', confidence_score=95,
                                                     insight_text='$14.8 billion and $13.7 billion, respectively')
        insight.source_chunks.set([chunk])
        return ZeldaIntelligencePipelineV2()._build_structured_context(
            doc, doc.insights.all(), ZeldaIntelligencePipelineV2.owner_task_principal(doc))

    def test_trimmed_deferred_revenue_sentence_is_not_revenue(self):
        facts = self.facts_for('As of September 26, 2026 and September 27, 2025, the Company had total deferred '
                               'revenue of $14.8 billion and $13.7 billion, respectively. Other text.')
        self.assertIsNone(facts['revenue'])
        self.assertIn('Revenue / ARR / MRR', facts['missing_fields'])

    def test_same_figure_from_a_revenue_sentence_still_counts(self):
        facts = self.facts_for('Total revenue was $14.8 billion and $13.7 billion, respectively. Other text.')
        self.assertEqual(facts['revenue'], '$14.8')

    def prompt_for(self, sentence):
        user = get_user_model().objects.create_user(f'prompt_{abs(hash(sentence))}', password='x')
        # Page 42 describes projected recognition of deferred revenue. Give
        # each synthetic sentence its own page so the test isolates the
        # deferred-revenue guard from the mixed-page forecast guard.
        raw = f'{FIXTURE}\n{page_marker("page", 90)}\n{sentence}'
        doc = DocumentSource.objects.create(filename='f.pdf', source_entity='Apple Inc.', uploaded_by=user,
                                            document_type='business_valuation', raw_text_full=raw)
        chunk = DocumentChunk.objects.create(document=doc, chunk_index=0, page_number=90, raw_text=sentence,
                                             token_count=40)
        insight = IntelligenceInsight.objects.create(document=doc, category='Revenue', confidence_score=95,
                                                     insight_text='$14.8 billion and $13.7 billion, respectively')
        insight.source_chunks.set([chunk])
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = claude_reply()
            ZeldaIntelligencePipelineV2()._generate_valuation_report(doc, {'confidence': 0.5})
            prompt = anthropic.return_value.messages.create.call_args.kwargs['messages'][0]['content']
        report = BusinessValuationReport.objects.get(document=doc)
        return prompt, report

    def test_deferred_revenue_insight_never_reaches_the_valuation_prompt(self):
        prompt, report = self.prompt_for('the Company had total deferred revenue of $14.8 billion and '
                                         '$13.7 billion, respectively. Other text.')
        self.assertNotIn('$14.8 billion', prompt)
        self.assertIn('$478.834 billion', prompt)
        self.assertIn('No numeric valuation is given for Apple Inc.\n', report.valuation_summary)

    def test_revenue_insight_still_reaches_the_valuation_prompt(self):
        prompt, _ = self.prompt_for('Total revenue was $14.8 billion and $13.7 billion, respectively. Other text.')
        self.assertIn('$14.8 billion', prompt)


BUYBACK_LINE = next(line for line in PAGES[31].splitlines() if 'share repurchase program of up to' in line)
SERIES_B_LINE = ('In March 2026, the Company raised $25 million in a Series B financing led by Example Ventures '
                 'to expand its manufacturing capacity.')


class CapitalReturnIsNotFundraisingTests(TestCase):
    """Apple's buyback authorization was reported as "a $100 billion capital raise" (order d76ea12f)."""

    # The Funding insight the extractor saved for that order, before this fix.
    SAVED_BUYBACK_INSIGHT = '$100 billion and raised its quarterly dividend from $0.26 to $0.27 per s'

    def setUp(self):
        self.pipeline = ZeldaIntelligencePipelineV2()
        self.keywords = self.pipeline.ANALYSIS_CATEGORIES['Funding']

    def test_share_repurchase_authorization_yields_no_funding_figure(self):
        self.assertIn('repurchase program of up to $100 billion and raised its quarterly dividend', BUYBACK_LINE)
        self.assertIsNone(self.pipeline._extract_clean_value('Funding', BUYBACK_LINE))
        value, _, _ = self.pipeline._smart_extract('Funding', PAGES[31], self.keywords)
        self.assertNotIn('$100 billion', value or '')

    def test_genuine_fundraising_disclosure_yields_its_figure(self):
        self.assertIn('$25 million', self.pipeline._extract_clean_value('Funding', SERIES_B_LINE))
        value, confidence, _ = self.pipeline._smart_extract('Funding', SERIES_B_LINE, self.keywords)
        self.assertIn('$25 million', value)
        self.assertGreater(confidence, 0)

    def document(self, insight_text, source, *, raw_text=FIXTURE):
        user = get_user_model().objects.create_user(f'capital_{abs(hash(insight_text + source))}', password='x')
        doc = DocumentSource.objects.create(filename='f.pdf', source_entity='Subject Co', uploaded_by=user,
                                            document_type='business_valuation', raw_text_full=raw_text)
        chunk = DocumentChunk.objects.create(document=doc, chunk_index=0, page_number=31, raw_text=source,
                                             token_count=60)
        insight = IntelligenceInsight.objects.create(document=doc, category='Funding', confidence_score=95,
                                                     insight_text=insight_text)
        insight.source_chunks.set([chunk])
        return doc

    def prompt_for(self, doc):
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = claude_reply()
            self.pipeline._generate_valuation_report(doc, {'confidence': 0.5})
            return anthropic.return_value.messages.create.call_args.kwargs['messages'][0]['content']

    def test_saved_buyback_insight_is_not_a_raise_amount_or_prompt_funding(self):
        doc = self.document(self.SAVED_BUYBACK_INSIGHT, PAGES[31])
        facts = self.pipeline._build_structured_context(doc, doc.insights.all(), self.pipeline.owner_task_principal(doc))
        self.assertIsNone(facts['raise_amount'])
        prompt = self.prompt_for(doc)
        self.assertNotIn('$100 billion', prompt)
        self.assertNotIn('raise_amount', prompt)

    def test_genuine_raise_insight_keeps_raise_amount_and_reaches_the_prompt(self):
        # The synthetic insight needs a matching source page in the submitted text.
        raw = f'{page_marker("page", 31)}\n{SERIES_B_LINE}'
        doc = self.document('$25 million in a Series B financing led by Example Ventures', SERIES_B_LINE, raw_text=raw)
        facts = self.pipeline._build_structured_context(doc, doc.insights.all(), self.pipeline.owner_task_principal(doc))
        self.assertIn('$25 million', facts['raise_amount'])
        prompt = self.prompt_for(doc)
        self.assertIn('$25 million in a Series B financing', prompt)
        self.assertIn('raise_amount', prompt)


def viewer_principal(user):
    from django.test import RequestFactory
    from .principal import Principal
    request = RequestFactory().get('/')
    request.user, request.session = user, {}
    return Principal.from_request(request, label='test viewer')


class InsightSourceSentenceScopeTests(TestCase):
    """
    The guards read an insight's source text only through document_chunks(),
    for the principal actually asking: the owner in a background job, the
    viewer in a web request. A viewer without text access gets the figure
    marked unavailable -- not counted, not confirmed, and no refusal.
    """

    def setUp(self):
        self.owner = get_user_model().objects.create_user('source_scope_owner', password='x')
        self.viewer = get_user_model().objects.create_user('source_scope_viewer', password='x')

    def doc(self, owner=None):
        return DocumentSource.objects.create(filename='f.pdf', source_entity='Subject Co',
                                             uploaded_by=owner or self.owner,
                                             document_type='business_valuation', raw_text_full='')

    def saved(self, doc, source, category='Funding', text='$25 million in a Series B'):
        chunk = DocumentChunk.objects.create(document=doc, chunk_index=doc.insights.count(), page_number=31,
                                             raw_text=source, token_count=60)
        insight = IntelligenceInsight.objects.create(document=doc, category=category, confidence_score=95,
                                                     insight_text=text)
        insight.source_chunks.set([chunk])
        return insight

    def facts(self, doc, principal):
        return ZeldaIntelligencePipelineV2()._build_structured_context(doc, doc.insights.all(), principal)

    # -- authorized worker ----------------------------------------------------

    def test_worker_reads_through_document_chunks_as_the_owner_of_this_document(self):
        from . import retrieval
        doc = self.doc()
        self.saved(doc, SERIES_B_LINE)
        with mock.patch.object(retrieval, 'document_chunks', wraps=retrieval.document_chunks) as scoped:
            facts = self.facts(doc, ZeldaIntelligencePipelineV2.owner_task_principal(doc))
        self.assertIn('$25 million', facts['raise_amount'])
        self.assertEqual(facts['_unavailable_evidence'], [])
        principal, scoped_doc = scoped.call_args.args
        self.assertEqual((principal.user, principal.origin, scoped_doc), (self.owner, 'task', doc))

    def test_valuation_job_acts_as_the_owner_and_keeps_its_guards(self):
        from . import retrieval
        doc = self.doc()
        self.saved(doc, SERIES_B_LINE)
        self.saved(doc, PAGES[31], text=CapitalReturnIsNotFundraisingTests.SAVED_BUYBACK_INSIGHT)
        with mock.patch.object(retrieval, 'document_chunks', wraps=retrieval.document_chunks) as scoped, \
                mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = claude_reply()
            result = ZeldaIntelligencePipelineV2()._generate_valuation_report(doc, {'confidence': 0.5})
            prompt = anthropic.return_value.messages.create.call_args.kwargs['messages'][0]['content']
        self.assertNotIn('error', result)
        self.assertIn('$25 million in a Series B', prompt)
        self.assertNotIn('$100 billion', prompt)
        self.assertTrue(scoped.call_args_list)
        for call in scoped.call_args_list:
            self.assertEqual((call.args[0].user, call.args[0].origin), (self.owner, 'task'))

    def test_valuation_job_whose_owner_cannot_be_a_principal_writes_no_report(self):
        gone = get_user_model().objects.create_user('source_scope_gone', password='x', is_active=False)
        doc = self.doc(gone)
        self.saved(doc, SERIES_B_LINE)
        with mock.patch('anthropic.Anthropic') as anthropic:
            result = ZeldaIntelligencePipelineV2()._generate_valuation_report(doc, {'confidence': 0.5})
        self.assertIn('error', result)
        anthropic.return_value.messages.create.assert_not_called()
        self.assertFalse(BusinessValuationReport.objects.filter(document=doc).exists())

    # -- web viewer -----------------------------------------------------------

    def test_non_owner_viewer_without_text_access_gets_figures_marked_unavailable(self):
        from . import retrieval
        doc = self.doc()
        self.saved(doc, 'Total revenue was $14.8 billion and $13.7 billion, respectively. Other text.',
                   category='Revenue', text='$14.8 billion and $13.7 billion, respectively')
        self.saved(doc, SERIES_B_LINE)
        with mock.patch.object(retrieval, 'document_chunks', wraps=retrieval.document_chunks) as scoped:
            facts = self.facts(doc, viewer_principal(self.viewer))
        scoped.assert_not_called()
        self.assertIsNone(facts['revenue'])
        self.assertIsNone(facts['raise_amount'])
        self.assertEqual([e['field'] for e in facts['_unavailable_evidence']], ['revenue', 'raise_amount'])
        # positive control: the owner, viewing, has the same figures confirmed
        owner_facts = self.facts(doc, viewer_principal(self.owner))
        self.assertEqual(owner_facts['revenue'], '$14.8')
        self.assertIn('$25 million', owner_facts['raise_amount'])
        self.assertEqual(owner_facts['_unavailable_evidence'], [])

    def test_prompt_leaves_out_an_insight_whose_source_the_principal_may_not_read(self):
        doc = self.doc()
        doc.raw_text_full = f'{page_marker("page", 2)}\nOwner-only submitted text.'
        self.saved(doc, SERIES_B_LINE)
        facts = self.facts(doc, ZeldaIntelligencePipelineV2.owner_task_principal(doc))
        prompts = {}
        for who, principal in (('owner', ZeldaIntelligencePipelineV2.owner_task_principal(doc)),
                               ('viewer', viewer_principal(self.viewer))):
            with mock.patch('anthropic.Anthropic') as anthropic:
                anthropic.return_value.messages.create.return_value = claude_reply()
                ZeldaIntelligencePipelineV2()._call_claude_for_valuation(doc, facts, doc.insights.all(), principal)
                prompts[who] = anthropic.return_value.messages.create.call_args.kwargs['messages'][0]['content']
        self.assertIn('1. [Funding | 95% confidence] $25 million in a Series B', prompts['owner'])  # control
        self.assertNotIn('[Funding | 95% confidence]', prompts['viewer'])
        self.assertIn('Owner-only submitted text.', prompts['owner'])
        self.assertNotIn('Owner-only submitted text.', prompts['viewer'])

    def test_no_principal_reads_nothing_and_confirms_nothing(self):
        doc = self.doc()
        self.saved(doc, SERIES_B_LINE)
        facts = self.facts(doc, None)
        self.assertIsNone(facts['raise_amount'])
        self.assertEqual(facts['_unavailable_evidence'][0]['label'], 'Raise amount')

    def test_unlinked_insight_needs_no_source_text(self):
        doc = self.doc()
        IntelligenceInsight.objects.create(document=doc, category='Funding', confidence_score=95,
                                           insight_text='Raised $25 million in a Series B')
        facts = self.facts(doc, viewer_principal(self.viewer))
        self.assertIn('$25 million', facts['raise_amount'])
        self.assertEqual(facts['_unavailable_evidence'], [])

    def test_a_chunk_of_another_document_is_not_read(self):
        doc, other = self.doc(), self.doc()
        insight = self.saved(other, SERIES_B_LINE)
        owner = ZeldaIntelligencePipelineV2.owner_task_principal(doc)
        self.assertEqual(ZeldaIntelligencePipelineV2._insight_source_sentence(owner, doc, insight), '')
        self.assertIn('Series B financing',  # positive control
                      ZeldaIntelligencePipelineV2._insight_source_sentence(owner, other, insight))


class NetMarginTests(TestCase):
    """A net margin is reported only as verified same-period net income / net sales, with its source."""

    def setUp(self):
        self.statement = read_income_statement(FIXTURE)

    def test_net_margin_is_computed_from_same_period_statement_figures(self):
        latest = self.statement.net_margins()[0]
        self.assertEqual(latest.name, 'Net margin, FY2026')
        self.assertEqual(round(latest.value, 1), Decimal('27.6'))
        self.assertEqual(latest.value, Decimal(132175) / Decimal(478834) * 100)
        self.assertIn('Net margin, FY2026: 27.6% (computed as Net income $132,175 million / Total net sales '
                      '$478,834 million, both for the fiscal year ended September 26, 2026; PDF page 35)',
                      '\n'.join(self.statement.summary_lines()))

    def test_statement_without_net_income_reports_no_net_margin(self):
        statement = read_income_statement(statement_page(rows='Total revenues $ 12,500 $ 10,000'))
        self.assertEqual(statement.net_margins(), [])
        self.assertNotIn('Net margin', '\n'.join(statement.summary_lines()))

    def test_model_net_margin_is_kept_only_when_verified_and_then_cited(self):
        text = ('1. COMPETITION: Pressure could compress margins at 48.8% gross and 27.6% net. Other risk stays.\n'
                '2. A net margin of 31% leads peers. Second point stays.\n'
                '3. 15% net sales growth stays.')
        governed = govern_net_margin(text, self.statement)
        self.assertIn('27.6% net (verified: Net margin, FY2026 27.6%, computed as Net income $132,175 million / '
                      'Total net sales $478,834 million', governed)
        self.assertIn('PDF page 35).', governed)
        self.assertNotIn('31%', governed)
        for kept in ('Other risk stays.', 'Second point stays.', '15% net sales growth stays.'):
            with self.subTest(kept=kept):
                self.assertIn(kept, governed)

    def test_no_verified_statement_means_no_net_margin(self):
        governed = govern_net_margin('Revenue grew. Net profit margin was 27.6%. Gross margin of 48.8% held.', None)
        self.assertEqual(governed, 'Revenue grew. Gross margin of 48.8% held.')

    def test_saved_report_cites_the_net_margin_and_drops_an_unverified_one(self):
        user = get_user_model().objects.create_user('net_margin_owner', password='x')
        doc = DocumentSource.objects.create(filename='filing.pdf', source_entity='Apple Inc.', uploaded_by=user,
                                            document_type='business_valuation', raw_text_full=FIXTURE)
        reply = claude_reply(risk_report='1. Margins sit at 48.8% gross and 27.6% net. 2. Net margin was 25.0% before.',
                             business_overview='A large company with a 30% net margin. It sells devices.')
        with mock.patch('anthropic.Anthropic') as anthropic:
            anthropic.return_value.messages.create.return_value = reply
            ZeldaIntelligencePipelineV2()._generate_valuation_report(doc, {'confidence': 0.5})
        report = BusinessValuationReport.objects.get(document=doc)
        self.assertIn('27.6% net (verified: Net margin, FY2026 27.6%', report.risk_report)
        self.assertNotIn('25.0%', report.risk_report)
        self.assertEqual(report.business_overview, 'It sells devices.')
        self.assertIn('Net margin, FY2026: 27.6%', report.financial_summary)
        self.assertIsNone(report.valuation_low)
