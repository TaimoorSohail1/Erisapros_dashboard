from io import BytesIO
from unittest.mock import patch
import pytest
from openpyxl import Workbook
from app.models import ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,FormType,DocumentType
from app.services.schedule_a_workbook_carrier import issuer_header,workbook_carrier_updates


def source(problem=None):
    book=Workbook();s=book.active;s.title='Employer'
    for k,v in {'A1':'Mass General Brigham Health Plan','A3':'Schedule A Information','A5':'Group Name','B5':'Example Employer LLC',
        'A7':'Group Number','B7':'ARAC100/ARAC200 ','A9':'Contract Period','B9':'04/01/2025  to  03/31/2026',
        'A30':'AHP NAIC = 11109','A32':'AHP Tax ID = 04-2932021'}.items():s[k]=v
    billing=book.create_sheet('Billing');billing['A1']=s['A1'].value;billing['A2']='Billing Invoice Register'
    last=book.create_sheet('Last Bill');last['A1']='Example Employer LLC';last['A28']='Example Employer LLC - PPO'
    if problem=='missing_title':s['A3']='Premium Statement'
    if problem=='missing_carrier':s['A1']=''
    if problem=='other_issuer':billing['A1']='Another Health Plan'
    if problem=='employer_is_issuer':s['B5']=s['A1'].value
    if problem=='unknown_identifiers':s['A30']='AHP NAIC = 99999'
    if problem=='missing_group_role':s['A7']='Number'
    if problem=='unclear_contract':s['B7']='Unconfirmed'
    if problem=='ambiguous_period':s['B9']='2025'
    if problem=='formula':s['B5']='="Employer"'
    if problem=='second_summary':book.copy_worksheet(s)
    if problem=='second_billing':book.copy_worksheet(billing)
    out=BytesIO();book.save(out);return out.getvalue()


def field(**changes):
    values=dict(filing_id='test',source_field_name='1a. Name of Insurance Company',normalized_field_name='carrier',
        mapped_rule_key='schedule_a_part_i_1a_name_of_insurance_company',value='Example Employer LLC - PPO',
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[ExtractionValidationResult(validator='source_value_conflict',status='ERROR',reason='Competing carrier candidates.')])
    values.update(changes);return ExtractedField(**values)


def test_primary_header_owns_name_not_employer_or_last_bill_label():
    content=source();assert issuer_header(content)[:2]==(1,'Mass General Brigham Health Plan')
    original=field();before=original.model_dump();updated=workbook_carrier_updates(content,[original])[0][1]
    assert original.model_dump()==before
    assert updated.value=='Mass General Brigham Health Plan' and updated.status==ExtractedFieldStatus.MATCHED
    assert '11109' in updated.source_text and 'PPO' not in updated.source_text


@pytest.mark.parametrize('problem',['missing_title','missing_carrier','other_issuer','employer_is_issuer','unknown_identifiers',
    'missing_group_role','unclear_contract','ambiguous_period','formula','second_summary','second_billing'])
def test_ambiguous_issuer_roles_stay_held(problem):
    assert issuer_header(source(problem)) is None


@pytest.mark.parametrize('changes',[{'status':ExtractedFieldStatus.EDITED},{'keep_current_context':'Keep Current'},
    {'proposed_value':'Reviewer supplied name'},{'status_reason':'Client-approved value'}])
def test_reviewer_choices_are_not_overwritten(changes):
    assert not workbook_carrier_updates(source(),[field(**changes)])


def test_business_decision_remains_even_after_source_name_is_fixed():
    original=field();original.validation_results.append(ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason='Confirm target.'))
    changed=workbook_carrier_updates(source(),[original])[0][1]
    assert changed.value=='Mass General Brigham Health Plan' and changed.status==ExtractedFieldStatus.LOW_CONFIDENCE and not changed.proposed_value


def test_competing_field_records_remain_held():
    assert not workbook_carrier_updates(source(),[field(),field()])


def test_independent_cell_reader_disagreement_cannot_prove_name():
    from app.services import schedule_a_workbook_carrier as service
    real=service.load_workbook
    def altered(*a,**kw):
        book=real(*a,**{**kw,'read_only':False});book.worksheets[0]['B5']='Different Employer';return book
    with patch.object(service,'load_workbook',side_effect=altered):assert issuer_header(source()) is None


def test_non_workbook_is_not_an_issuer_proof():
    assert issuer_header(b'not a workbook') is None


def test_stored_path_preserves_source_brokers_and_other_fields():
    import asyncio,hashlib
    from app.models import Filing,ScheduleABrokerRow
    from app.repositories import MemoryRepository
    from app.services.schedule_a_workbook_source import verify_stored_workbook_source
    async def run():
        content=source();repo=MemoryRepository()
        doc={'document_type':'SCHEDULE_A','file_name':'original.xlsx','s3_key':'source','source_sha256':hashlib.sha256(content).hexdigest()}
        filing=await repo.create_filing(Filing(file_name='original.xlsx',content_type='application/octet-stream',file_size=len(content),s3_key='source',package_documents=[doc],schedule_a_broker_rows=[ScheduleABrokerRow(name='Existing LLC',commission_total='50',fee_total='0')]))
        before=filing.model_dump(mode='json')
        other=field(mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='ARAC100/ARAC200')
        fields=await repo.add_fields([f.model_copy(update={'filing_id':filing.id}) for f in [field(),other]])
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_workbook_source(repo,filing,fields,doc)
        assert after[0].value=='Mass General Brigham Health Plan'
        assert after[1].model_dump()==fields[1].model_dump()
        for key in ['package_documents','schedule_a_broker_rows','schedule_a_broker_roster']:
            assert saved.model_dump(mode='json')[key]==before[key]
    asyncio.run(run())
