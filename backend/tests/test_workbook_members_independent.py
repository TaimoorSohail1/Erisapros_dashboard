import asyncio
import hashlib
from io import BytesIO
from unittest.mock import patch
import pytest
from openpyxl import Workbook
from app.models import ExtractedField,ExtractedFieldStatus,ExtractionValidationResult,Filing,FormType,ScheduleABrokerRow
from app.repositories import MemoryRepository
from app.services.schedule_a_workbook_members import labelled_member_total
from app.services.schedule_a_workbook_source import closed_workbook_roster,verify_stored_workbook_source,workbook_population_updates


def fields():
    return [ExtractedField(filing_id='test',source_field_name='Contract',normalized_field_name='contract',mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='GROUP-42',form_type=FormType.SCHEDULE_A),
        ExtractedField(filing_id='test',source_field_name='Persons',normalized_field_name='persons',mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value='155',proposed_value='',form_type=FormType.SCHEDULE_A,status=ExtractedFieldStatus.LOW_CONFIDENCE,
            validation_results=[ExtractionValidationResult(validator='persons_covered_semantics',status='ERROR',reason='Subscriber is a different population.')])]


def workbook(problem=None):
    book=Workbook();sheet=book.active;sheet.title='Total'
    for row in [('Form 5500 - Insurance Information',),('Group Number:',None,'GROUP-42'),('Number of Subscribers:',None,155),('Number of Members:',None,306),
                ('Commissions Paid:',None,13256.50),('BROKER COMMISSIONS',),('Broker Name:',None,'$Commissions Paid:'),('Recipient One LLC',None,10310.57),('Recipient Two LLC',None,2945.93)]:sheet.append(row)
    if problem=='wrong_policy':sheet['C2']='OTHER-42'
    if problem=='multiple_policies':sheet['C2']='GROUP-42/OTHER-42'
    if problem=='unreadable_members':sheet['C4']='unknown'
    if problem=='negative_members':sheet['C4']=-1
    if problem=='fractional_members':sheet['C4']=306.5
    if problem=='subscriber_exceeds_members':sheet['C4']=100
    if problem=='formula_members':sheet['C4']='=155+151'
    if problem=='missing_subscriber_label':sheet['A3']='Population'
    if problem=='missing_title':sheet['A1']='Billing statement'
    if problem=='another_member_row':sheet.append(['Number of Members:',None,306])
    if problem=='another_policy_sheet':book.create_sheet('Other').append(['Group Number:',None,'OTHER-42'])
    output=BytesIO();book.save(output);return output.getvalue()


def test_member_role_recovers_without_manufacturing_complete_broker_proof():
    content=workbook()
    assert closed_workbook_roster(content) is None
    assert labelled_member_total(content,fields())[:2]==(1,'306')
    updated=workbook_population_updates(content,fields())
    assert len(updated)==1 and updated[0][1].value=='306' and updated[0][1].status==ExtractedFieldStatus.MATCHED


def test_unrelated_excel_float_serialization_does_not_block_literal_member_cells():
    from zipfile import ZipFile,ZIP_DEFLATED
    original=workbook();output=BytesIO()
    with ZipFile(BytesIO(original)) as source,ZipFile(output,'w',ZIP_DEFLATED) as target:
        for name in source.namelist():
            data=source.read(name)
            if name=='xl/worksheets/sheet1.xml':
                data=data.replace(b'<v>13256.5</v>',b'<v>147462.54999999999</v>')
            target.writestr(name,data)
    # Only the literal integer population is recovered; payments remain held.
    assert labelled_member_total(output.getvalue(),fields())[:2]==(1,'306')


@pytest.mark.parametrize('problem',['wrong_policy','multiple_policies','unreadable_members','negative_members','fractional_members','subscriber_exceeds_members','formula_members','missing_subscriber_label','missing_title','another_member_row','another_policy_sheet'])
def test_ambiguous_policy_or_population_roles_remain_held(problem):
    assert labelled_member_total(workbook(problem),fields()) is None


def test_normal_stored_path_retains_existing_brokers_and_source_bytes():
    async def run():
        content=workbook();repo=MemoryRepository()
        doc={'document_type':'SCHEDULE_A','file_name':'original.xlsx','s3_key':'source','source_sha256':hashlib.sha256(content).hexdigest()}
        filing=await repo.create_filing(Filing(file_name='original.xlsx',content_type='application/octet-stream',file_size=len(content),s3_key='source',package_documents=[doc],schedule_a_broker_rows=[ScheduleABrokerRow(name='Existing Recipient LLC',commission_total='50',fee_total='0')]))
        original=filing.model_dump(mode='json')
        fs=await repo.add_fields([f.model_copy(update={'filing_id':filing.id}) for f in fields()])
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_workbook_source(repo,filing,fs,doc)
        assert after[1].value=='306'
        for key in ['package_documents','schedule_a_broker_rows','schedule_a_broker_roster']:
            assert saved.model_dump(mode='json')[key]==original[key]
    asyncio.run(run())


@pytest.mark.parametrize('protection',['edited','keep_current','other_validator'])
def test_review_ownership_and_unrelated_validation_errors_are_retained(protection):
    fs=fields()
    if protection=='edited':fs[1].status=ExtractedFieldStatus.EDITED
    elif protection=='keep_current':fs[1].keep_current_context={'source':'reviewer'}
    else:fs[1].validation_results.append(ExtractionValidationResult(validator='business_rule_confirmation',status='ERROR',reason='A real separate issue.'))
    updates=workbook_population_updates(workbook(),fs)
    if protection!='other_validator':assert updates==[]
    else:assert updates[0][1].status==ExtractedFieldStatus.LOW_CONFIDENCE and updates[0][1].proposed_value==''
