from io import BytesIO
from unittest.mock import patch
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject,NumberObject
from app.services.extractor import extract_pdf_layout_text_pages,extract_schedule_a_broker_rows_from_document
from app.services.schedule_a_closed_source import closed_native_roster
from app.services.schedule_a_guardian_portal import portal_rows
import hashlib
import pytest


PAGES=[(1,'''2025 Schedule A/5500 Information
From To 03/01/2025 02/28/2026
Plan Number Plan Name
00123456 EXAMPLE WELFARE PLAN
Guardian's EIN Guardian's NAIC
13-5123390 64246
Group Insurance coverage(s) included under this plan
Dental (Insured)
Life
The following figure represents commissions that are to be reported on Schedule A, Line 3, Element (b):
Contract ID Contract name Commissions paid
000AB123 ALPHA ADVISORY INC $100.00
000CD123 BETA BROKER LLC $200.00
Total commissions for plan $300.00
000AB123-ALPHA ADVISORY INC
50 EXAMPLE ROAD BOSTON MA 02110
Group insurance coverages Commissions paid
Dental (Insured) $100.00
Total commissions for contract $100.00'''),(2,'''000CD123-BETA BROKER LLC
75 EXAMPLE ROAD PROVIDENCE RI 02903
Group insurance coverages Commissions paid
Dental (Insured) $75.00
Life $125.00
Total commissions for contract $200.00
Fees
Total fees
The following figure represents fees that are to be reported on Schedule A, Line 3, Element (c)
Fees
Contract ID Contract name Amount
000EF123'''),(3,'''GAMMA SERVICES INC
$30.00
Total Fees Paid $30.00
One time reimbursement
However, the compensation above is not charged to your case in calculating new rates.
Recipient of One Time Reimbursement Amount Paid
Total Fees Paid
Group insurance coverages Gross premium paid
Dental (Insured) $1,000.00
Life $500.00
Total premium paid $1,500.00
Premium due (unpaid) at the end of the year $0.00
The following figure represents indirect Compensation to be reported on Schedule C, Part 1,3, Elements(a & c)
Contract Identification (a) Name and Address of Recipient of Indirect Compensation (a) Amount (c)
Total Indirect Compensation Paid:
The following figure represents indirect Compensation information to be reported on Schedule C, Part 1,3, Elements(b. d & e)
Service Code (b) Name and Address (d) Indirect Compensation (e)''')]


def pdf(pages,*,header_logo=False,payment_image=False):
    writer=PdfWriter()
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    ref=writer._add_object(font)
    for page_number,text in pages:
        page=writer.add_blank_page(width=1000,height=900)
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):ref})})
        commands=[]
        for i,line in enumerate(text.splitlines()):
            line=line.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
            commands.append(f'BT /F1 9 Tf 30 {870-i*15-(100 if header_logo and page_number==1 else 0)} Td ({line}) Tj ET')
        if header_logo and page_number==1 or payment_image and page_number==2:
            image=DecodedStreamObject();image.set_data(bytes([0,90,60]))
            image.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),
                          NameObject('/Width'):NumberObject(1),NameObject('/Height'):NumberObject(1),
                          NameObject('/BitsPerComponent'):NumberObject(8),NameObject('/ColorSpace'):NameObject('/DeviceRGB')})
            page['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/Logo'):writer._add_object(image)})
            commands.append('q 280 0 0 50 30 '+('810' if header_logo and page_number==1 else '450')+' cm /Logo Do Q')
        stream=DecodedStreamObject();stream.set_data(('\n'.join(commands)+'\n').encode('ascii'))
        page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);return out.getvalue()


def read(pages):
    content=pdf(pages);coverage={}
    extract_schedule_a_broker_rows_from_document(content,'guardian.pdf',page_coverage=coverage)
    return closed_native_roster(content,extract_pdf_layout_text_pages(content),coverage)


def changed(old,new):return [(p,t.replace(old,new)) for p,t in PAGES]


