"""Schedule A Question 11 must not change Form 5500 participant selection."""
import pytest
import unittest
from copy import deepcopy
from app.models import ExtractedField, ExtractedFieldStatus, ExtractionValidationResult, FormType
from app.models import FTWilliamsSendUpdateRequest
from app.services.field_rules import DEFAULT_FIELD_RULES
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.single_value_policy import scalar_issues
import test_ftw_update_preservation_integration as integration

PARTICIPANTS='form_5500_part_ii_11_total_participants_at_beginning_of_year'
QUESTION_11='schedule_a_part_iii_11_did_the_insurance_company_fail_to_provide_any_information_necessary_to_complete_schedule_a'
LEGACY_QUESTION_11='schedule_a_part_i_11_insurance_company_fail_to_provide_info'
WARNING='Multiple source candidates disagree for this field.'

def selected(key=PARTICIPANTS):
    return ExtractedField(filing_id='local-policy-test',source_field_name='Selected value',
        normalized_field_name=key,mapped_rule_key=key,
        form_type=FormType.FORM_5500 if key.startswith('form_5500_') else FormType.SCHEDULE_A,
        value='128',proposed_value='',confidence=.5,status=ExtractedFieldStatus.LOW_CONFIDENCE,
        status_reason='Extraction requires review; automatic proposal withheld.',
        validation_results=[ExtractionValidationResult(validator='candidate_conflict',status='ERROR',reason=WARNING)])

@pytest.mark.parametrize('current,expected',[('', 'WILL_UPDATE'),('128','NO_CHANGE'),('130','CONFLICT')])
def test_form_5500_line_11_uses_ordinary_comparison_despite_source_warnings(current,expected):
    field=selected();service=FTWilliamsReviewService();values={'TotPartcpBoyCnt':current}
    safe=service._safe_update_fields([field],FormType.FORM_5500,values)
    result=service._comparison_fields([field],values,{},update_fields=safe)[0]
    assert result.decision==expected
    assert not result.validation_blocking
    assert field.proposed_value=='128' and field.value=='128'
    assert WARNING in result.processing_warnings

@pytest.mark.parametrize('key',[QUESTION_11,LEGACY_QUESTION_11])
def test_actual_schedule_a_question_11_uses_customer_no_policy_without_discarding_source_warning(key):
    field=selected(key)
    assert scalar_issues(field)[0]==[]
    assert WARNING in scalar_issues(field)[1]
    assert field.proposed_value==''

def test_unreadable_blank_participant_extraction_preserves_current_without_review():
    field=selected();field.value=''
    field.status_reason='Worksheet participant count is present but unreadable; review required.'
    field.validation_results=[ExtractionValidationResult(validator='worksheet_participant_source_missing',
        status='ERROR',reason='The worksheet count label is present but its value could not be read.')]
    result=FTWilliamsReviewService()._comparison_fields([field],{'TotPartcpBoyCnt':'121'},{})[0]
    assert result.decision=='KEEP_CURRENT'
    assert result.proposed_value=='121' and not result.update_included and not result.validation_blocking
    assert field.value==field.proposed_value==''

def test_all_other_published_field_keys_accept_selected_candidates_as_warnings():
    for rule in DEFAULT_FIELD_RULES:
        if rule.key in {QUESTION_11,LEGACY_QUESTION_11}:continue
        blockers,warnings=scalar_issues(selected(rule.key))
        assert not blockers,rule.key
        assert WARNING in warnings,rule.key

class ParticipantSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await integration.UpdatePreservationIntegrationTests.asyncSetUp(self)

    async def asyncTearDown(self):
        await integration.UpdatePreservationIntegrationTests.asyncTearDown(self)

    async def test_participant_warning_survives_real_send_readback_and_matching_refresh(self):
        field=selected();field.filing_id=self.filing.id
        field=(await self.repo.add_fields([field]))[0]
        schedules=deepcopy(self.vendor.schedules)
        prepared=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in prepared.fields if f.field_id==field.id).decision,'WILL_UPDATE')
        sent=await self.service.send_approved_update(self.filing.id,FTWilliamsSendUpdateRequest(
            selected_field_ids=[field.id],include_broker_updates=False))
        self.assertTrue(sent.update_verification_success,sent.error_message)
        self.assertEqual(self.vendor.parent['TotPartcpBoyCnt'],'128')
        self.assertEqual(self.vendor.schedules,schedules)
        count=len(self.vendor.sent)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,'NO_CHANGE')
        self.assertEqual(len(self.vendor.sent),count)
