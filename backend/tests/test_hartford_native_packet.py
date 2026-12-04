from copy import deepcopy
from io import BytesIO
import hashlib
import pytest
from test_parallel_packet import Canvas,table,text
from app.services.schedule_a_hartford_native_packet import producer_table,corroborated_hartford_native_packet,HEADERS
from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
from app.services.schedule_a_closed_source import proof_matches


def producer():
    return [list(HEADERS),['EXAMPLE BROKER LLC\n1 MAIN ST\nBOSTON, MA 02110','03','404-GA\n404-GB',
        '$10.00\n$20.00','$4.00\n$5.00','$2.00\n$3.00','$1.00\n$1.00'],
        ['','','Total','$30.00','$9.00','$5.00','$2.00']]


def document(fault=None):
    output=BytesIO();canvas=Canvas(output)
    text(canvas,'The Hartford certifies the accuracy and completeness of this statement. Sincerely, Issuer Services')
    canvas.showPage()
    title='Annual Statement of Premiums and Producer Compensation'
    text(canvas,title+'\nFor: EXAMPLE EMPLOYER')
    # For is a distinct physical line in the actual statement.
    canvas.drawString(50,710,'For: EXAMPLE EMPLOYER')
    canvas.drawString(50,680,'Plan/Policy Year - 03/01/2025 to 02/28/2026')
    table(canvas,[['Name of Insurance Carrier','EIN','NAIC Code','Policy Number'],
        ['HARTFORD LIFE AND ACCIDENT','06-0838648','70815','404G']],[220,100,70,110],[25,25],580)
    table(canvas,[['Policy Number','Type of Benefit','Premium Applied','Approximate # of Lives Covered'],
        ['404G\n404G','LTD\nSTD','$100.00\n$200.00','10\n8'],['','','',''],['','Total','$300.00','']],
        [110,110,130,150],[35,30,10,20],380)
    canvas.showPage();text(canvas,title);canvas.drawString(50,710,'For: EXAMPLE EMPLOYER')
    values=producer()
    if fault=='subtotal':values[2][5]='$6.00'
    if fault=='foreign_policy':values[1][2]='999-GA\n999-GB'
    if fault=='missing_category':values[0][5]='Other'
    table(canvas,values,[110,35,65,80,65,65,80],[40,65,20],470)
    if fault=='extra_money':canvas.drawString(50,400,'Other payment $1.00')
    if fault=='integer_money':canvas.drawString(50,400,'Other fee $1')
    if fault=='bare_money':canvas.drawString(50,400,'Other payment 1.00')
    if fault=='bare_integer':canvas.drawString(50,400,'Other fee 100')
    canvas.showPage();canvas.save();return output.getvalue()


def read(content):
    pages=extract_pdf_layout_text_pages(content)
    coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':len(pages),'pages':_broker_page_coverage(pages)}
    return corroborated_hartford_native_packet(content,pages,coverage),coverage


def test_each_physical_payment_retains_its_category_before_mapping():
    from app.services.broker_payment_policy import apply_payment_policy
    row,cells=producer_table(producer(),'404G',0)
    assert len(cells)==12 and len(row.payment_components)==8
    assert len({c.component_id for c in row.payment_components})==8
    mapped=apply_payment_policy([row])[0]
    assert mapped.commission_total=='30.00' and mapped.fee_total=='16.00'
    assert mapped.printed_fee_total=='9.00'
    assert row.fee_total=='9.00'


@pytest.mark.parametrize('fault',['subtotal','foreign_policy','missing_category','extra_money','integer_money','bare_money','bare_integer'])
def test_incomplete_or_disagreeing_packet_stays_unverified(fault):
    (rows,proof),_=read(document(fault))
    assert rows==[] and proof is None


def test_complete_packet_closes_only_after_independent_cells_and_source_words():
    content=document();(rows,proof),coverage=read(content)
    assert proof is not None and len(rows)==1
    assert proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert rows[0].commission_total=='30.00' and rows[0].fee_total=='16.00'
    assert coverage['source_contract']=='404G' and coverage['physical_payment_cells']==12
    assert rows[0].organization_code=='3' and not rows[0].organization_code_defaulted


def test_independent_physical_disagreement_retains_review(monkeypatch):
    monkeypatch.setattr('app.services.schedule_a_sunlife_period._agree_cells',lambda *args:False)
    assert read(document())[0]==([],None)


@pytest.mark.parametrize('change',[('1',''),('2','404-GA\n404-GA'),('3','$10.00'),('4','$4.001\n$5.00')])
def test_incomplete_producer_cells_are_not_approved(change):
    values=deepcopy(producer());values[1][int(change[0])]=change[1]
    with pytest.raises(ValueError):producer_table(values,'404G',0)
