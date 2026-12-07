from io import BytesIO
import pytest
from test_parallel_packet import Canvas,table,text
from app.services.extractor import extract_pdf_layout_text_pages


def document(*,premium_start='11/01/2025',cover_policy='982101',start='11/01/2025',duplicate=False):
    out=BytesIO();c=Canvas(out)
    text(c,'Sun Life Assurance Company of Canada Group Policy Number: '+cover_policy);c.showPage()
    text(c,'5500 Schedule A Insurance Information')
    table(c,[['Name','Policy/Account\nNumber','Date'],['EXAMPLE CLIENT','982101','10/05/2026']],
        [300,100,100],[25,30],630)
    policy=[['Name of insurance carrier','EIN (Insurance Carrier)','NAIC code','Policy or Contract Year',''],
        ['','','','From','To'],['Sun Life Assurance Company of Canada','38-1082080','80802',start,'03/31/2026'],
        ['Contract or identification number','SEE ABOVE #','Approximate number of persons covered at end of policy or contract year','','326'],
        ['Insurance fees and commissions paid to agents, brokers, and other persons:\nTotal Amount of commissions paid\n$0.00','','','','']]
    spans=[((0,0),(0,1)),((1,0),(1,1)),((2,0),(2,1)),((3,0),(4,0)),((2,3),(3,3)),((0,4),(3,4))]
    table(c,policy,[160,100,80,80,80],[25,20,35,35,40],400,spans)
    text(c,'Total Premium received '+premium_start+' to 03/31/2026 Type of Benefit Gross Premium',y=370)
    if duplicate:text(c,'5500 Schedule A Insurance Information',y=320)
    c.save();return out.getvalue()


def recover(content):
    from app.services.schedule_a_sunlife_period import sunlife_policy_period
    return sunlife_policy_period(content,extract_pdf_layout_text_pages(content))


def test_reads_policy_roles_instead_of_calendar_year_or_cover_letter_date():
    fields=recover(document())
    assert [f.value for f in fields]==['11/01/2025','03/31/2026']
    assert all(f.page==2 and f.confidence==.99 for f in fields)
    assert all(f.evidence and not f.validation_results for f in fields)


@pytest.mark.parametrize('fault',[{'premium_start':'10/01/2025'},{'cover_policy':'999999'},
    {'start':'11/31/2025'},{'duplicate':True}])
def test_competing_roles_contracts_or_invalid_dates_do_not_recover(fault):
    assert recover(document(**fault))==[]


def test_independent_native_disagreement_retains_review(monkeypatch):
    monkeypatch.setattr('app.services.schedule_a_sunlife_period._agree_cells',lambda *a:False)
    assert recover(document())==[]


def test_new_provider_extraction_uses_the_same_source_role_repair():
    from app.models import NormalizedExtractionField,NormalizedExtractionResult
    from app.services.schedule_a_benefit_identity import reconcile_benefit_identity
    content=document();result=NormalizedExtractionResult(provider='test',fields=[
        NormalizedExtractionField(field_name='1f. Policy Year Beginning Date',value='01/01/2025'),
        NormalizedExtractionField(field_name='1g. Policy Year Ending Date',value='12/31/2025')])
    reconcile_benefit_identity(result,content,extract_pdf_layout_text_pages(content))
    assert [f.value for f in result.fields]==['11/01/2025','03/31/2026']
    assert not result.schedule_a_broker_rows and not result.schedule_a_broker_roster


def test_matching_current_dates_do_not_remove_a_real_worksheet_difference():
    from app.models import ExtractedField,FormType,DocumentType,ExtractedFieldStatus,ScheduleAWorksheetSummary
    from app.services.ftwilliams_review import FTWilliamsReviewService
    native=recover(document())
    fields=[ExtractedField(filing_id='test',source_field_name=n.field_name,normalized_field_name=n.field_name,
        mapped_rule_key=key,mapped_label=n.field_name,form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,
        value=n.value,proposed_value=n.value,status=ExtractedFieldStatus.MATCHED,source_text=n.source_text)
        for key,n in zip(['schedule_a_part_i_1f_policy_year_beginning_date','schedule_a_part_i_1g_policy_year_ending_date'],native)]
    fields += [ExtractedField(filing_id='test',source_field_name=label,normalized_field_name=label,
        mapped_rule_key=key,mapped_label=label,value=value,proposed_value=value,form_type=FormType.SCHEDULE_A)
        for key,label,value in [('schedule_a_part_i_1a_name_of_insurance_company','1a. Name of Insurance Company','Sun Life Assurance Company of Canada'),
        ('schedule_a_part_i_1d_contract_policy_number','1d. Contract/Policy Number','982101')]]
    service=FTWilliamsReviewService()
    comparisons=service._comparison_fields(fields,{}, {'InsPolicyFromDate':'11/01/2025','InsPolicyToDate':'03/31/2026'},update_fields=fields)
    worksheet=ScheduleAWorksheetSummary(source='Plan Worksheet',carrier_name='Sun Life Assurance Company of Canada',
        account_number='982101',period_begin='10/01/2025',period_end='03/31/2026')
    service._mark_plan_worksheet_conflicts(comparisons,fields,[worksheet])
    start=next(c for c in comparisons if c.rule_key=='schedule_a_part_i_1f_policy_year_beginning_date')
    assert start.decision.value=='NO_CHANGE' and '10/01/2025' in ' '.join(start.processing_warnings)


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy_missing_quote',[False,True])
async def test_stored_repair_preserves_source_and_reviewer_dates_without_approving_brokers(legacy_missing_quote):
    import hashlib
    from unittest.mock import patch,AsyncMock
    from app.models import Filing,ExtractedField,FormType,DocumentType,ExtractedFieldStatus
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    content=document();sha=hashlib.sha256(content).hexdigest();repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
        package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','s3_key':'original','source_sha256':sha}]))
    fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name=label,normalized_field_name=label,
        mapped_rule_key=key,form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,
        value=value,proposed_value=value,status=status) for key,label,value,status in [
        ('schedule_a_part_i_1f_policy_year_beginning_date','1f. Policy Year Beginning Date','01/01/2025',ExtractedFieldStatus.MATCHED),
        ('schedule_a_part_i_1g_policy_year_ending_date','1g. Policy Year Ending Date','03/15/2026',ExtractedFieldStatus.EDITED)]])
    protected=fields[1].model_dump(mode='json')
    if legacy_missing_quote:
        from app.services.schedule_a_benefit_identity import LEGACY_MISSING_QUOTE
        fields[0].status=ExtractedFieldStatus.LOW_CONFIDENCE;fields[0].status_reason=LEGACY_MISSING_QUOTE
    with patch('app.services.storage.StorageService.load_pdf',return_value=content),patch('app.services.ftwilliams.FTWilliamsService.send_xml',new=AsyncMock(side_effect=AssertionError('No vendor transport'))) as send:
        saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
    send.assert_not_awaited()
    assert after[0].value=='11/01/2025' and after[0].status==ExtractedFieldStatus.MATCHED
    assert after[1].model_dump(mode='json')==protected
    assert saved.package_documents==filing.package_documents
    assert not saved.schedule_a_broker_roster or saved.schedule_a_broker_roster.mode=='PRESERVE'
