"""Seven recipient slots, a bound issuer cover and a later signing image."""
from io import BytesIO
import hashlib
from unittest.mock import patch
import asyncio
import pytest
from test_kaiser_statement_payments import pages,slot
from test_guardian_portal_payments import pdf

COVER_BODY="Enclosed is your information from Kaiser Foundation Health Plan, Inc. that may assist you in completing the\nSchedule A to the Form 5500. The enclosed report provides you with the following information:\n        Kaiser Foundation Health Plan, Inc. Employer Identification Number (EIN) and National Association of\n         Insurance Commissioners (NAIC) code.\n        The name and address of your broker, or other agent working on your behalf, who received compensation\n         from Kaiser Foundation Health Plan, Inc. during your plan's contract year.\n        The amount of sales and base commissions paid to your broker, or other agent working on your behalf,\n         during your plan's contract year.\n        The amount of any fees paid to your broker, or other agent working on your behalf during your plan's\n         contract year. (Please note that bonus payments and non-monetary compensation are defined as fees on\n         the actual Schedule A to the Form 5500.)\n        The approximate number of covered persons as of the last day of your plan's contract year. (The\n         approximate number of covered persons includes the number of health plan subscribers in addition to their\n         spouses and dependents, if any.)\n        The total amount of premiums applied by Kaiser Foundation Health Plan, Inc. during your plan's contract\n         year.\n\nPlease be aware that the amount of premium dollars provided on the enclosed report is based on the date Kaiser\nFoundation Health Plan, Inc. posted the premium payment to your account. The enclosed premium information is not\nbased on coverage or billing periods.\n\nKaiser Foundation Health Plan, Inc. is providing the enclosed information pursuant to section 103 (a)(2) of the\nEmployee Income Securities Act of 1974 (ERISA) to assist you in completion of Schedule A to the Form 5500. If you\nfeel you have received this information in error and do not file the Form 5500, please contact your Kaiser\nPermanente representative to request to have this report discontinued in future years. If you are unsure about your\nrequirement to file the Form 5500 you should contact your broker, tax advisor, legal counsel or other qualified\nadvisor for guidance. Kaiser Permanente is unable to help determine if you are required to file the Form 5500.\n\nWe at Kaiser Foundation Health Plan, Inc. value our business relationship with you and trust that you share our\nphilosophy of maintaining the highest ethical standards of business practices. Our practices for broker compensation\ndisclosure reporting reflect our shared commitment to full compliance with the law. Thank you for your continued\nsupport.\n\nSincerely,\nKaiser Foundation Health Plan, Inc.\n5500-Central-Team@kp.org"

def packet():
    cover="""Attention: 5500 Central Team
3840 Murphy Canyon Road
San Diego, CA 92123
EXAMPLE EMPLOYER                 Reporting Period: 03/2025 - 02/2026
EXAMPLE CONTACT
100 EXAMPLE ROAD
BOSTON, MA 02110                  June 23, 2026
Dear EXAMPLE EMPLOYER:
"""+COVER_BODY
    source=pages()
    prefix=source[0][1].replace('KAISER PERMANENTE\n','')
    second=''.join(slot(n) for n in range(3,8))+"""Kaiser Foundation Health Plan, Inc. is not offering you an investment or annuity contract.
Part II: Investment and Annuity Contract Information
"""
    suffix=source[2][1].replace('EXAMPLE CERTIFYING PERSON','\n\nEXAMPLE CERTIFYING PERSON')
    return [(1,cover),(2,'This page is intentionally left blank.'),(3,prefix),(4,second),(5,suffix),(6,'This page is intentionally left blank.')]


def test_native_cover_statement_recovers_a_paid_name_instead_of_empty_slots():
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    from app.services.schedule_a_closed_source import proof_matches
    content=pdf(packet());answer=corroborated_kaiser_statement(content)
    assert answer is not None
    full,rows,coverage,proof=answer
    assert len(full)==6 and proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert [(r.name,r.commission_total,r.fee_total) for r in rows]==[('EXAMPLE BROKER LLC','100.00','25.00')]
    assert len(coverage['recipient_cells'])==7 and coverage['physical_money_cells']==31
    assert coverage['nonpayment_pages']==[{'page':1,'role':'issuer_cover_bound_to_sponsor_and_period'},{'page':2,'role':'explicit_blank_page_notice'},{'page':6,'role':'explicit_blank_page_notice'}]


