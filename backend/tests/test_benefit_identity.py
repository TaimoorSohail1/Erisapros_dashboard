"""Regress identity-role errors through fresh and stored source workflows."""
import asyncio,hashlib
from unittest.mock import patch
import pytest
from app.models import (ExtractedField,ExtractedFieldStatus,FormType,DocumentType,
    ExtractionValidationResult,NormalizedExtractionField,NormalizedExtractionResult,Filing,FTWilliamsReview)
from test_carried_benefit_grid import MAIN,FINANCIAL
from test_schedule_a_source_groups import pdf_bytes

NAME='schedule_a_part_i_1a_name_of_insurance_company'
CONTRACT='schedule_a_part_i_1d_contract_policy_number'
REASON='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.'

def source(a=MAIN,b=FINANCIAL):
    from app.services.extractor import extract_pdf_layout_text_pages
    content=pdf_bytes([a,b])
    return content,extract_pdf_layout_text_pages(content)

def field(key=NAME,**overrides):
    return ExtractedField(filing_id='filing',source_field_name='carrier',normalized_field_name='carrier',
        mapped_rule_key=key,mapped_label='1a. Name of Insurance Company' if key==NAME else '1d. Contract/Policy Number',
        value='(a) EXAMPLE INSURANCE COMPANY (b)' if key==NAME else '57',page=1,
        source_text=MAIN,status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason=REASON,
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,**overrides)

def test_two_reads_select_labelled_carrier_and_full_master_contract():
    from app.services.schedule_a_benefit_identity import corroborated_benefit_identity
    content,pages=source();fields=corroborated_benefit_identity(content,pages)
    values={f.field_name:f.value for f in fields}
    assert values=={'1a. Name of Insurance Company':'EXAMPLE INSURANCE COMPANY',
        '1b. Insurance Carrier EIN':'12-3456789','1c. NAIC Code':'12345','1d. Contract/Policy Number':'POLICY-42'}
    assert all(f.page and f.source_text and f.evidence for f in fields)


def test_identity_roles_survive_ampersand_benefits_and_formatted_population_counts():
    from app.services.schedule_a_benefit_identity import corroborated_benefit_identity
    main = MAIN.replace('ACC', 'AD&D').replace('57   63', '2,533   63')
    financial = FINANCIAL.replace('ACC', 'AD&D')
    content, pages = source(main, financial)
    values = {f.field_name: f.value for f in corroborated_benefit_identity(content, pages)}
    assert values['1a. Name of Insurance Company'] == 'EXAMPLE INSURANCE COMPANY'
    assert values['1d. Contract/Policy Number'] == 'POLICY-42'

@pytest.mark.parametrize('problem',['contract','employer','ein','naic','carrier','footer','competing_carrier','period','extra_page','native_disagreement'])
def test_ambiguous_or_disagreeing_identity_stays_held(problem):
    from app.services.schedule_a_benefit_identity import corroborated_benefit_identity
    a,b=MAIN,FINANCIAL
    if problem=='contract':b=b.replace('POLICY-42','POLICY-43')
    if problem=='employer':b=b.replace('EXAMPLE WELFARE PLAN','OTHER EMPLOYER')
    if problem=='ein':b=b.replace('12-3456789','98-7654321')
    if problem=='naic':b=b.replace('12345','54321')
    if problem=='carrier':b=b.replace('EXAMPLE INSURANCE COMPANY','DIFFERENT INSURANCE COMPANY')
    if problem=='footer':b=b.replace('Number POLICY-42','Number POLICY-420')
    if problem=='competing_carrier':a+='\nName of Insurance Carrier:\n(a) DIFFERENT COMPANY (b) EIN: 98-7654321 (c) NAIC Code: 54321'
    if problem=='period':a=a.replace('CI    CI    40   47   0   3/1/2025','CI    CI    40   47   0   4/1/2025')
    content,pages=source(a,b)
    if problem=='extra_page':content=pdf_bytes([a,b,'Another policy']);pages.append((3,'Another policy'))
    if problem=='native_disagreement':
        with patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='different source word'):
            assert corroborated_benefit_identity(content,pages)==[]
    else:assert corroborated_benefit_identity(content,pages)==[]

def test_identity_can_be_verified_without_approving_disputed_payments():
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content,pages=source(MAIN.replace('paid: 150.00','paid: 151.00'))
    updates=benefit_identity_updates(content,pages,[field(),field(CONTRACT)])
    assert [new.value for old,new in updates]==['EXAMPLE INSURANCE COMPANY','POLICY-42']
    assert all(new.status==ExtractedFieldStatus.MATCHED for old,new in updates)


def test_new_local_extraction_uses_master_contract_instead_of_coverage_count():
    from app.services.extractor import extract_fields_from_pdf_text
    content,_=source()
    values={f.field_name:f for f in extract_fields_from_pdf_text(content)}
    assert values['1a. Name of Insurance Company'].value=='EXAMPLE INSURANCE COMPANY'
    assert values['1d. Contract/Policy Number'].value=='POLICY-42'
    assert values['1d. Contract/Policy Number'].candidate_values==['POLICY-42']


