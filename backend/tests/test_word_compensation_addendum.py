import hashlib
from decimal import Decimal
from io import BytesIO
import zipfile
import pytest

from test_closed_word_source import source
from app.services.schedule_a_word_source import closed_word_roster,_field_updates
from app.models import ExtractedField,FormType


ADDENDUM='''Addendum to Schedules A & C (Form 5500) Part I
Name of Plan: EXAMPLE WELFARE PLAN
Part I Information Concerning Insurance Contract Coverage, Fee and Compensations
(b) Contract or Identification number: POLICY-42
(a) Name and address of the agents, brokers or other persons to whom commissions or fees were paid:
ANOTHER BROKER LLC
2 MAIN STREET
BOSTON MA 02110
Bonus Amount: $25.00
Manual Payment:
Total (b):
Schedule C
Part I Service Provider Information
2. List service providers
(a) Name
(b) Employer Identification Number
(e) Fees and Commissions paid by plan
(f) Nature of service code
Bonus Amount:
Manual Payment:
Total (f):
* The amounts shown in this addendum will need to be added to the amounts shown in Schedule A.
'''


def document(addendum=ADDENDUM, *, special='', extra=''):
    content=source(extra=addendum+extra,special=special)
    out=BytesIO()
    with zipfile.ZipFile(BytesIO(content)) as original,zipfile.ZipFile(out,'w') as archive:
        for name in original.namelist():
            data=original.read(name)
            if name=='word/document.xml':
                data=data.replace(b'Part I Information Concerning Insurance Contract Coverage, Fee, and Commissions',
                    b'Name of Plan: EXAMPLE WELFARE PLAN\nPart I Information Concerning Insurance Contract Coverage, Fee, and Commissions',1)
            archive.writestr(name,data)
    return out.getvalue()


def test_complete_native_word_addendum_keeps_its_own_recipient_and_fee_cell():
    content=document();answer=closed_word_roster(content)
    assert answer is not None
    assert answer.proof.source_sha256==hashlib.sha256(content).hexdigest()
    assert [(r.name,r.commission_total,r.fee_total) for r in answer.rows]==[
        ('Example Brokerage LLC','100.00','0.00'),('ANOTHER BROKER LLC','0.00','25.00')]
    assert answer.persons=='620'
    assert {r.source_page for r in answer.rows}=={1}  # One logical native body, not asserted pagination.