@pytest.mark.parametrize('prefix',['https:/(', 'https://('])
def test_ocr_parenthesis_in_a_complete_guardian_footer_does_not_interrupt_payment_detail(prefix):
    pages=[(p,t+'\n'+prefix+'www.guardiananytime.com/reportsapp/employer/reports/a5500 '+str(p)+'/3') for p,t in PAGES]
    rows,proof=read(pages)
    assert proof is not None and len(rows)==3
    assert sum(len(r.payment_components) for r in rows)==4


@pytest.mark.parametrize('arrow',['a','aA'])
def test_ocr_fees_arrow_before_its_total_fees_caption_is_not_a_recipient(arrow):
    rows,proof=read(changed('Fees\nTotal fees','Fees '+arrow+'\nTotal fees'))
    assert proof is not None and len(rows)==3
    assert next(r for r in rows if r.name=='GAMMA SERVICES INC').fee_total=='30.00'


@pytest.mark.parametrize('extra',[
    'https://www.other.example/reportsapp/employer/reports/a5500 2/3',
    'https://www.guardiananytime.com/reportsapp/employer/reports/a5500 2/3 $9.00',
    'Fees aA OTHER RECIPIENT',
])
def test_footer_and_caption_handling_never_discards_other_text_or_payments(extra):
    pages=[(p,t.replace('Total commissions for contract $200.00',
        'Total commissions for contract $200.00\n'+extra)) for p,t in PAGES]
    assert not portal_rows(pages)


def test_ocr_parentheses_in_explicit_empty_disclosure_captions_preserve_the_whole_packet():
    pages=changed('Elements(a & c)','Elements(a & (c)')
    pages=[(p,t.replace('Elements(b. d & e)','Elements(b. d&(e)')) for p,t in pages]
    rows,proof=read(pages)
    assert proof is not None and len(rows)==3
    for extra in [' OTHER RECIPIENT',' $9.00',' 000AB123']:
        assert not portal_rows([(p,t.replace('Elements(a & (c)','Elements(a & (c)'+extra)) for p,t in pages])


def test_cross_page_named_fee_is_recovered_without_copying_it_to_commission_recipients():
    rows,proof=read(PAGES)
    assert proof is not None
    assert sorted((r.name,r.commission_total,r.fee_total) for r in rows)==[
        ('ALPHA ADVISORY INC','100.00','0.00'),('BETA BROKER LLC','200.00','0.00'),('GAMMA SERVICES INC','0.00','30.00')]
    assert next(r for r in rows if r.name=='GAMMA SERVICES INC').source_page==3
    assert {e.page for e in next(r for r in rows if r.name=='GAMMA SERVICES INC').evidence}>={2,3}
    assert sum(len(r.payment_components) for r in rows)==4,'Summary and subtotal cells must not add payments again'


def test_explicit_empty_sections_are_derived_zero_and_premiums_do_not_become_fees():
    pages=changed('000EF123','')
    pages=[(p,t.replace('GAMMA SERVICES INC\n$30.00','').replace('Total Fees Paid $30.00','Total Fees Paid')) for p,t in pages]
    rows,proof=read(pages)
    assert proof is not None
    assert len(rows)==2 and all(r.fee_total=='0.00' for r in rows)
    assert any('Derived zero' in e.source_text for r in rows for e in r.evidence)


def test_incomplete_unassigned_or_disagreeing_sections_remain_held():
    for pages in [changed('GAMMA SERVICES INC',''),changed('Life $125.00','Life $126.00'),
                  changed('Total Fees Paid $30.00','Total Fees Paid'),
                  changed('Total premium paid $1,500.00','Total premium paid $1,501.00'),
                  changed('Total Indirect Compensation Paid:','OTHER RECIPIENT $9.00 Total Indirect Compensation Paid:'),
                  changed('Total Indirect Compensation Paid:','OTHER RECIPIENT Total Indirect Compensation Paid:'),
                  changed('000CD123-BETA BROKER LLC','000CD123-UNRELATED BROKER LLC')]:
        assert not portal_rows(pages)


def test_independent_word_disagreement_and_incomplete_page_coverage_prevent_proof():
    with patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='disagreement'):
        assert read(PAGES)[1] is None
    from app.services.schedule_a_guardian_portal import corroborated_guardian_portal
    from app.services.extractor import _broker_page_coverage
    content=pdf(PAGES);pages=extract_pdf_layout_text_pages(content)
    coverage={'page_count':3,'pages':_broker_page_coverage(pages)[:-1]}
    assert corroborated_guardian_portal(content,pages,coverage)[1] is None


