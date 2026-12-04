"""Regress literal, separately labelled commission/fee cells and wrapped cities."""
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

import pdfplumber
import pypdfium2 as pdfium
import pytest

from app.services.broker_payment_policy import apply_payment_policy
from app.services.schedule_a_parallel_category_tables import identity_columns, recipient_table


def table_values():
    return [
        ['(a) Name and address of the agents, brokers or other persons to whom commissions or fees were paid',
            None, None, None, None, None, None, None],
        ['Name: EXAMPLE BROKER LLC\nAddress: 42 MAIN ST City: ARLINGTON ST: IL ZIP: 60006-3009',
            None, None, None, None, None, None, None],
        ['Commissions Paid', None, None, '', 'Fees Paid', None, None, 'Organization\ncode'],
        ['Coverage', 'Amount', 'Purpose', None, 'Coverage', 'Amount', 'Purpose', None],
        ['Health', '17', 'Base Commissions', None, 'Health', '(26)', 'Supplemental\nCompensation', '03'],
        ['', '17', 'Sub-total', None, '', '(26)', 'Sub-total', ''],
    ]


IDENTITY = ['EXAMPLE BROKER LLC', '42 MAIN ST', 'ARLINGTON HEIGHTS', 'IL', '60006-3009']


def test_signed_adjustments_keep_their_recipient_category_and_physical_cells():
    block = recipient_table(table_values(), IDENTITY, page=4, table_number=2)
    assert (block.commission, block.fees) == (Decimal('17'), Decimal('-26'))
    assert block.row.city == 'ARLINGTON HEIGHTS'
    assert block.row.organization_code == '3' and not block.row.organization_code_defaulted
    assert [(c.amount, c.source_page) for c in block.row.payment_components] == [('17.00', 4), ('-26.00', 4)]
    assert len({c.component_id for c in block.row.payment_components}) == 2
    [mapped] = apply_payment_policy([block.row])
    assert (mapped.commission_total, mapped.fee_total, mapped.purpose) == ('17.00', '-26.00', 'COMMISSIONS AND FEES')
    assert (mapped.printed_commission_total, mapped.printed_fee_total) == ('17.00', '-26.00')


def test_confirmed_bonus_maps_to_fees_after_the_original_columns_reconcile():
    values = table_values()
    values[4] = ['Life', '25', 'Bonus', None, '', '', '', '03']
    values[-1] = ['', '25', 'Sub-total', None, '', '0', 'Sub-total', '']
    block = recipient_table(values, IDENTITY, page=2, table_number=0)
    assert block.commission == 25 and block.fees == 0
    [mapped] = apply_payment_policy([block.row])
    assert (mapped.commission_total, mapped.fee_total) == ('0.00', '25.00')
    assert mapped.printed_commission_total == '25.00'


@pytest.mark.parametrize('problem', ['wrong_total', 'lost_negative', 'blank_fee_subtotal', 'missing_amount',
    'separator_amount', 'mixed_codes', 'mixed_purpose', 'placeholder', 'precision_loss'])
def test_unclear_or_unreconciled_cells_cannot_become_verified_payments(problem):
    values = deepcopy(table_values())
    identity = list(IDENTITY)
    if problem == 'wrong_total': values[-1][1] = '18'
    if problem == 'lost_negative': values[4][5] = '26'
    if problem == 'blank_fee_subtotal': values[-1][5] = ''
    if problem == 'missing_amount': values[4][1] = ''
    if problem == 'separator_amount': values[4][3] = '100'
    if problem == 'mixed_codes': values.insert(-1, ['', '', '', None, '', '', '', '06'])
    if problem == 'mixed_purpose': values[4][6] = 'Commissions and Fees'
    if problem == 'placeholder': identity[0] = 'N/A'
    if problem == 'precision_loss': values[4][1] = values[-1][1] = '17.001'
    with pytest.raises(ValueError):
        recipient_table(values, identity, page=4, table_number=0)


def test_a_descriptive_purpose_does_not_override_an_explicit_category_header():
    values = table_values()
    values[4][2] = 'Policy placement'
    values[4][6] = 'Consulting services'
    block = recipient_table(values, IDENTITY, page=4, table_number=0)
    [mapped] = apply_payment_policy([block.row])
    assert (mapped.commission_total, mapped.fee_total) == ('17.00', '-26.00')


def test_equivalent_printed_codes_do_not_create_a_conflict():
    values = table_values()
    values.insert(-1, ['', '', '', None, '', '', '', '3'])
    assert recipient_table(values, IDENTITY, page=4, table_number=0).row.organization_code == '3'


def identity_document(*, extra=False):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=400)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
        DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    commands = []
    for text, x, y in [('Name:', 40, 340), ('EXAMPLE BROKER LLC', 72, 340),
        ('Address:', 40, 315), ('42 MAIN ST', 85, 315), ('City:', 300, 315),
        ('ARLINGTON', 327, 315), ('HEIGHTS', 300, 303), ('ST:', 420, 309),
        ('IL', 442, 309), ('ZIP:', 480, 309), ('60006-3009', 505, 309)]:
        commands.append(f'BT /F1 9 Tf {x} {y} Td ({text}) Tj ET')
    if extra:
        commands.append('BT /F1 9 Tf 40 290 Td (Unassigned payment 100) Tj ET')
    stream = DecodedStreamObject()
    stream.set_data('\n'.join(commands).encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def read_identity(content):
    with pdfplumber.open(BytesIO(content)) as document, pdfium.PdfDocument(content) as independent:
        page = independent[0]
        textpage = page.get_textpage()
        try:
            return identity_columns(document.pages[0], (35, 45, 595, 118), textpage, 400)
        finally:
            textpage.close()
            page.close()


def test_wrapped_city_is_read_in_its_labelled_column_in_both_engines():
    assert read_identity(identity_document()) == IDENTITY


def test_unassigned_words_in_the_identity_cell_are_not_discarded():
    with pytest.raises(ValueError):
        read_identity(identity_document(extra=True))


def test_an_actual_independent_identity_difference_still_requires_review():
    with patch.object(pdfium.PdfTextPage, 'get_text_bounded', return_value='Different recipient'):
        with pytest.raises(ValueError):
            read_identity(identity_document())
