"""A complete report owns continuation payments without duplicating its totals."""
from decimal import Decimal
import pytest
from app.services.schedule_a_carried_benefit_grid import carried_benefit_rows


MAIN='''GROUP INSURANCE INFORMATION REPORT
(For Administrator's use in completing Annual Report Form 5500 Schedule A)
Name of Policyholder (or Employer):                       Policies covered by this report:
EXAMPLE WELFARE PLAN                                      POLICY-42
PART I
Name of Insurance Carrier:
(a) EXAMPLE INSURANCE COMPANY (b) EIN: 12-3456789 (c) NAIC Code: 12345
1. Coverage:
Approximate number of persons at end of policy or contract year: Policy/ Contract Year:
Active Retired
(d) Contract number or identification (e) Empl. (e) Dep. (e) Empl. (e) Dep. (f) From (g) To
ACC   ACC   57   63   0   3/1/2025   2/28/2026
CI    CI    40   47   0   3/1/2025   2/28/2026
2. Insurance fees and commissions paid to general agents, brokers or other persons:
TOTALS: Total amount of commissions paid: 150.00   Total amount of fees paid: 0.00
3. Persons receiving commissions and fees:
(a) Name and Address of the agents,
Contract number brokers, or other persons to whom (b) Amount (c) Amount (d) Purpose for (e) Organization
or identification commissions or fees were paid Comm Paid Fees Paid which Paid Code (3)
ACC   First Broker LLC       10.00  0.00   Supp Compensation   3
1 Main Street
Boston, MA 02110
CI                           90.00  0.00   Writing Agent       3
CI    Second Broker LLC      50.00  0.00   Writing Agent       3
PO Box 3009
Arlington Heights, IL 60006
'''
FINANCIAL='''EXAMPLE WELFARE PLAN                          POLICY-42
PART III
8. Contract number                       List Gross Premium
or Identification Type of Benefit        for Each Contract       Premium Rate or Subscription Charge
ACC  Accident Voluntary Employee          10.00    See Premium Rate Notification
CI   Critical Illness Voluntary Employee  20.00    See Premium Rate Notification
10. Nonexperience-rated contracts:
(a) Total premiums or subscription charges paid to carrier........ 30.00
(b) If the carrier, service or other organization incurred any specific costs in connection with the acquisition or retention
of the contract or policy, other than reported in Part I, item 2 above, report amount........
Specify nature of costs........
Premiums due and unpaid at end of the plan year on Contract Number POLICY-42
CERTIFICATION: We hereby certify that the separate experience information set forth above is, based on our records, true
and correct to the best of our knowledge and belief.
EXAMPLE INSURANCE COMPANY
250 Marquette Avenue
Minneapolis, MN 55401
EIN: 12-3456789 NAIC: 12345
By:




April 1, 2026
'''


def test_literal_continuations_stay_with_their_named_recipient_and_category():
    rows=carried_benefit_rows([(1,MAIN),(2,FINANCIAL)])
    assert [(r.name,r.commission_total,r.fee_total) for r in rows]==[
        ('First Broker LLC','90.00','10.00'),('Second Broker LLC','50.00','0.00')]
    assert rows[0].printed_commission_total=='100.00'
    assert rows[0].printed_fee_total=='0.00'
    assert sum(len(r.payment_components) for r in rows)==6
    assert rows[0].payment_components[0].source_label=='Supp Compensation'
    assert rows[0].organization_code=='3' and not rows[0].organization_code_defaulted


def test_full_life_and_add_report_retains_continuation_payments():
    main = MAIN.replace('ACC', 'AD&D').replace('CI ', 'LIFE ').replace('57   63', '2,533   63')
    financial = FINANCIAL.replace('ACC', 'AD&D').replace('CI ', 'LIFE ')
    financial = financial.replace('Accident Voluntary Employee', 'Supplemental AD&D').replace(
        'Critical Illness Voluntary Employee', 'Life Basic Employee')
    rows = carried_benefit_rows([(1, main), (2, financial)])
    assert [(r.name, r.commission_total, r.fee_total) for r in rows] == [
        ('First Broker LLC', '90.00', '10.00'), ('Second Broker LLC', '50.00', '0.00')]


@pytest.mark.parametrize('problem',['commission_total','fee_total','unowned','unknown_purpose','missing_code',
    'unknown_contract','different_period','other_policy','other_employer','other_ein','other_naic',
    'premium_total','extra_integer','extra_decimal','extra_page','unpaid_amount','missing_address','extra_recipient'])
