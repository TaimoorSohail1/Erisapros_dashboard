"""Numbered Schedule A source roles must close before automatic replacement."""
import pytest
from app.services.schedule_a_numbered_recipient import numbered_recipient

SOURCE = '''Part I, 2. Insurance Fee and Commission Information
2.a. Total Amount of Commissions Paid:                  $100.25
2.b. Amount of Fees Paid:                              $20.00
Part I, 3. Persons Receiving Commissions and Fees
3.a. Name and Address of the Agent, Broker, or          EXAMPLE BROKER LLC
Other Person To Whom Commission or Fees Were           10 MAIN STREET
Paid:                                                 BOSTON MA 02110
3.b. Amount of Commissions Paid:                       $100.25
3.c. Fees Paid / Amount:                               $20.00
3.d. Fees Paid / Purpose:
3.e. Organization Code:                               03
Part III -- Welfare Benefit Contract Information
10.a. Total Premiums Paid:                             $999.00
'''


def test_numbered_recipient_closes_exact_separate_totals():
    rows = numbered_recipient([(1, SOURCE)])
    assert len(rows) == 1
    row = rows[0]
    assert (row.name, row.commission_total, row.fee_total) == ('EXAMPLE BROKER LLC', '100.25', '20')
    assert (row.address_line_1, row.city, row.state, row.zip_code) == ('10 MAIN STREET', 'BOSTON', 'MA', '02110')
    assert row.organization_code == '03'


@pytest.mark.parametrize('change', ['duplicate', 'extra_payment', 'wrong_total', 'bonus', 'missing_name', 'combined'])
def test_ambiguous_or_unbalanced_source_never_closes(change):
    text = SOURCE
    if change == 'duplicate': text += SOURCE
    elif change == 'extra_payment': text = text.replace('3.d.', 'Extra compensation: $5.00\n3.d.')
    elif change == 'wrong_total': text = text.replace('$100.25', '$101.25', 1)
    elif change == 'bonus': text += '\nBonus amount: $5.00'
    elif change == 'missing_name': text = text.replace('EXAMPLE BROKER LLC', '')
    else: text += '\nCommission/Fees Paid $120.25'
    assert numbered_recipient([(1, text)]) == []


def test_independent_physical_read_must_match_the_proposed_source_roster():
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    from app.services.extractor import extract_pdf_layout_text_pages, extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster
    stream = BytesIO()
    writer = PdfWriter()
    physical = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject('/Type'):NameObject('/Font'), NameObject('/Subtype'):NameObject('/Type1'),
        NameObject('/BaseFont'):NameObject('/Helvetica')})
    physical[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
        DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
    lines = [
        ('Part I, 2. Insurance Fee and Commission Information', ''),
        ('2.a. Total Amount of Commissions Paid:', '$100.25'),
        ('2.b. Amount of Fees Paid:', '$20.00'),
        ('Part I, 3. Persons Receiving Commissions and Fees', ''),
        ('3.a. Name and Address of the Agent, Broker, or', 'EXAMPLE BROKER LLC'),
        ('Other Person To Whom Commission or Fees Were', '10 MAIN STREET'),
        ('Paid:', 'BOSTON MA 02110'),
        ('3.b. Amount of Commissions Paid:', '$100.25'),
        ('3.c. Fees Paid / Amount:', '$20.00'),
        ('3.d. Fees Paid / Purpose:', ''),
        ('3.e. Organization Code:', '03'),
        ('Part III -- Welfare Benefit Contract Information', ''),
    ]
    commands = []
    for index, (label, value) in enumerate(lines):
        for x, text in ((50, label), (350, value)):
            safe = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            commands.append(f'BT /F1 8 Tf {x} {720-index*18} Td ({safe}) Tj ET')
    content_stream = DecodedStreamObject()
    content_stream.set_data('\n'.join(commands).encode('ascii'))
    physical[NameObject('/Contents')] = writer._add_object(content_stream)
    writer.write(stream)
    content = stream.getvalue()
    pages = extract_pdf_layout_text_pages(content)
    coverage = {}
    extract_schedule_a_broker_rows_from_document(content, 'numbered.pdf', page_coverage=coverage)
    rows, proof = closed_native_roster(content, pages, coverage)
    assert proof is not None and rows[0].name == 'EXAMPLE BROKER LLC'
    mismatched = [(page, text.replace('EXAMPLE BROKER LLC', 'ANOTHER BROKER LLC')) for page, text in pages]
    assert closed_native_roster(content, mismatched, coverage)[1] is None
