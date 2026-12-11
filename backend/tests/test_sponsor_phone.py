import unittest
from app.api.filings import update_field
from app.models import ExtractedField,FormType,FTWilliamsSendUpdateRequest,FieldEditRequest
from app.services.ftwilliams_contract import normalize_ftw_update_value,FTWPayloadValidationError
from app.services.ftwilliams_tags import values_meaningfully_different
import test_ftw_update_preservation_integration as integration


class SponsorPhoneTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=integration.UpdatePreservationIntegrationTests.asyncSetUp
    asyncTearDown=integration.UpdatePreservationIntegrationTests.asyncTearDown

    async def test_phone_choice_is_sent_verified_and_shared_with_sibling(self):
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        await self.repo.update_filing(self.filing.id,{'workspace_id':'w','dashboard_client_group_key':'c'})
        self.vendor.parent['SDPhoneNum']='202-555-0100'
        field=(await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,
            source_field_name='1h. Plan Sponsor Phone Number',normalized_field_name='phone',
            mapped_rule_key='form_5500_part_i_1h_plan_sponsor_phone_number',
            form_type=FormType.FORM_5500,source_document_type='PLAN_WORKSHEET',
            value='+1 (202) 555-0147',proposed_value='+1 (202) 555-0147')]))[0]
        review=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(r for r in review.fields if r.field_id==field.id).decision,'CONFLICT')
        await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value=field.value))
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[field.id],include_broker_updates=False))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertEqual(self.vendor.parent['SDPhoneNum'],'2025550147')
        raw=field.model_copy(deep=True,update={'status':'MATCHED'})
        sibling=(await self.repo.get_filing(self.filing.id)).model_copy(deep=True,update={'id':'another'})
        selected=await SharedWorksheetDecisions(self.repo).apply(sibling,[raw],
            {'ftw_customer_id':'11','ftw_plan_id':'22','year':'2025'},self.vendor.parent,{},current_complete=True)
        self.assertIsNotNone(selected[0].shared_decision_id)
        self.assertFalse(values_meaningfully_different('202-555-0147','+1 (202) 555-0147',tag='SDPhoneNum'))

    async def test_unsupported_phone_values_cannot_be_guessed(self):
        for value in ['202555014','202555014700','202-555-0147 ext 1','CALL OFFICE']:
            with self.assertRaises(FTWPayloadValidationError):
                normalize_ftw_update_value(FormType.FORM_5500,'SDPhoneNum',value)