def test_incomplete_tables_and_source_conflicts_cannot_close_the_roster(problem):
    a,b=MAIN,FINANCIAL;pages=None
    if problem=='commission_total':a=a.replace('paid: 150.00','paid: 151.00')
    if problem=='fee_total':a=a.replace('fees paid: 0.00','fees paid: 1.00')
    if problem=='unowned':a=a.replace('First Broker LLC','')
    if problem=='unknown_purpose':a=a.replace('Supp Compensation','Unclassified Payment')
    if problem=='missing_code':a=a.replace('Supp Compensation   3','Supp Compensation')
    if problem=='unknown_contract':a=a.replace('CI                           90.00','OTHER                        90.00')
    if problem=='different_period':a=a.replace('CI    CI    40   47   0   3/1/2025','CI    CI    40   47   0   4/1/2025')
    if problem=='other_policy':b=b.replace('POLICY-42','POLICY-43')
    if problem=='other_employer':b=b.replace('EXAMPLE WELFARE PLAN','OTHER WELFARE PLAN')
    if problem=='other_ein':b=b.replace('12-3456789','98-7654321')
    if problem=='other_naic':b=b.replace('12345','54321')
    if problem=='premium_total':b=b.replace('30.00','31.00')
    if problem=='extra_integer':a=a.replace('3. Persons','Bonus Amount: 7\n3. Persons')
    if problem=='extra_decimal':b+='\nUnallocated payment 7.00'
    if problem=='extra_page':pages=[(1,a),(2,b),(3,'Additional payee $7.00')]
    if problem=='unpaid_amount':b=b.replace('on Contract Number','7.00 on Contract Number')
    if problem=='missing_address':a=a.replace('Boston, MA 02110','')
    if problem=='extra_recipient':a+='\nACC  Additional Broker LLC  5.00 0.00  Writing Agent   3'
    assert carried_benefit_rows(pages or [(1,a),(2,b)])==[]


def test_complete_original_word_geometry_proves_the_whole_grid():
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_closed_source import closed_native_roster,proof_matches
    content=pdf_bytes([MAIN,FINANCIAL]);pages=extract_pdf_layout_text_pages(content)
    coverage={'page_count':2,'pages':_broker_page_coverage(pages)}
    rows,proof=closed_native_roster(content,pages,coverage)
    assert proof is not None and len(rows)==2
    assert proof_matches(proof,rows,coverage,proof.source_sha256)


@pytest.mark.parametrize('location',['signature','payment_page','premium_table','after_date','duplicate'])
def test_only_the_bounded_issuer_signature_image_is_nonpayment_content(location):
    import pdfplumber
    from io import BytesIO
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import DecodedStreamObject,DictionaryObject,NameObject,NumberObject
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_closed_source import closed_native_roster
    original=pdf_bytes([MAIN,FINANCIAL])
    with pdfplumber.open(BytesIO(original)) as doc:
        page=doc.pages[1];by=next(w for w in page.extract_words() if w['text']=='By:')
        x=by['x0'];top=by['bottom']+2;bottom=top+20
        if location=='premium_table':top,bottom=70,90
        if location=='after_date':top,bottom=650,670
        height=page.height
    writer=PdfWriter();reader=PdfReader(BytesIO(original))
    for page in reader.pages:writer.add_page(page)
    target=writer.pages[0 if location=='payment_page' else 1]
    image=DecodedStreamObject();image.set_data(bytes([50,50,50]));image.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),
        NameObject('/Width'):NumberObject(1),NameObject('/Height'):NumberObject(1),NameObject('/ColorSpace'):NameObject('/DeviceRGB'),NameObject('/BitsPerComponent'):NumberObject(8)})
    ref=writer._add_object(image);target['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/Sig'):ref})
    original_stream=target.get_contents().get_data();stream=DecodedStreamObject()
    drawing=f'\nq 90 0 0 20 {x} {height-bottom} cm /Sig Do Q\n'.encode()
    stream.set_data(original_stream+drawing+(drawing if location=='duplicate' else b''));target[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);content=out.getvalue();pages=extract_pdf_layout_text_pages(content)
    coverage={'page_count':2,'pages':_broker_page_coverage(pages)};rows,proof=closed_native_roster(content,pages,coverage)
    assert (proof is not None)==(location=='signature')
    if proof:assert coverage['non_payment_images'][0]['role']=='issuer_certification_signature'


