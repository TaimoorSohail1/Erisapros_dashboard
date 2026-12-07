import asyncio,hashlib
from unittest.mock import patch
import pytest
from app.models import (ExtractedField,ExtractedFieldStatus,FormType,DocumentType,
    ExtractionValidationResult,Filing)
from app.repositories import MemoryRepository
from app.services.schedule_a_financial_role_source import financial_role_updates,RULE
from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
from test_policy_pair_cells import source


def fields():
    result=[]
    for key,value in [('1a_name_of_insurance_company','EXAMPLE INSURANCE COMPANY'),('1b_insurance_carrier_ein','12-3456789'),
            ('1c_naic_code','12345'),('1d_contract_policy_number','000042')]:
        result.append(ExtractedField(filing_id='local',mapped_rule_key='schedule_a_part_i_'+key,
            source_field_name=key,normalized_field_name=key,form_type=FormType.SCHEDULE_A,
            source_document_type=DocumentType.SCHEDULE_A,value=value,proposed_value=value,status=ExtractedFieldStatus.MATCHED))
    result.append(ExtractedField(filing_id='local',mapped_rule_key=RULE,source_field_name='10a. Total premiums',normalized_field_name='premium',
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='300',proposed_value='',
        status=ExtractedFieldStatus.LOW_CONFIDENCE,validation_results=[ExtractionValidationResult(validator='candidate_conflict',status='ERROR',reason='Competing zero from another section.')]))
    return result


def packet(extra=''):
    return source(extra='8 Experienced-rated contracts:\na Premiums Received $0\n9 Non-Experienced Rated Contracts:\na Total premiums paid to carrier $300'+extra)


def test_owned_financial_recovery_preserves_inputs_and_unrelated_errors():
    content,pages=packet();fs=fields();before=[f.model_dump() for f in fs]
    updates=financial_role_updates(content,pages,fs)
    assert len(updates)==1 and updates[0][1].value==updates[0][1].proposed_value=='300'
    assert updates[0][1].status==ExtractedFieldStatus.MATCHED
    assert any(v.validator=='native_financial_section_role' and v.status=='PASS' for v in updates[0][1].validation_results)
    assert [f.model_dump() for f in fs]==before
    fs[-1].validation_results.append(ExtractionValidationResult(validator='separate_business_hold',status='ERROR',reason='Must remain.'))
    new=financial_role_updates(content,pages,fs)[0][1]
    assert new.status==ExtractedFieldStatus.LOW_CONFIDENCE and not new.proposed_value
    assert any(v.validator=='separate_business_hold' and v.status=='ERROR' for v in new.validation_results)


@pytest.mark.parametrize('fault',['edited','keep_current','different_policy','lost_policy_zero','different_ein','duplicate_identity','source_group_competition'])
def test_unclear_binding_and_reviewer_choices_do_not_qualify(fault):
    content,pages=packet('\na Total premiums paid to carrier $301' if fault=='source_group_competition' else '')
    fs=fields()
    if fault=='edited':fs[-1].status=ExtractedFieldStatus.EDITED
    if fault=='keep_current':fs[-1].keep_current_context={'value':'existing'}
    if fault=='different_policy':fs[3].value='000043'
    if fault=='lost_policy_zero':fs[3].value='42'
    if fault=='different_ein':fs[1].value='98-7654321'
    if fault=='duplicate_identity':fs.append(fs[3].model_copy(deep=True))
    assert financial_role_updates(content,pages,fs)==[]


def test_existing_source_verification_saves_only_the_recovered_premium_role():
    async def run():
        content,pages=packet();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='original.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'original.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        fs=await repo.add_fields([f.model_copy(update={'filing_id':filing.id},deep=True) for f in fields()]);before={f.id:f.model_dump() for f in fs[:-1]}
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fs)
        assert saved.package_documents==filing.package_documents
        assert {f.id:f.model_dump() for f in after if f.id in before}==before
        premium=next(f for f in after if f.mapped_rule_key==RULE)
        assert premium.value==premium.proposed_value=='300' and premium.status==ExtractedFieldStatus.MATCHED
    asyncio.run(run())
