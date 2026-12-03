import asyncio
import hashlib
from io import BytesIO
from unittest.mock import patch
from openpyxl import Workbook
from app.models import Filing,ExtractedField,FormType,ExtractedFieldStatus
from app.repositories import MemoryRepository
from app.services.schedule_a_workbook_source import closed_workbook_roster,verify_stored_workbook_source


def summary_source(*,commission=5110.2,extra=None,members=199):
    book=Workbook();sheet=book.active
    for row in [('Form 5500 - Insurance Information',),('Group Number:',None,'GROUP-42'),
                ('Number of Subscribers:',None,103),('Number of Members:',None,members),
                ('Commissions Paid:',None,5110.2),('Other Fees:',None,3406.8),
                ('BROKER COMMISSIONS',),('Broker Name:',None,'$Commissions Paid:',None,'$Other Fees'),
                ('Example Brokerage LLC',None,commission,None,3406.8)]:sheet.append(row)
    if extra:sheet.append(extra)
    b=BytesIO();book.save(b);return b.getvalue()


def test_summary_appendix_verifies_unique_recipient_and_printed_categories():
    contract,rows,proof,coverage=closed_workbook_roster(summary_source())
    assert contract=='GROUP-42'
    assert len(rows)==1 and rows[0].name=='Example Brokerage LLC'
    assert rows[0].commission_total=='5110.2' and rows[0].fee_total=='3406.8'
    assert not rows[0].address_line_1  # No address is printed; none is inferred.
    assert closed_workbook_roster(summary_source(commission=5000)) is None
    assert closed_workbook_roster(summary_source(extra=('Unassigned payment',None,50))) is None


def test_workbook_members_recovery_uses_members_not_subscribers_and_preserves_edit():
    from app.services.schedule_a_workbook_source import workbook_population_updates
    from app.models import ExtractionValidationResult
    f=ExtractedField(filing_id='filing',source_field_name='Persons covered',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value='103',proposed_value='',
        status=ExtractedFieldStatus.LOW_CONFIDENCE,form_type=FormType.SCHEDULE_A,
        validation_results=[ExtractionValidationResult(validator='persons_covered_semantics',status='ERROR',reason='Subscriber and member counts disagree.')])
    updates=workbook_population_updates(summary_source(),[f])
    assert len(updates)==1
    assert updates[0][1].value=='199' and updates[0][1].proposed_value=='199'
    f.status=ExtractedFieldStatus.EDITED
    assert not workbook_population_updates(summary_source(),[f])
    f.status=ExtractedFieldStatus.LOW_CONFIDENCE
    assert not workbook_population_updates(summary_source(members='unknown'),[f])


def test_confirmed_brokers_remain_unchanged_while_member_count_recovers():
    from app.models import ExtractionValidationResult,ScheduleABrokerRosterReview,ScheduleABrokerRow
    async def run():
        content=summary_source();repo=MemoryRepository()
        document={'document_type':'SCHEDULE_A','file_name':'summary.xlsx','s3_key':'stored','source_sha256':hashlib.sha256(content).hexdigest()}
        filing=await repo.create_filing(Filing(file_name='summary.xlsx',content_type='application/octet-stream',file_size=len(content),s3_key='stored',package_documents=[document],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='Reviewer Recipient LLC',commission_total='50',fee_total='0')],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'reviewer':'test'})))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='GROUP-42',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='Persons',normalized_field_name='persons',mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value='103',proposed_value='',form_type=FormType.SCHEDULE_A,
                validation_results=[ExtractionValidationResult(validator='persons_covered_semantics',status='ERROR',reason='Counts disagree.')])])
        protected=[r.model_dump() for r in filing.schedule_a_broker_rows],filing.schedule_a_broker_roster.model_dump()
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_workbook_source(repo,filing,fields,document)
        assert after[1].value=='199'
        assert ([r.model_dump() for r in saved.schedule_a_broker_rows],saved.schedule_a_broker_roster.model_dump())==protected
    asyncio.run(run())

def source(total=100,detail=100):
    book=Workbook();sheet=book.active;sheet.title='Carrier form'
    for row in [('1(d)','Contract','POLICY-1'),('2(a)','Commission total',total),('2(b)','Fee total',0),
                ('3(a)','Recipient','Example Brokerage LLC\n160 FEDERAL STREET\n4th FLOOR\nBOSTON, MA 02110'),
                ('3(b)','Commission',detail),('3(c)','Fees','$0.00'),('3(e)','Code',3)]:sheet.append(row)
    b=BytesIO();book.save(b);return b.getvalue()

def test_independent_cells_agree_with_both_totals_and_complete_address():
    contract,rows,proof,coverage=closed_workbook_roster(source())
    row,=rows
    assert contract=='POLICY-1' and row.commission_total=='100' and row.fee_total=='0'
    assert (row.address_line_1,row.address_line_2,row.city,row.state,row.zip_code)==('160 FEDERAL STREET','4th FLOOR','BOSTON','MA','02110')
    assert row.organization_code=='3'

def test_mismatched_printed_total_cannot_verify_list():
    assert closed_workbook_roster(source(total=101)) is None

def test_missing_formula_cache_cannot_verify_list():
    assert closed_workbook_roster(source(detail='=50+50')) is None

def test_explicit_zero_organization_code_is_preserved_and_blank_defaults_to_three():
    from openpyxl import load_workbook
    for value,expected,defaulted in [(0,'0',False),(None,'3',True)]:
        book=load_workbook(BytesIO(source()));book.active['C7']=value;b=BytesIO();book.save(b)
        _,rows,_,_=closed_workbook_roster(b.getvalue())
        assert rows[0].organization_code==expected
        assert rows[0].organization_code_defaulted==defaulted

def test_all_sheets_checked_and_duplicate_policy_grid_not_assumed_same():
    from openpyxl import load_workbook
    book=load_workbook(BytesIO(source()));book.copy_worksheet(book.active);b=BytesIO();book.save(b)
    assert closed_workbook_roster(b.getvalue()) is None


def test_additional_compensation_sheet_cannot_hide_behind_plural_heading():
    from openpyxl import load_workbook
    book=load_workbook(BytesIO(source()))
    extra=book.create_sheet('Extra')
    extra.append(['Commissions paid'])
    extra.append(['Other Recipient LLC',50])
    b=BytesIO();book.save(b)
    assert closed_workbook_roster(b.getvalue()) is None

def test_stored_workbook_recovers_real_broker_without_reviewer_confirmation():
    async def run():
        content=source();repo=MemoryRepository()
        document={'document_type':'SCHEDULE_A','file_name':'any-carrier.xlsx','s3_key':'stored','source_sha256':hashlib.sha256(content).hexdigest()}
        filing=await repo.create_filing(Filing(file_name='any-carrier.xlsx',content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',file_size=len(content),s3_key='stored',package_documents=[document]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='POLICY-1',proposed_value='POLICY-1',form_type=FormType.SCHEDULE_A)])
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,fields=await verify_stored_workbook_source(repo,filing,fields,document)
        assert len(saved.schedule_a_broker_rows)==1
        assert saved.schedule_a_broker_roster.mode=='REPLACE'
        assert not saved.schedule_a_broker_roster.reviewer_confirmation
        assert saved.package_documents==filing.package_documents
    asyncio.run(run())