def test_outbound_fee_role_sums_the_main_and_confirmed_addendum_cells():
    answer=closed_word_roster(document());assert answer is not None
    field=ExtractedField(filing_id='test',source_field_name='3c. Amount of Fees',normalized_field_name='fees',
        mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',value='0',form_type=FormType.SCHEDULE_A)
    updates=_field_updates([field],answer)
    assert len(updates)==1 and updates[0][1].value==updates[0][1].proposed_value
    assert Decimal(updates[0][1].value)==Decimal('25.00')
    assert 'Verified sum of full labelled recipient payment columns;' in updates[0][1].source_text


@pytest.mark.parametrize('problem',['other_contract','other_plan','no_name','manual_paid','schedule_c_paid','extra_cash',
    'bare_cash','excess_precision','other_body','image','field','revision','bad_period'])
def test_incomplete_or_competing_word_addenda_cannot_close_a_roster(problem):
    appendix=ADDENDUM;special='';extra=''
    if problem=='other_contract':appendix=appendix.replace('POLICY-42','OTHER')
    if problem=='other_plan':appendix=appendix.replace('EXAMPLE WELFARE PLAN','OTHER PLAN')
    if problem=='no_name':appendix=appendix.replace('ANOTHER BROKER LLC','')
    if problem=='manual_paid':appendix=appendix.replace('Manual Payment:\nTotal (b):','Manual Payment: $5.00\nTotal (b):')
    if problem=='schedule_c_paid':appendix=appendix.replace('(e) Fees and Commissions paid by plan','(e) Fees and Commissions paid by plan $5.00')
    if problem=='extra_cash':extra='Unassigned $7'
    if problem=='bare_cash':extra='Unassigned 7.00'
    if problem=='excess_precision':appendix=appendix.replace('$25.00','$25.001')
    if problem=='other_body':extra='Part I Information Concerning Insurance Contract Coverage'
    if problem=='image':special='<w:p><w:r><w:drawing/></w:r></w:p>'
    if problem=='field':special='<w:p><w:r><w:instrText>INCLUDETEXT</w:instrText></w:r></w:p>'
    if problem=='revision':special='<w:del><w:r><w:delText>Unresolved</w:delText></w:r></w:del>'
    content=document(appendix,special=special,extra=extra)
    if problem=='bad_period':
        out=BytesIO()
        with zipfile.ZipFile(BytesIO(content)) as original,zipfile.ZipFile(out,'w') as changed:
            for name in original.namelist():changed.writestr(name,original.read(name).replace(b'2/28/2026',b'2/28/2024'))
        content=out.getvalue()
    assert closed_word_roster(content) is None


def test_equivalent_recipient_names_are_not_merged_across_main_and_bonus_cells():
    answer=closed_word_roster(document(ADDENDUM.replace('ANOTHER BROKER LLC','Example Brokerage LLC')))
    assert answer is not None and len(answer.rows)==2
    assert answer.rows[0].payment_components[0].component_id!=answer.rows[1].payment_components[0].component_id
    assert sum(Decimal(r.commission_total) for r in answer.rows)==100
    assert sum(Decimal(r.fee_total) for r in answer.rows)==25


@pytest.mark.parametrize('identity',['P.O. BOX 123','BOSTON MA 02110','SUITE 1950','100 BROADWAY'])
def test_address_fragments_cannot_become_an_unnamed_bonus_recipient(identity):
    appendix=ADDENDUM.replace('ANOTHER BROKER LLC\n2 MAIN STREET\nBOSTON MA 02110',identity)
    assert closed_word_roster(document(appendix)) is None


def test_numeric_business_name_with_explicit_entity_words_is_not_an_address_fragment():
    answer=closed_word_roster(document(ADDENDUM.replace('ANOTHER BROKER LLC','123 Main Street Advisors LLC')))
    assert answer is not None and answer.rows[1].name=='123 Main Street Advisors LLC'


def test_client_approved_status_reason_and_other_errors_are_preserved():
    from app.models import ExtractedFieldStatus,ExtractionValidationResult
    answer=closed_word_roster(document());assert answer is not None
    f=ExtractedField(filing_id='test',source_field_name='Persons',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value='600',
        form_type=FormType.SCHEDULE_A,status_reason='The client approved this population')
    assert _field_updates([f],answer)==[]
    f.status_reason='';f.validation_results=[ExtractionValidationResult(validator='unrelated_source_problem',status='ERROR',reason='Unresolved')]
    after=_field_updates([f],answer)[0][1]
    assert after.status==ExtractedFieldStatus.LOW_CONFIDENCE and after.proposed_value==''
    assert any(v.validator=='unrelated_source_problem' and v.status=='ERROR' for v in after.validation_results)


def test_auxiliary_word_payment_cannot_disappear_from_the_complete_inventory():
    from xml.sax.saxutils import escape
    content=document();out=BytesIO()
    with zipfile.ZipFile(BytesIO(content)) as original,zipfile.ZipFile(out,'w') as archive:
        for name in original.namelist():archive.writestr(name,original.read(name))
        archive.writestr('word/header1.xml','<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>'+escape('Extra fee $7.00')+'</w:t></w:r></w:p></w:hdr>')
    assert closed_word_roster(out.getvalue()) is None


@pytest.mark.parametrize('condition',['valid','wrong_hash','wrong_contract','reviewed_roster'])
def test_stored_word_addendum_recovery_preserves_choices_receipt_and_physical_cells(condition):
    import asyncio
    from unittest.mock import patch
    from app.models import Filing,ExtractedFieldStatus,ScheduleABrokerRosterReview,ScheduleABrokerRow,FTWilliamsReview
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content=document();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='carrier.docx',content_type='application/octet-stream',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'carrier.docx','s3_key':'original',
                'source_sha256':'0'*64 if condition=='wrong_hash' else hashlib.sha256(content).hexdigest()}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='Prior Broker LLC',commission_total='50',fee_total='0')],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'reviewer':'test'} if condition=='reviewed_roster' else None)))
        fields=await repo.add_fields([
            ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',
                value='OTHER' if condition=='wrong_contract' else 'POLICY-42',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='Fees',normalized_field_name='fees',mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',value='0',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='Persons',normalized_field_name='persons',mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',
                value='600',proposed_value='600',keep_current_context='Keep current',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='Beginning',normalized_field_name='beginning',mapped_rule_key='schedule_a_part_i_1f_policy_year_beginning_date',
                value='04/01/2025',status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A)])
        protected=[f.model_dump(mode='json') for f in fields[2:]]
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2))
        archived=review.model_dump(mode='json');packages=filing.package_documents.copy()
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert [f.model_dump(mode='json') for f in after[2:]]==protected
        assert saved.package_documents==packages and (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==archived
        if condition!='valid':
            assert [r.name for r in saved.schedule_a_broker_rows]==['Prior Broker LLC']
            return
        assert saved.schedule_a_broker_roster.mode=='REPLACE' and not saved.schedule_a_broker_roster.reviewer_confirmation
        assert len(saved.schedule_a_broker_rows)==2 and Decimal(after[1].value)==25
        components=[c.component_id for r in saved.schedule_a_broker_rows for c in r.payment_components]
        assert len(components)==len(set(components))==3
        before_rows=[r.model_dump(mode='json') for r in saved.schedule_a_broker_rows]
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            again,repeated=await verify_stored_schedule_a_source(repo,saved,after)
        assert [r.model_dump(mode='json') for r in again.schedule_a_broker_rows]==before_rows
        assert Decimal(repeated[1].value)==25
        assert [f.model_dump(mode='json') for f in repeated[2:]]==protected
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==archived
    asyncio.run(run())