@pytest.mark.parametrize('problem',['cover_amount','cover_words','sponsor','period','blank_amount','missing_slot','reader'])
def test_unknown_cover_content_or_incomplete_inventory_stays_held(problem):
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    data=packet()
    if problem=='cover_amount':data[0]=(1,data[0][1]+'\nAdditional compensation $5.00')
    if problem=='cover_words':data[0]=(1,data[0][1].replace('Thank you for your continued','A separately paid broker was added. Thank you for your continued'))
    if problem=='sponsor':data[0]=(1,data[0][1].replace('EXAMPLE EMPLOYER','OTHER EMPLOYER'))
    if problem=='period':data[0]=(1,data[0][1].replace('03/2025 - 02/2026','03/2024 - 02/2025'))
    if problem=='blank_amount':data[1]=(2,data[1][1]+' Extra fee $5.00')
    if problem=='missing_slot':data[3]=(4,data[3][1].replace(slot(7),''))
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=problem!='reader'):
        assert corroborated_kaiser_statement(pdf(data)) is None


def with_image(location):
    from pypdf import PdfReader,PdfWriter
    from pypdf.generic import DecodedStreamObject,DictionaryObject,NameObject,NumberObject
    import pdfplumber
    content=pdf(packet());index=2 if location=='payment' else 4
    with pdfplumber.open(BytesIO(content)) as source:
        page=source.pages[index];words=page.extract_words()
        if location=='payment':top=400
        else:
            ending=next(w for w in words if w['text']=='accurate.')
            signer=next(w for w in words if w['text']=='EXAMPLE')
            top=ending['bottom']+2 if location=='signature' else signer['top']+2
        height=page.height
    writer=PdfWriter();writer.append(PdfReader(BytesIO(content)));page=writer.pages[index]
    image=DecodedStreamObject();image.set_data(bytes([10,10,10]))
    image.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),NameObject('/Width'):NumberObject(1),NameObject('/Height'):NumberObject(1),NameObject('/BitsPerComponent'):NumberObject(8),NameObject('/ColorSpace'):NameObject('/DeviceRGB')})
    page['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/Signature'):writer._add_object(image)})
    stream=DecodedStreamObject();stream.set_data(page.get_contents().get_data()+f'\nq 25 0 0 8 30 {height-top-8} cm /Signature Do Q'.encode())
    page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);return out.getvalue()


@pytest.mark.parametrize('location',['signature','payment','outside_signature'])
def test_only_the_image_inside_the_later_certification_signature_is_nonpayment(location):
    from app.services.schedule_a_kaiser_statement import corroborated_kaiser_statement
    answer=corroborated_kaiser_statement(with_image(location))
    if location=='signature':
        assert answer is not None and answer[2]['non_payment_images'][0]['role']=='issuer_certification_signature'
    else:assert answer is None


def test_stored_cover_statement_replaces_an_unused_slot_with_its_actual_named_recipient():
    from app.models import Filing,ScheduleABrokerRow,ExtractedField,ExtractedFieldStatus,FTWilliamsReview,FormType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=with_image('signature');repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='None',commission_total='0',fee_total='0')]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='3c. Amount of Fees',normalized_field_name='fees',mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',value='25.00',status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',normalized_field_name='q11',value='No',form_type=FormType.SCHEDULE_A)])
        protected=[f.model_dump(mode='json') for f in fields]
        fields+=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='778899',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='EIN',normalized_field_name='ein',mapped_rule_key='schedule_a_part_i_1b_insurance_carrier_ein',value='99-1234567',form_type=FormType.SCHEDULE_A)])
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2));receipt=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert saved.schedule_a_broker_roster.mode=='REPLACE' and not saved.schedule_a_broker_roster.reviewer_confirmation
        assert [(r.name,r.commission_total,r.fee_total) for r in saved.schedule_a_broker_rows]==[('EXAMPLE BROKER LLC','100.00','25.00')]
        assert [f.model_dump(mode='json') for f in after[:2]]==protected
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==receipt
    asyncio.run(run())
