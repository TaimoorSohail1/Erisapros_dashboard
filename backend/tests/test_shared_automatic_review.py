"""Regression cases for shared false holds, using synthetic source excerpts."""
from app.models import (NormalizedExtractionField,NormalizedExtractionResult,SourceEvidence,
    ExtractedField,ExtractedFieldStatus,FormType,DocumentType,ScheduleABrokerRow)
from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.schedule_a_customer_rules import default_blank_organization_codes
import pytest


def test_form_agency_heading_is_not_an_employee_population():
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='32',candidate_values=['32'],page=1,
        source_text='Approximate number of persons Policy or contract year\n(b) EIN covered at end of policy or contract\nyear (f) From (g) To\n12-3456789 12345 ABC32 32 03/01/2025 02/28/2026',
        evidence=[SourceEvidence(page=1,source_text='Employee Retirement Income Security Act\nEmployee Benefits Security Administration')])
    resolve_schedule_a_result(NormalizedExtractionResult(provider='test',fields=[field]))
    assert field.decision=='AUTOMATIC'


def test_ampersand_enrollment_label_identifies_the_combined_population():
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='1581',page=1,
        source_text='LAST MONTH OF PERIOD ENROLLMENT\nEmployees 718 0 0\nEmployee & Dependents 1581 0 0')
    resolve_schedule_a_result(NormalizedExtractionResult(provider='test',fields=[field]))
    assert field.decision=='AUTOMATIC'


def test_footnote_factors_are_not_alternative_covered_totals():
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='578',candidate_values=['578','1'],page=1,
        source_text='1.e. Approximate Number of Persons Covered 578\nat End of Policy or Contract Year: **',
        evidence=[SourceEvidence(page=1,source_text='** Approximate number of persons covered uses the following factors: Individual 1, Family 2, Composite 2, Two-Party 2')])
    resolve_schedule_a_result(NormalizedExtractionResult(provider='test',fields=[field]))
    assert field.decision=='AUTOMATIC'


def test_an_actual_second_covered_total_still_requires_review():
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='578',candidate_values=['578','600'],page=1,
        source_text='Persons covered 578\nPersons covered 600')
    resolve_schedule_a_result(NormalizedExtractionResult(provider='test',fields=[field]))
    assert field.decision=='REVIEW_REQUIRED'


def test_equivalent_current_indicator_needs_no_source_approval_or_write():
    field=ExtractedField(filing_id='test',source_field_name='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',
        mapped_label='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',normalized_field_name='fail provide info',
        mapped_rule_key='schedule_a_part_iv_11_insurance_company_failed_to_provide_information',xml_tag='InsFailProvideInfoInd',
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='No',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld.',
        validation_results=[])
    service=object.__new__(FTWilliamsReviewService)
    rows=service._comparison_fields([field],{}, {'InsFailProvideInfoInd':'2'})
    assert rows[0].decision.value=='NO_CHANGE'
    assert rows[0].validation_blocking is False
    assert rows[0].update_included is False


def test_zero_padded_source_code_is_preserved_and_blank_defaults_to_three():
    rows=default_blank_organization_codes([ScheduleABrokerRow(name='Example',organization_code='03'),ScheduleABrokerRow(name='Other')])
    assert [row.organization_code for row in rows]==['03','3']


@pytest.mark.parametrize('source,expected', [('9288269.6434','9288269.64'),('793442.46664','793442.47'),
    ('12.345','12.35'),('-12.345','-12.35'),('($1,234.565)','-1234.57'),('0','0.00')])
def test_money_source_rounds_to_cents_without_changing_extracted_value(source,expected):
    from app.services.schedule_a_scalar_context import normalize_money_proposal
    field=ExtractedField(filing_id='test',source_field_name='Claims',normalized_field_name='claims',
        xml_tag='ClaimsAmt',value=source,proposed_value=source)
    normalize_money_proposal(field)
    assert field.value==source
    has_precision = '.' in source and len(source.split('.')[-1].rstrip(')')) > 2
    assert field.proposed_value == (expected if has_precision else source)


@pytest.mark.parametrize('value', ['NaN','Infinity','1e6','total 123.456','1,23.456','(-12.345)'])
def test_invalid_money_is_not_silently_rounded(value):
    from app.services.schedule_a_scalar_context import money_proposal
    assert money_proposal(value) is None


def test_human_money_edit_is_never_rounded_automatically():
    from app.services.schedule_a_scalar_context import normalize_money_proposal
    field=ExtractedField(filing_id='test',source_field_name='Claims',normalized_field_name='claims',
        xml_tag='ClaimsAmt',value='12.345',proposed_value='99.123',status=ExtractedFieldStatus.EDITED)
    normalize_money_proposal(field)
    assert field.proposed_value=='99.123'