def test_fresh_source_recovery_preserves_client_approved_identity():
    from app.services.schedule_a_benefit_identity import reconcile_benefit_identity
    content,pages=source()
    approved=NormalizedExtractionField(field_name='1a. Name of Insurance Company',value='Confirmed client carrier',
        validation_results=[ExtractionValidationResult(validator='business_rule_confirmation',status='PASS',reason='Client-approved identity.')])
    result=NormalizedExtractionResult(provider='provider',fields=[approved])
    before=result.model_dump(mode='json')
    reconcile_benefit_identity(result,content,pages)
    assert result.model_dump(mode='json')==before

@pytest.mark.parametrize('protection',['edited','ignored','keep_current','client','manual','different_proposal','other_form','other_document','unknown_legacy','duplicate'])
def test_human_choices_and_unknown_holds_are_not_overwritten(protection):
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content,pages=source();f=field()
    if protection=='edited':f.status=ExtractedFieldStatus.EDITED
    if protection=='ignored':f.status=ExtractedFieldStatus.IGNORED
    if protection=='keep_current':f.keep_current_context='confirmed current'
    if protection=='client':f.validation_results=[ExtractionValidationResult(validator='business_rule_confirmation',status='PASS',reason='Client-approved value.')]
    if protection=='manual':f.status_reason='Manual reviewer change'
    if protection=='different_proposal':f.proposed_value='A separate selected value'
    if protection=='other_form':f.form_type=FormType.FORM_5500
    if protection=='other_document':f.source_document_type=DocumentType.PLAN_WORKSHEET
    if protection=='unknown_legacy':f.status_reason='Unexplained hold'
    fields=[f,f.model_copy(deep=True)] if protection=='duplicate' else [f]
    before=[x.model_dump(mode='json') for x in fields]
    assert benefit_identity_updates(content,pages,fields)==[]
    assert [x.model_dump(mode='json') for x in fields]==before

def test_unrelated_validation_error_survives_source_role_correction():
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    content,pages=source();f=field()
    f.validation_results=[ExtractionValidationResult(validator='candidate_conflict',status='ERROR',reason='Multiple source candidates disagree for this field.'),
        ExtractionValidationResult(validator='automatic_update_policy',status='ERROR',reason='Rule requires review.')]
    old,new,=benefit_identity_updates(content,pages,[f])[0]
    assert new.value=='EXAMPLE INSURANCE COMPANY' and new.status==ExtractedFieldStatus.LOW_CONFIDENCE
    assert new.proposed_value=='' and any(v.validator=='automatic_update_policy' and v.status=='ERROR' for v in new.validation_results)
    assert not any(v.validator=='candidate_conflict' and v.status=='ERROR' for v in new.validation_results)

def test_fresh_pipeline_replaces_wrong_roles_and_retains_original_candidates_in_trace():
    from app.services.schedule_a_benefit_identity import reconcile_benefit_identity
    from app.services.schedule_a_extraction_pipeline import apply_schedule_a_pipeline
    content,pages=source()
    result=NormalizedExtractionResult(provider='provider',fields=[
        NormalizedExtractionField(field_name='1a. Name of Insurance Company',value='(a) EXAMPLE INSURANCE COMPANY (b)',candidate_values=['EXAMPLE INSURANCE COMPANY'],page=1,source_text=MAIN),
        NormalizedExtractionField(field_name='1d. Contract/Policy Number',value='57',candidate_values=['POLICY'],page=1,source_text=MAIN)])
    reconcile_benefit_identity(result,content,pages)
    final=apply_schedule_a_pipeline(result,authoritative=True)
    assert [(f.field_name,f.value) for f in final.fields if f.field_name.startswith(('1a.','1d.'))]==[
        ('1a. Name of Insurance Company','EXAMPLE INSURANCE COMPANY'),('1d. Contract/Policy Number','POLICY-42')]
    assert all(not any(v.status=='ERROR' for v in f.validation_results) for f in final.fields if f.field_name.startswith(('1a.','1d.')))
    assert final.raw['benefit_identity_source_recovery']['source_sha256']==hashlib.sha256(content).hexdigest()
    assert final.raw['benefit_identity_source_recovery']['previous_fields'][1]['value']=='57'

@pytest.mark.parametrize('parser_caption',[False,True])
def test_stored_recovery_runs_with_already_verified_roster_and_preserves_receipt(parser_caption):
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content,pages=source();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='report.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'report.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            filing,_=await verify_stored_schedule_a_source(repo,filing,[])
        assert filing.schedule_a_broker_roster.mode=='REPLACE'
        fields=await repo.add_fields([field().model_copy(update={'filing_id':filing.id}),field(CONTRACT).model_copy(update={'filing_id':filing.id})])
        if parser_caption:
            for f in fields:
                f.source_text='Guardian Schedule A/5500 parser'
                f.validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',reason='Original parser role requires recovery.')]
        original_save=repo.save_source_verification
        async def save_unique_preimages(filing,pairs,values):
            assert len({before.id for before,after in pairs})==len(pairs)
            return await original_save(filing,pairs,values)
        repo.save_source_verification=save_unique_preimages
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2))
        archived=review.model_dump(mode='json');before=filing.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert [f.value for f in after]==['EXAMPLE INSURANCE COMPANY','POLICY-42']
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==archived
        assert saved.schedule_a_broker_roster.model_dump(mode='json')==before['schedule_a_broker_roster']
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            repeated,again=await verify_stored_schedule_a_source(repo,saved,after)
        assert [f.model_dump(mode='json') for f in again]==[f.model_dump(mode='json') for f in after]
    asyncio.run(run())
