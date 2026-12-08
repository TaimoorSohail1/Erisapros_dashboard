"""A rating classification cannot replace an extracted amount with zero."""
from copy import deepcopy
import pytest
from app.models import ExtractedField, ExtractedFieldStatus, FormType, DocumentType, ScheduleAContractType, ExtractionValidationResult
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.ftwilliams_tags import resolve_ftw_current_tag
import unittest
from app.models import FTWilliamsSendUpdateRequest
import test_ftw_update_preservation_integration as integration
from app.services.schedule_a_classification import apply_schedule_a_classification

CASES=[('schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier','experience-rated'),
       ('schedule_a_part_iii_9a_4_earned_1_2_3','nonexperience-rated'),
       ('schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2','nonexperience-rated'),
       ('schedule_a_part_iii_9c_1_h_total_retention','nonexperience-rated')]

def legacy(key=CASES[0][0],rating=CASES[0][1]):
    return ExtractedField(id='source-amount',filing_id='example',source_field_name='Amount',
        normalized_field_name=key,mapped_rule_key=key,mapped_label=key,
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,
        value='100.49',proposed_value='0',page=1,source_text='Amount reported: $100.49',
        confidence=.5,status=ExtractedFieldStatus.MATCHED,
        status_reason=f'Automatically derived as zero for a {rating} Schedule A using accepted classification evidence.')


@pytest.mark.parametrize('key,rating',CASES)
def test_new_classification_does_not_zero_a_literal_or_rewrite_its_provenance(key,rating):
    field=legacy(key,rating)
    field.proposed_value=field.value
    field.status_reason='Mapped from original extraction.'
    before=field.model_dump(mode='json')
    signal=('EXPLICIT_EXPERIENCE_RATED' if rating=='experience-rated' else 'EXPLICIT_NONEXPERIENCE_RATED')
    apply_schedule_a_classification([field],[signal])
    assert field.model_dump(mode='json')==before


@pytest.mark.parametrize('ownership',['reason','validation'])
def test_reclassification_preserves_legacy_client_approved_zero(ownership):
    field=legacy()
    if ownership=='reason':field.status_reason+=' Client-approved zero.'
    else:field.validation_results=[ExtractionValidationResult(validator='amount',status='PASS',reason='The client approved this value.')]
    before=field.model_dump(mode='json')
    apply_schedule_a_classification([field],['EXPLICIT_EXPERIENCE_RATED'])
    assert field.model_dump(mode='json')==before

@pytest.mark.parametrize('key,rating',CASES)
def test_real_comparison_uses_the_amount_not_a_classification_zero(key,rating):
    field=legacy(key,rating);service=FTWilliamsReviewService();tag=resolve_ftw_current_tag(field)
    updates=service._safe_update_fields([field],FormType.SCHEDULE_A,{tag:'100'})
    comparison=service._comparison_fields([field],{},{tag:'100'},update_fields=updates)[0]
    assert comparison.decision=='NO_CHANGE'
    assert not comparison.changed and not comparison.update_included
    assert field.value=='100.49' and field.proposed_value=='100.49'
    assert any('classification' in warning.lower() for warning in field.processing_warnings)

@pytest.mark.parametrize('preserve',['explicit_zero','edited','ignored','keep_current','manual_reason','calculated_total','nonclassification'])
def test_real_zeros_reviewers_and_other_derivations_are_preserved(preserve):
    field=legacy();service=FTWilliamsReviewService()
    if preserve=='explicit_zero':field.value='0'
    elif preserve=='edited':field.status=ExtractedFieldStatus.EDITED
    elif preserve=='ignored':field.status=ExtractedFieldStatus.IGNORED
    elif preserve=='keep_current':field.keep_current_context='reviewed'
    elif preserve=='manual_reason':field.status_reason+=' Client-approved zero.'
    elif preserve=='calculated_total':field.status_reason='Automatically derived from the printed component sum.'
    else:field.status_reason='Source-corrected amount.'
    before=field.model_dump(mode='json')
    service._comparison_fields([field],{},{resolve_ftw_current_tag(field):'100'})
    assert field.proposed_value=='0'
    assert field.value==before['value']


@pytest.mark.parametrize('key,rating',CASES)
def test_comparison_and_xml_share_rating_applicability_after_restoring_source(key,rating):
    field=legacy(key,rating);service=FTWilliamsReviewService();tag=resolve_ftw_current_tag(field)
    inactive=(ScheduleAContractType.EXPERIENCE_RATED if rating=='experience-rated'
              else ScheduleAContractType.NONEXPERIENCE_RATED)
    row=service._comparison_fields([field],{},{tag:'500'},schedule_a_contract_type=inactive)[0]
    assert row.decision=='NO_CHANGE' and not row.update_included and not row.validation_blocking
    active=(ScheduleAContractType.NONEXPERIENCE_RATED if inactive==ScheduleAContractType.EXPERIENCE_RATED
            else ScheduleAContractType.EXPERIENCE_RATED)
    row=service._comparison_fields([field],{},{tag:'500'},schedule_a_contract_type=active)[0]
    assert row.decision=='CONFLICT'


class ClassificationZeroSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await integration.UpdatePreservationIntegrationTests.asyncSetUp(self)

    async def asyncTearDown(self):
        await integration.UpdatePreservationIntegrationTests.asyncTearDown(self)

    async def test_prepare_send_and_refresh_never_replace_the_reported_amount_with_zero(self):
        key=CASES[0][0]
        premium=self.fields[key]
        premium.proposed_value='0'
        premium.status=ExtractedFieldStatus.MATCHED
        premium.status_reason=legacy().status_reason
        premium.page=1
        premium.source_text='Line 10a total premiums: 100.49'
        await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
        self.vendor.schedules['2']['WlfrTotChargesPaidAmt']='100'
        self.vendor.schedules['2']['InsPrsnCoveredEoyCnt']=''
        sibling=deepcopy(self.vendor.schedules['1'])
        prepared=await self.service.prepare_review(self.filing.id,send_queries=True)
        comparison=next(f for f in prepared.fields if f.field_id==premium.id)
        self.assertEqual(comparison.decision,'NO_CHANGE')
        persons=self.fields['schedule_a_part_i_1e_persons_covered_end_of_policy_year']
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[persons.id],include_broker_updates=False))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertEqual(self.vendor.schedules['2']['WlfrTotChargesPaidAmt'],'100')
        self.assertEqual(self.vendor.schedules['1'],sibling)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==premium.id).decision,'NO_CHANGE')
        stored=next(f for f in await self.repo.list_fields(self.filing.id) if f.id==premium.id)
        self.assertEqual(stored.value,'100.49')