def test_branding_above_the_native_title_does_not_authorize_an_image_in_the_payment_section():
    for header,payment,expected in [(True,False,True),(False,True,False)]:
        content=pdf(PAGES,header_logo=header,payment_image=payment);coverage={}
        extract_schedule_a_broker_rows_from_document(content,'guardian.pdf',page_coverage=coverage)
        assert bool(closed_native_roster(content,extract_pdf_layout_text_pages(content),coverage)[1])==expected


def test_cross_page_benefit_components_and_equal_fee_amounts_keep_their_physical_pages():
    detail='Group insurance coverages Commissions paid\nDental (Insured) $100.00\nTotal commissions for contract $100.00'
    pages=[(1,PAGES[0][1].replace(detail,'')),(2,detail+'\n'+PAGES[1][1])]
    before,after=PAGES[2][1].split('Total Fees Paid $30.00',1)
    pages.extend([(3,before),(4,'000GH123 DELTA BROKER INC $30.00\nTotal Fees Paid $60.00'+after)])
    rows,proof=read(pages)
    assert proof is not None
    alpha=next(r for r in rows if r.name=='ALPHA ADVISORY INC')
    assert alpha.source_page==1 and alpha.payment_components[0].source_page==2
    assert next(r for r in rows if r.name=='GAMMA SERVICES INC').source_page==3
    assert next(r for r in rows if r.name=='DELTA BROKER INC').source_page==4


@pytest.mark.asyncio
@pytest.mark.parametrize('confirmed',[False,True])
async def test_stored_portal_recovery_preserves_reviewer_owned_broker_choices(confirmed):
    from app.models import Filing,ScheduleABrokerRow,ScheduleABrokerRosterReview,ExtractionValidationResult
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    content=pdf(PAGES);repo=MemoryRepository()
    chosen=ScheduleABrokerRow(name='REVIEWER SELECTED RECIPIENT',commission_total='42.00',fee_total='7.00',source_page=1,
        validation_results=[ExtractionValidationResult(validator='reviewer_broker_identity_confirmation',status='PASS',
                                                       normalized_value='reviewed-source',reason='Reviewer confirmed this recipient')])
    filing=await repo.create_filing(Filing(file_name='guardian.pdf',content_type='application/pdf',file_size=len(content),
        s3_key='source',package_documents=[{'file_name':'guardian.pdf','document_type':'SCHEDULE_A','s3_key':'source',
        'source_sha256':hashlib.sha256(content).hexdigest()}],schedule_a_broker_rows=[chosen],
        schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'reviewer':'qa'} if confirmed else None)))
    with patch('app.services.storage.StorageService.load_pdf',return_value=content):
        saved,_=await verify_stored_schedule_a_source(repo,filing,[])
    assert len(saved.schedule_a_broker_rows)==1
    actual=saved.schedule_a_broker_rows[0]
    assert (actual.name,actual.commission_total,actual.fee_total)==(chosen.name,chosen.commission_total,chosen.fee_total)
    assert any(v.validator=='reviewer_broker_identity_confirmation' and v.status=='PASS' for v in actual.validation_results)


@pytest.mark.asyncio
async def test_stored_portal_recovers_the_cross_page_fee_without_fabricating_reviewer_approval():
    from app.models import Filing
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    content=pdf(PAGES);repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='guardian.pdf',content_type='application/pdf',file_size=len(content),s3_key='source',
        package_documents=[{'file_name':'guardian.pdf','document_type':'SCHEDULE_A','s3_key':'source',
                            'source_sha256':hashlib.sha256(content).hexdigest()}]))
    with patch('app.services.storage.StorageService.load_pdf',return_value=content):
        saved,_=await verify_stored_schedule_a_source(repo,filing,[])
    assert saved.schedule_a_broker_roster.mode=='REPLACE'
    assert saved.schedule_a_broker_roster.reviewer_confirmation is None
    assert next(r for r in saved.schedule_a_broker_rows if r.name=='GAMMA SERVICES INC').fee_total=='30.00'