def test_source_hash_receipt_human_fields_and_repeated_category_totals_are_preserved():
    import asyncio,hashlib
    from unittest.mock import patch
    from test_schedule_a_source_groups import pdf_bytes
    from app.models import Filing,ExtractedField,ExtractedFieldStatus,FormType,FTWilliamsReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=pdf_bytes([MAIN,FINANCIAL]);repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        fields=await repo.add_fields([
            ExtractedField(filing_id=filing.id,source_field_name='3c. Amount of Fees',mapped_label='3c. Amount of Fees',
                mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',normalized_field_name='fees',value='0',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='3b. Amount of Commissions',mapped_label='3b. Amount of Commissions',
                mapped_rule_key='schedule_a_part_i_3b_amount_of_commissions',normalized_field_name='commissions',value='150',
                status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A)])
        protected=fields[1].model_dump(mode='json');review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2));archived=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=b'changed bytes'):
            saved,unchanged=await verify_stored_schedule_a_source(repo,filing,fields)
        assert unchanged[0].value=='0' and not saved.schedule_a_broker_rows
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert saved.schedule_a_broker_roster.mode=='REPLACE' and not saved.schedule_a_broker_roster.reviewer_confirmation
        assert Decimal(after[0].value)==10 and after[1].model_dump(mode='json')==protected
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==archived
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            repeated,again=await verify_stored_schedule_a_source(repo,saved,after)
        assert sum(len(r.payment_components) for r in repeated.schedule_a_broker_rows)==6
        assert Decimal(again[0].value)==10 and again[1].model_dump(mode='json')==protected
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==archived
    asyncio.run(run())


def test_unreconciled_source_rows_can_be_read_without_certifying_a_complete_roster():
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_carried_benefit_grid import unreconciled_benefit_rows,corroborated_unreconciled_benefit_grid
    from app.services.schedule_a_closed_source import closed_native_roster
    from app.services.schedule_a_native_brokers import CLOSED_ROSTER
    text=MAIN.replace('Supp Compensation','Writing Agent').replace('paid: 150.00','paid: 151.00')
    content=pdf_bytes([text,FINANCIAL]);pages=extract_pdf_layout_text_pages(content);coverage={'page_count':2,'pages':_broker_page_coverage(pages)}
    rows=corroborated_unreconciled_benefit_grid(content,pages,coverage)
    assert [(r.commission_total,r.fee_total) for r in rows]==[('100.00','0.00'),('50.00','0.00')]
    assert not any(v.validator==CLOSED_ROSTER for r in rows for v in r.validation_results)
    assert all(any(v.validator=='broker_total_reconciliation' and v.status=='ERROR' for v in r.validation_results) for r in rows)
    assert closed_native_roster(content,pages,coverage)[1] is None
    # A missing source amount cannot be assigned a category by subtracting
    # known category transfers from a disputed summary.
    assert unreconciled_benefit_rows([(1,MAIN.replace('paid: 150.00','paid: 151.00')),(2,FINANCIAL)])==[]


def test_independent_equal_recipient_totals_do_not_hide_different_physical_cells():
    import re
    from unittest.mock import patch
    from test_schedule_a_source_groups import pdf_bytes
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_carried_benefit_grid import corroborated_carried_benefit_grid
    from app.services.schedule_a_pdf_source import source_page
    text=MAIN.replace('CI                           90.00  0.00   Writing Agent       3',
        'CI                           30.00  0.00   Writing Agent       3\nACC                          60.00  0.00   Writing Agent       3')
    content=pdf_bytes([text,FINANCIAL]);pages=extract_pdf_layout_text_pages(content);coverage={'page_count':2,'pages':_broker_page_coverage(pages)}
    class CompetingRead:
        def __init__(self,page):self.page=source_page(page)
        def extract_text(self,**kwargs):
            value=self.page.extract_text(**kwargs)
            value=re.sub(r'30\.00(\s+0\.00\s+Writing Agent)',r'40.00\1',value)
            return re.sub(r'60\.00(\s+0\.00\s+Writing Agent)',r'50.00\1',value)
    assert carried_benefit_rows(pages)
    with patch('app.services.schedule_a_pdf_source.source_page',side_effect=CompetingRead):
        assert corroborated_carried_benefit_grid(content,pages,coverage)==([],None)


def test_stored_unreconciled_rows_recover_omitted_cells_but_never_approve_or_send():
    import asyncio,hashlib
    from unittest.mock import patch
    from test_schedule_a_source_groups import pdf_bytes
    from app.models import Filing,ScheduleABrokerRow,FTWilliamsReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        text=MAIN.replace('Supp Compensation','Writing Agent').replace('paid: 150.00','paid: 151.00')
        content=pdf_bytes([text,FINANCIAL]);repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            schedule_a_broker_rows=[ScheduleABrokerRow(name='First Broker LLC',commission_total='80',fee_total='0')],
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2));before=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,_=await verify_stored_schedule_a_source(repo,filing,[])
        assert saved.schedule_a_broker_roster.mode=='PRESERVE'
        assert not saved.schedule_a_broker_roster.reviewer_confirmation
        assert [(r.commission_total,r.fee_total) for r in saved.schedule_a_broker_rows]==[('100.00','0.00'),('50.00','0.00')]
        assert all(any(v.validator=='broker_total_reconciliation' and v.status=='ERROR' for v in r.validation_results) for r in saved.schedule_a_broker_rows)
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==before
    asyncio.run(run())
