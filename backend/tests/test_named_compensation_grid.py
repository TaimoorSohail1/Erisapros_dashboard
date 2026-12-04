"""A recipient's four printed payment columns cannot become a review hold."""
import pytest
from app.services.schedule_a_named_compensation_grid import named_compensation_rows


def grid():
    return '''PART I
1) COVERAGE -
2) INSURANCE FEES AND COMMISSIONS PAID TO AGENTS, BROKERS AND OTHER PERSONS:
A) NAME & ADDRESS OF AGENT OR       B) AMOUNT OF COMMISSION PAID        FEES PAID        E) ORG.
BROKER TO WHOM COMMISSION OR          COMM.   CONT. COMP*   GA OVR.     C) AMOUNT  D) PURPOSE CODE
FEES WERE PAID
Example Agency LLC                   $100.00     $20.00     $0.00       $5.00                3
1 Main Street
Test Town, NY 10001
TOTAL COMMISSIONS PAID $100.00
TOTAL CONTINGENT COMP PAID $20.00
TOTAL GA OVERRIDES PAID $0.00
*'Contingent Compensation' means compensation contingent on minimum requirements.
'''


def test_each_printed_column_is_retained_and_other_compensation_becomes_fees():
    rows=named_compensation_rows([(1,grid()),(2,'PART III - POLICY-42\nEXPERIENCE RATED CONTRACTS\nPREMIUMS: $500.00')])
    assert len(rows)==1
    row=rows[0]
    assert (row.name,row.commission_total,row.fee_total,row.organization_code)==('Example Agency LLC','100.00','25.00','3')
    assert (row.printed_commission_total,row.printed_fee_total)==('100.00','5.00')
    assert [p.amount for p in row.payment_components]==['100.00','20.00','0.00','5.00']


@pytest.mark.parametrize('extra',['Unallocated payment $7.00','Unallocated payment 7.00','Unallocated payment $7',
    'Unallocated payment $7.001','Unallocated payment 7.001',
    'Another recipient $10.00 $0.00 $0.00 $0.00 3'])
def test_unallocated_money_and_unclosed_recipient_rows_remain_held(extra):
    assert not named_compensation_rows([(1,grid().replace('TOTAL COMMISSIONS PAID',extra+'\nTOTAL COMMISSIONS PAID'))])


def test_wrong_subtotal_or_unknown_payment_on_an_appendix_prevents_closure():
    assert not named_compensation_rows([(1,grid().replace('TOTAL COMMISSIONS PAID $100.00','TOTAL COMMISSIONS PAID $101.00'))])
    assert not named_compensation_rows([(1,grid()),(2,'Additional payee compensation: $5.00')])
    assert not named_compensation_rows([(1,'Unallocated bonus $5.00\n'+grid())])


@pytest.mark.parametrize('extra',['Unallocated payment $7','Unallocated payment $7.001','Unallocated payment 7.001'])
def test_extra_amount_after_subtotals_cannot_hide_behind_unusual_precision(extra):
    assert not named_compensation_rows([(1,grid()+extra)])


def test_printed_b_column_summary_and_wrapped_org_header_are_checked_without_double_counting():
    text=grid().replace('A) NAME','AMOUNT OF COMMISSIONS PAID: $120.00\nFEES PAID / AMOUNT: $5.00\nA) NAME')
    text=text.replace('GA OVR.     C) AMOUNT  D) PURPOSE CODE','GA OVR.     C) AMOUNT  D) PURPOSE').replace('BROKER TO WHOM','CODE\nBROKER TO WHOM')
    rows=named_compensation_rows([(1,text)])
    assert len(rows)==1 and rows[0].commission_total=='100.00' and rows[0].fee_total=='25.00'
    assert not named_compensation_rows([(1,text.replace('PAID: $120.00','PAID: $121.00'))])


def test_the_grid_has_a_complete_independent_physical_read():
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster
    content=pdf_bytes([grid(),'PART III - POLICY-42\nEXPERIENCE RATED CONTRACTS\nPREMIUMS: $500.00'])
    pages=extract_pdf_layout_text_pages(content);coverage={}
    extract_schedule_a_broker_rows_from_document(content,'synthetic.pdf',page_coverage=coverage)
    rows,proof=closed_native_roster(content,pages,coverage)
    assert proof is not None and len(rows)==1 and rows[0].fee_total=='25.00'


@pytest.mark.parametrize('image_y,expected_proof',[(775,True),(620,False)])
def test_logo_above_the_actual_broker_header_is_allowed_but_an_image_in_the_grid_is_not(image_y,expected_proof):
    from io import BytesIO
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import DecodedStreamObject,DictionaryObject,NameObject,NumberObject
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,extract_schedule_a_broker_rows_from_document
    from app.services.schedule_a_closed_source import closed_native_roster
    source=pdf_bytes([grid().replace('1) COVERAGE -','1) COVERAGE -\na) CARRIER: Example insurer')])
    writer=PdfWriter();writer.add_page(PdfReader(BytesIO(source)).pages[0]);page=writer.pages[0]
    image=DecodedStreamObject();image.set_data(bytes([200,10,10]));image.update({
        NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),
        NameObject('/Width'):NumberObject(1),NameObject('/Height'):NumberObject(1),
        NameObject('/ColorSpace'):NameObject('/DeviceRGB'),NameObject('/BitsPerComponent'):NumberObject(8)})
    page['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/Logo'):writer._add_object(image)})
    stream=DecodedStreamObject();stream.set_data(page['/Contents'].get_data()+f'\nq 5 0 0 5 10 {image_y} cm /Logo Do Q'.encode())
    page[NameObject('/Contents')]=writer._add_object(stream);out=BytesIO();writer.write(out);content=out.getvalue()
    pages=extract_pdf_layout_text_pages(content);coverage={}
    extract_schedule_a_broker_rows_from_document(content,'synthetic.pdf',page_coverage=coverage)
    _,proof=closed_native_roster(content,pages,coverage)
    assert bool(proof)==expected_proof
