from app.services.schedule_a_native_brokers import labelled_payee_compensation
import hashlib
import pytest


def statement():
    return '''INSURANCE INFORMATION
FORM 5500 – SCHEDULE A
Policyholder Name: Example sponsor
Policy Number: POLICY-42
Policy Type: GROUP LIFE
Number of covered lives: Beginning: 101 Ending: 100
Policy Contract Year: 03/01/2025 to 02/28/2026
EIN: 12-3456789
NAIC: 12345
ORG. NUMBER: 03
Total Premium: $5,000.00
COMPENSATION*
Payee Code: 14-0543                       Total Commission: $100.00
Payee Name: Example Agency LLC            Total Administrative and Other Fees: $20.00
Payee Address: 1 Main Street              Total Amount of Compensation: $120.00
               Test Town, NY 10001
Payee Code: 70-2450                       Total Commission: $0.00
Payee Name: Another Agency Inc            Total Administrative and Other Fees: $10.00
Payee Address: 2 State Highway            Total Amount of Compensation: $10.00
               BLDG II STE 600 AUSTIN, TX 78746
*Compensation includes commissions and administrative fees.
'''


def test_all_payees_and_a_building_suite_city_line_are_retained():
    rows=labelled_payee_compensation([(1,statement()),(2,'Instructions for policyholders and reporting requirements.')])
    assert len(rows)==2
    assert [(r.commission_total,r.fee_total) for r in rows]==[('100.00','20.00'),('0.00','10.00')]
    assert (rows[1].address_line_1,rows[1].address_line_2,rows[1].city,rows[1].state,rows[1].zip_code)==(
        '2 State Highway','BLDG II STE 600','AUSTIN','TX','78746')
    assert all(r.organization_code=='3' and not r.organization_code_defaulted for r in rows)


@pytest.mark.parametrize('extra',['Unassigned bonus: $5.00','Unassigned bonus: 5.00','Unassigned bonus: $5.001',
    'Payee Code: 99-9999\nPayee Name: Missing amounts','Payee Name: Unowned recipient'])
def test_unallocated_amounts_or_incomplete_recipients_prevent_closure(extra):
    assert not labelled_payee_compensation([(1,statement()+extra)])


def test_unallocated_money_before_the_compensation_heading_is_not_hidden():
    assert not labelled_payee_compensation([(1,statement().replace('COMPENSATION*','Bonus: $5.00\nCOMPENSATION*'))])


def test_mismatched_recipient_subtotal_is_not_summed_into_someone_else():
    assert not labelled_payee_compensation([(1,statement().replace('Compensation: $120.00','Compensation: $125.00'))])


def test_equal_payment_amounts_keep_their_separate_physical_cell_identities():
    text=statement().replace('$20.00','$10.00').replace('$120.00','$110.00')
    rows=labelled_payee_compensation([(1,text)])
    assert len(rows)==2 and sum(float(r.fee_total) for r in rows)==20
    assert len({p.component_id for r in rows for p in r.payment_components})==4


def test_independent_complete_native_read_proves_all_recipient_cells():
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster,proof_matches
    content=pdf_bytes([statement().replace('–','-'),'Policyholder instructions for completing the annual report and its supporting schedules.'])
    pages=extract_pdf_layout_text_pages(content);coverage={}
    source=extract_schedule_a_broker_rows_from_document(content,'synthetic.pdf',page_coverage=coverage)
    rows,proof=closed_native_roster(content,pages,coverage)
    assert len(source)==len(rows)==2 and proof is not None
    assert proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert [r.printed_fee_total for r in rows]==['20.00','10.00']
    assert sum(float(r.fee_total) for r in rows)==30