def test_stored_headcount_recheck_preserves_unrelated_policy_group_conflict():
    from app.services.stored_scalar_review import recheck_scalar
    native=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='1581',page=1,
        source_text='Employee & Dependents 1581')
    field=ExtractedField(filing_id='test',source_field_name=native.field_name,normalized_field_name='persons covered',
        value='1581',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[{'validator':'persons_covered_semantics','status':'ERROR','reason':'Old employee check'},
            {'validator':'policy_group_isolation','status':'ERROR','reason':'Multiple source contracts'}])
    after=recheck_scalar(field,native)
    assert after.status==ExtractedFieldStatus.LOW_CONFIDENCE
    assert after.proposed_value==''
    assert any(v.validator=='policy_group_isolation' and v.status=='ERROR' for v in after.validation_results)


def test_accepted_premium_derives_zero_without_claiming_page_evidence():
    from app.services.schedule_a_classification import apply_schedule_a_classification
    premium=ExtractedField(filing_id='test',source_field_name='10a. Premiums',normalized_field_name='premiums',
        mapped_rule_key='schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier',
        form_type=FormType.SCHEDULE_A,value='1500',proposed_value='1500',status=ExtractedFieldStatus.MATCHED)
    zero=ExtractedField(filing_id='test',source_field_name='9b(3). Incurred claims',normalized_field_name='claims',
        mapped_rule_key='schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2',form_type=FormType.SCHEDULE_A)
    apply_schedule_a_classification([premium,zero])
    assert zero.status==ExtractedFieldStatus.MATCHED
    assert zero.proposed_value=='0'
    assert zero.page is None and not zero.source_text


def test_classification_preserves_ignored_zero_target():
    from app.services.schedule_a_classification import apply_schedule_a_classification
    # A normal ignored target also must never be converted into a sendable zero.
    target=ExtractedField(filing_id='test',source_field_name='9b(3). Claims',normalized_field_name='claims',
        mapped_rule_key='schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2',form_type=FormType.SCHEDULE_A,
        status=ExtractedFieldStatus.IGNORED,value='123',proposed_value='123')
    apply_schedule_a_classification([target])
    assert target.status==ExtractedFieldStatus.IGNORED and target.proposed_value=='123'


def test_unknown_classification_does_not_manufacture_zero_payments():
    from app.services.schedule_a_classification import apply_schedule_a_classification
    target=ExtractedField(filing_id='test',source_field_name='9b(3). Claims',normalized_field_name='claims',
        mapped_rule_key='schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2',form_type=FormType.SCHEDULE_A,
        status=ExtractedFieldStatus.MISSING)
    apply_schedule_a_classification([target])
    assert target.proposed_value=='' and target.status==ExtractedFieldStatus.MISSING


@pytest.mark.parametrize('quote,decision', [
    ('Certification of accuracy. Form 5500 Schedule A Information', 'AUTOMATIC'),
    ('11. Did the carrier fail to provide information? Yes', 'REVIEW_REQUIRED')])
def test_question_heading_without_an_answer_is_not_a_boolean_contradiction(quote,decision):
    field=NormalizedExtractionField(field_name='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',
        value='No',page=1,source_text=quote)
    resolve_schedule_a_result(NormalizedExtractionResult(provider='test',fields=[field]))
    assert field.decision==decision


def test_legacy_workbook_enrollment_excerpt_can_recheck_its_semantics_without_a_pdf_trace():
    import asyncio
    from app.models import Filing
    from app.repositories import MemoryRepository
    from app.services.stored_scalar_review import recheck_stored_scalars
    async def run():
        repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='enrollment.xlsx',content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            file_size=100,s3_key='retained',package_documents=[{'document_type':'SCHEDULE_A','file_name':'enrollment.xlsx','source_sha256':'a'*64}]))
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='1e. Persons Covered (End of Policy Year)',
            normalized_field_name='persons covered',value='1581',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
            source_text='LAST MONTH OF PERIOD ENROLLMENT\nEmployees 718 0 0\nEmployee & Dependents 1581 0 0',page=1,
            validation_results=[{'validator':'persons_covered_semantics','status':'ERROR','reason':'Old enrollment interpretation'}])])
        _,after=await recheck_stored_scalars(repo,filing,fields)
        assert after[0].status==ExtractedFieldStatus.MATCHED and after[0].proposed_value=='1581'
        assert len(repo.audit)==1
    asyncio.run(run())


def test_legacy_alias_money_mapping_is_rechecked_and_rounded():
    from app.services.stored_scalar_review import recheck_scalar
    from app.services.schedule_a_scalar_context import normalize_money_proposal
    field=ExtractedField(filing_id='test',source_field_name='9b(4). Claims Charged',normalized_field_name='claims charged',
        mapped_rule_key='schedule_a_part_iii_9b_4_claims_charged',xml_tag='field_9b_4_claims_charged',
        form_type=FormType.SCHEDULE_A,value='9288269.6434',proposed_value='9288269.6434',status=ExtractedFieldStatus.LOW_CONFIDENCE,
        validation_results=[{'validator':'currency','status':'ERROR','reason':'Legacy precision check'}])
    after=recheck_scalar(field)
    normalize_money_proposal(after)
    assert after.status==ExtractedFieldStatus.MATCHED
    assert after.proposed_value=='9288269.64' and after.value=='9288269.6434'
