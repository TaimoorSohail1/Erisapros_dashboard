"""An administrator EIN is not the explicitly labelled insurer EIN."""
import asyncio,hashlib
from unittest.mock import patch
import pytest
from test_schedule_a_source_groups import pdf_bytes

TEXT='''3/25/2026
Schedule A Form 5500
Name of Plan Sponsor: Example Employer
Name of Plan: Example Welfare Plan
Contracts (subgroups included): 081-001, 002
Example Administrator's EIN: 11-1111111
Insurer: Example Insurance Company
Insurer's EIN: 22-2222222
Insurer's NAIC Code: 12345
Number of Persons Covered (as of 12/31/2025):
Total
Members 3
Dependents 2
Spouse 1
6
Policy/Contract Year: 1/1/2025-12/31/2025
Gross Premiums Paid: $1,000.00
Unpaid Premiums as of 12/31/2025: $0.00
Commission:
First Broker LLC 5% $50.00
Second Broker LLC -5% $50.00'''


def original(text=TEXT,extra=''):
    return pdf_bytes([text,extra])


def test_two_named_equal_payments_and_insurer_roles_are_not_conflicts():
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage,extract_fields_from_pdf_text
    from app.services.schedule_a_closed_source import closed_native_roster,proof_matches
    content=original();pages=extract_pdf_layout_text_pages(content)
    sha=hashlib.sha256(content).hexdigest()
    coverage={'source_sha256':sha,'page_count':2,'pages':_broker_page_coverage(pages)}
    rows,proof=closed_native_roster(content,pages,coverage)
    assert proof is not None and proof_matches(proof,rows,coverage,sha)
    assert [(r.name,r.commission_total,r.fee_total) for r in rows]==[('First Broker LLC','50.00','0.00'),('Second Broker LLC','50.00','0.00')]
    assert sum(len(r.payment_components) for r in rows)==2
    fields={f.field_name:f for f in extract_fields_from_pdf_text(content)}
    assert fields['1b. Insurance Carrier EIN'].value=='22-2222222'
    assert fields['1d. Contract/Policy Number'].value=='081-001, 002'
    assert fields['1b. Insurance Carrier EIN'].candidate_values==['22-2222222']


@pytest.mark.parametrize('problem',['extra_payment','extra_page','placeholder','duplicate_identity','population','period','rate','reader'])
def test_ambiguous_or_incomplete_letters_do_not_authorize_replacement(problem):
    from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
    from app.services.schedule_a_closed_source import closed_native_roster
    text=TEXT;extra=''
    if problem=='extra_payment':text+='\nAdditional compensation $5.00'
    if problem=='extra_page':extra='Unallocated payment $5.00'
    if problem=='placeholder':text=text.replace('First Broker LLC','N/A')
    if problem=='duplicate_identity':text=text.replace("Insurer's EIN:","Insurer's EIN: 33-3333333\nInsurer's EIN:")
    if problem=='population':text=text.replace('Spouse 1','Spouse 2')
    if problem=='period':text=text.replace('1/1/2025-12/31/2025','1/1/2026-12/31/2025')
    if problem=='rate':text=text.replace('First Broker LLC 5%','First Broker LLC 6%')
    content=original(text,extra);pages=extract_pdf_layout_text_pages(content)
    coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':2,'pages':_broker_page_coverage(pages)}
    with patch('app.services.schedule_a_closed_source.native_source_words_agree',return_value=problem!='reader'):
        assert closed_native_roster(content,pages,coverage)==([],None)


def test_stored_source_corrects_roles_and_preserves_manual_fields_receipts_and_q11():
    from app.models import Filing,ScheduleABrokerRow,ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType,FTWilliamsReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=original();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='First Broker LLC',commission_total='50',fee_total='0'),ScheduleABrokerRow(name='Second Broker LLC',commission_total='50',fee_total='0')]))
        fields=[]
        for key,label,value,validator in [('1b_insurance_carrier_ein','1b. Insurance Carrier EIN','11-1111111','candidate_conflict'),('1d_contract_policy_number','1d. Contract/Policy Number','081-001, 002','contract_identifier')]:
            fields.append(ExtractedField(filing_id=filing.id,source_field_name=label,mapped_label=label,normalized_field_name=label,
                mapped_rule_key='schedule_a_part_i_'+key,value=value,form_type=FormType.SCHEDULE_A,source_document_type='SCHEDULE_A',
                status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.',
                validation_results=[ExtractionValidationResult(validator=validator,status='ERROR',reason='Original parser role error.')]))
        fields.extend([ExtractedField(filing_id=filing.id,source_field_name='3c. Amount of Fees',normalized_field_name='fees',mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',value='0',status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',normalized_field_name='question11',value='No',form_type=FormType.SCHEDULE_A)])
        fields=await repo.add_fields(fields);protected=[f.model_dump(mode='json') for f in fields[2:]]
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2));receipt=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert [f.value for f in after[:2]]==['22-2222222','081-001, 002']
        assert all(f.status==ExtractedFieldStatus.MATCHED for f in after[:2])
        assert [f.model_dump(mode='json') for f in after[2:]]==protected
        assert saved.schedule_a_broker_roster.mode=='REPLACE' and not saved.schedule_a_broker_roster.reviewer_confirmation
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==receipt
    asyncio.run(run())
