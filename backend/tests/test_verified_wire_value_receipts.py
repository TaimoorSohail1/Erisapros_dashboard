"""A verified authorized wire representation must not become a source conflict."""
import unittest
from copy import deepcopy

from app.models import FTWFieldDecision, FTWilliamsSendUpdateRequest, ExtractedField, FormType, DocumentType
import test_ftw_update_preservation_integration as integration


class VerifiedWireValueReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await integration.UpdatePreservationIntegrationTests.asyncSetUp(self)

    async def asyncTearDown(self):
        await integration.UpdatePreservationIntegrationTests.asyncTearDown(self)

    async def shortened_carrier_send(self):
        original='Example Life Insurance Company A Member Of The Example Insurance Group Holdings'
        field=self.fields['schedule_a_part_i_1a_name_of_insurance_company']
        field.value=field.proposed_value=original
        await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
        self.vendor.schedules['2']['InsCarrierName']=''
        await self.service.prepare_review(self.filing.id,send_queries=True)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[field.id],include_broker_updates=False))
        return field,original,result

    async def test_authorized_carrier_shortening_verifies_and_stays_matching(self):
        sibling=deepcopy(self.vendor.schedules['1'])
        field,original,result=await self.shortened_carrier_send()
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertEqual(result.update_attempted_count,1)
        self.assertEqual(result.update_confirmed_count,1)
        sent=next(r for r in result.update_results if r['tag']=='InsCarrierName')
        self.assertEqual(sent['sent_value'],original.upper()[:70])
        self.assertEqual(sent['source_value'],original)
        self.assertEqual(sent['returned_value'],original.upper()[:70])
        self.assertIsNotNone(result.update_receipt)
        self.assertEqual(self.vendor.schedules['1'],sibling)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        carrier=next(f for f in refreshed.fields if f.field_id==field.id)
        self.assertEqual(carrier.decision,FTWFieldDecision.NO_CHANGE)
        self.assertFalse(carrier.changed)
        saved=next(f for f in await self.repo.list_fields(self.filing.id) if f.id==field.id)
        self.assertEqual(saved.value,original)
        self.assertEqual(saved.proposed_value,original)
        self.assertEqual(refreshed.update_confirmed_count,1)
        count=len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[field.id],include_broker_updates=False))
        self.assertEqual(len(self.vendor.sent),count)
        # A different source beyond the destination limit is still a real
        # conflict; the first-N rule cannot authorize an unrelated later edit.
        field.value=field.proposed_value=original+' CHANGED'
        await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
        changed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in changed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.CONFLICT)

    async def test_legacy_false_failure_recovers_from_literal_proof_without_resending(self):
        field,original,result=await self.shortened_carrier_send()
        legacy=result.model_copy(deep=True)
        legacy.update_results[0].pop('source_value')
        legacy.update_results[0].pop('wire_target')
        legacy.update_results[0].pop('wire_source_context_sha256')
        legacy.update_verification_request_xml='<query><FTWCustomerID>11</FTWCustomerID><FTWPlanID>22</FTWPlanID><Year>2025</Year></query>'
        legacy.update_results[0]['sent_value']=original
        legacy.update_results[0]['status']='NEEDS_CORRECTION'
        legacy.update_confirmed_count=0
        legacy.update_remaining_count=1
        legacy.update_receipt=None
        await self.repo.upsert_ftwilliams_review(legacy)
        count=len(self.vendor.sent)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(refreshed.update_confirmed_count,1)
        self.assertEqual(refreshed.update_remaining_count,0)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.NO_CHANGE)
        self.assertEqual(refreshed.update_results[0]['sent_value'],original.upper()[:70])
        self.assertEqual(len(self.vendor.sent),count)

    async def test_changed_vendor_value_cannot_borrow_an_old_shortening_receipt(self):
        field,_,_=await self.shortened_carrier_send()
        self.vendor.schedules['2']['InsCarrierName']='A DIFFERENT INSURANCE COMPANY'
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.CONFLICT)
        self.assertEqual(refreshed.update_confirmed_count,0)

    async def test_missing_literal_proof_does_not_clear_a_truncated_name_conflict(self):
        field,_,result=await self.shortened_carrier_send()
        result.update_readback_observations=[]
        await self.repo.upsert_ftwilliams_review(result)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.CONFLICT)

    async def test_changed_source_bytes_do_not_borrow_old_proof_on_repeated_refresh(self):
        field,_,_=await self.shortened_carrier_send()
        await self.repo.update_filing(self.filing.id,{'s3_key':'different-source-version'})
        for _ in range(2):
            refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
            self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,
                             FTWFieldDecision.CONFLICT)

    async def test_proof_from_another_plan_cannot_authorize_shortened_equivalence(self):
        field,_,result=await self.shortened_carrier_send()
        result.update_results[0]['wire_target']['ftw_plan_id']='999'
        await self.repo.upsert_ftwilliams_review(result)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.CONFLICT)

    async def test_same_wire_rule_applies_to_form_5500_sponsor_names(self):
        original='EXAMPLE PLAN SPONSOR ORGANIZATION WITH A LONG VERIFIED NAME AND ADDITIONAL WORDS'
        field=(await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,
            source_field_name='Sponsor',normalized_field_name='Sponsor',
            mapped_rule_key='form_5500_part_i_1d_plan_sponsor_name',
            value=original,proposed_value=original,form_type=FormType.FORM_5500,
            source_document_type=DocumentType.PLAN_WORKSHEET)]))[0]
        await self.service.prepare_review(self.filing.id,send_queries=True)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[field.id],include_broker_updates=False))
        self.assertEqual(result.update_confirmed_count,1)
        self.assertIsNotNone(result.update_receipt)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(next(f for f in refreshed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.NO_CHANGE)

    async def test_compound_address_receipt_stays_verified_after_refresh(self):
        original='123 MAIN STREET, BOSTON, MA 02110'
        field=(await self.repo.add_fields([ExtractedField(filing_id=self.filing.id,
            source_field_name='Address',normalized_field_name='Address',
            mapped_rule_key='form_5500_part_i_1f_plan_sponsor_address',
            value=original,proposed_value=original,form_type=FormType.FORM_5500,
            source_document_type=DocumentType.PLAN_WORKSHEET)]))[0]
        await self.service.prepare_review(self.filing.id,send_queries=True)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[field.id],include_broker_updates=False))
        self.assertEqual(result.update_confirmed_count,1)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(refreshed.update_confirmed_count,1)
        self.assertEqual(refreshed.update_results[0]['status'],'VERIFIED')
        self.assertEqual(result.update_results[0]['sent_value'],self.vendor.parent['SDAddressLine1'])
        self.vendor.parent['SDCity']='NEW CITY'
        changed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(changed.update_confirmed_count,0)
        self.assertEqual(next(f for f in changed.fields if f.field_id==field.id).decision,
                         FTWFieldDecision.WILL_UPDATE)
