"""Customer-approved Q11 exception, exercised through the real review/wire boundaries."""
import unittest
from app.models import ExtractedField, FormType, ExtractedFieldStatus
from app.services.xml_builder import update_values_for_form
from app.services.mapping import map_extraction_to_rules
import test_ftw_update_preservation_integration as integration

KEY='schedule_a_part_iii_11_did_the_insurance_company_fail_to_provide_any_information_necessary_to_complete_schedule_a'

class Question11Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):await integration.UpdatePreservationIntegrationTests.asyncSetUp(self)
    async def asyncTearDown(self):await integration.UpdatePreservationIntegrationTests.asyncTearDown(self)

    async def test_explicit_yes_is_preserved_but_no_is_automatically_proposed_against_current_yes(self):
        source=ExtractedField(filing_id=self.filing.id,source_field_name='11. Did the insurance company fail to provide any information necessary to complete Schedule A?',
            normalized_field_name='question 11',mapped_rule_key=KEY,value='Yes',proposed_value='',form_type=FormType.SCHEDULE_A,
            status=ExtractedFieldStatus.LOW_CONFIDENCE,validation_results=[{'validator':'business_rule_confirmation','status':'ERROR','reason':'Old default confirmation'}])
        field=(await self.repo.add_fields([source]))[0]
        self.vendor.schedules['2']['InsFailProvideInfoInd']='1'
        review=await self.service.prepare_review(self.filing.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==field.id)
        self.assertEqual(row.extracted_value,'Yes')
        self.assertEqual(row.proposed_value,'No')
        self.assertEqual(row.decision,'WILL_UPDATE')
        self.assertFalse(row.validation_blocking)
        stored=next(f for f in await self.repo.list_fields(self.filing.id) if f.id==field.id)
        self.assertEqual(stored.value,'Yes')
        self.assertEqual(update_values_for_form([stored],FormType.SCHEDULE_A)['InsFailProvideInfoInd'],'2')

    async def test_matching_numeric_no_is_a_noop(self):
        field=(await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,source_field_name='Question 11',
            normalized_field_name='question11',mapped_rule_key=KEY,value='Yes',proposed_value='Yes',form_type=FormType.SCHEDULE_A)]))[0]
        self.vendor.schedules['2']['InsFailProvideInfoInd']='2'
        review=await self.service.prepare_review(self.filing.id,send_queries=True)
        row=next(r for r in review.fields if r.field_id==field.id)
        self.assertEqual(row.decision,'NO_CHANGE');self.assertFalse(row.update_included)

    async def test_no_is_written_as_two_read_back_and_not_sent_again(self):
        field=(await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,source_field_name='Question 11',
            normalized_field_name='question11',mapped_rule_key=KEY,value='Yes',proposed_value='Yes',form_type=FormType.SCHEDULE_A)]))[0]
        self.vendor.schedules['2']['InsFailProvideInfoInd']='1'
        result=await self.service.approve_and_update(self.filing.id,send_to_ftw=True)
        self.assertEqual(result.status,'UPDATE_SENT',result.error_message)
        self.assertEqual(self.vendor.schedules['2']['InsFailProvideInfoInd'],'2')
        sent=len(self.vendor.sent)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        row=next(r for r in refreshed.fields if r.field_id==field.id)
        self.assertEqual(row.decision,'NO_CHANGE');self.assertFalse(row.update_included)
        self.assertEqual(len(self.vendor.sent),sent)

    async def test_old_keep_current_yes_does_not_veto_the_new_explicit_policy(self):
        field=(await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,source_field_name='Question 11',
            normalized_field_name='question11',mapped_rule_key=KEY,value='Yes',proposed_value='Yes',form_type=FormType.SCHEDULE_A)]))[0]
        self.vendor.schedules['2']['InsFailProvideInfoInd']='1'
        review=await self.service.prepare_review(self.filing.id,send_queries=True)
        context=self.service.current_preservation_context(self.filing,field,review,'1')
        await self.repo.update_field(self.filing.id,field.id,'Yes',keep_current_context=context)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        row=next(r for r in refreshed.fields if r.field_id==field.id)
        self.assertEqual(row.decision,'WILL_UPDATE');self.assertEqual(row.proposed_value,'No')
        saved=next(f for f in await self.repo.list_fields(self.filing.id) if f.id==field.id)
        self.assertEqual(saved.keep_current_context,context)
        self.assertEqual(saved.proposed_value,'No')

    async def test_previous_completion_does_not_skip_a_new_automatic_no_update(self):
        from datetime import datetime
        from app.config import Settings
        from app.services.ftwilliams_automation import FTWAutomationService
        from app.models import FTWilliamsQueryResponse,FTWilliamsStatusItem
        original_query=self.vendor.run_query
        async def vendor_query(payload):
            if payload.operation=='edit_checks_5500':
                return FTWilliamsQueryResponse(operation=payload.operation,configured=True,sent=True,success=True,
                    request_xml='<query />',raw_response='<ftwLinkResponse><Status><ErrorCode>0</ErrorCode></Status></ftwLinkResponse>',
                    statuses=[FTWilliamsStatusItem(type='5500',error_code='0')])
            return await original_query(payload)
        self.vendor.run_query=vendor_query
        await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,source_field_name='Question 11',
            normalized_field_name='question11',mapped_rule_key=KEY,value='Yes',proposed_value='Yes',form_type=FormType.SCHEDULE_A)])
        self.vendor.schedules['2']['InsFailProvideInfoInd']='1'
        review=await self.service.prepare_review(self.filing.id,send_queries=True)
        await self.repo.update_filing(self.filing.id,{'automation_status':'COMPLETED','automation_completed_at':datetime.utcnow()})
        settings=Settings(_env_file=None,ftw_automation_enabled=True,ftw_automation_auto_send_enabled=True,
            ftwlink_schedule_a_updates_enabled=True,ftwlink_schedule_a_single_record_only=False,
            ftw_auto_edit_checks_enabled=False,ftw_pdf_audit_enabled=False,
            ftw_automation_allowed_targets_json='[{"ftw_customer_id":"11","ftw_plan_id":"22","year":"2025"}]')
        decision=await FTWAutomationService(repo=self.repo,review_service=self.service,settings=settings).run(self.filing.id,review=review)
        self.assertEqual(self.vendor.schedules['2']['InsFailProvideInfoInd'],'2',str(decision))
        self.assertEqual(self.vendor.schedules['2']['InsPrsnCoveredEoyCnt'],'10','Ordinary conflicts still require review.')
        self.assertEqual(next(f for f in await self.repo.list_fields(self.filing.id) if f.mapped_rule_key==KEY).value,'Yes')
        sent=len(self.vendor.sent)
        await FTWAutomationService(repo=self.repo,review_service=self.service,settings=settings).run(self.filing.id)
        self.assertEqual(len(self.vendor.sent),sent,'An already applied automatic No must not be sent again.')

def test_missing_published_question_11_has_an_automatic_proposal_without_inventing_extraction():
    result=map_extraction_to_rules('test',[],form_type=FormType.SCHEDULE_A)
    field=next(f for f in result['fields'] if f.mapped_rule_key==KEY)
    assert field.value==''
    assert field.proposed_value=='No'
