from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.repositories as repositories
from app.models import FTWilliamsReview, FTWilliamsQueryResponse, FTWilliamsStatusItem, FTWilliamsUpdateReceipt
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.ftwilliams import FTWilliamsService


class VerifiedEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        repositories._repository = repositories.MemoryRepository()
        self.service = FTWilliamsReviewService(FTWilliamsService())

    async def asyncTearDown(self):
        repositories._repository = None

    async def test_actual_rounded_saved_value_survives_readback(self):
        review = FTWilliamsReview(filing_id='filing', ftw_customer_id='customer', ftw_plan_id='plan',
            year='2025', ftw_seq_no='2', schedule_a_records=[{'ftw_seq_no':'2'}],
            update_xml_schedule_a='<ftwLink><DataBatch><DOLScheduleAData><InsContractNum>000123</InsContractNum><WlfrTotChargesPaidAmt>100.49</WlfrTotChargesPaidAmt></DOLScheduleAData></DataBatch></ftwLink>')
        self.service._query_schedule_a_readback = AsyncMock(return_value=([
            FTWilliamsStatusItem(type='ScheduleA', error_code='0', ftw_seq_no='2',
                query_results={'InsContractNum':'000123','WlfrTotChargesPaidAmt':'100'})], ['request'], ['response'], None))
        result = await self.service._verify_update_readback(review)
        self.assertTrue(result['success'])
        self.assertEqual(result['observations'][0]['values']['WlfrTotChargesPaidAmt'], '100')
        review.update_readback_observations = result['observations']
        self.assertEqual(self.service.literal_readback_value(review, {'form_type':'SCHEDULE_A','tag':'WlfrTotChargesPaidAmt'}), '100')
        self.assertIsNone(self.service.literal_readback_value(review, {'form_type':'SCHEDULE_A','tag':'MissingTag'}))

    async def test_same_tag_in_other_record_or_parent_cannot_supply_saved_value(self):
        review = FTWilliamsReview(filing_id='filing', ftw_seq_no='2', update_readback_observations=[
            {'form_type':'FORM_5500','values':{'Name':'parent'}},
            {'form_type':'SCHEDULE_A','expected_sequence':'1','values':{'Name':'sibling'}},
            {'form_type':'SCHEDULE_A','expected_sequence':'2','values':{'Name':''}}])
        self.assertEqual(self.service.literal_readback_value(review, {'form_type':'SCHEDULE_A','tag':'Name'}), '')
        self.assertEqual(self.service.literal_readback_value(review, {'form_type':'FORM_5500','tag':'Name'}), 'parent')

    async def test_dispatch_intent_contains_actual_selected_xml_without_credential(self):
        repo = repositories.get_repository()
        async def send(operation, xml):
            audit = (await repo.list_audit_logs('filing'))[-1]
            self.assertEqual(audit.event, 'FTWILLIAMS_DISPATCH_INTENT')
            self.assertNotIn('private-test-key', str(audit.details))
            self.assertIn('<InsContractNum>000123</InsContractNum>', audit.details['xml'])
            return FTWilliamsQueryResponse(operation=operation, configured=True, sent=True,
                request_xml='<masked-request />', success=True, http_status=200,
                raw_response='<ftwLinkResponse><Status ErrorCode="0" /></ftwLinkResponse>')
        self.service.ftwilliams.send_xml = send
        review = FTWilliamsReview(filing_id='filing', ftw_customer_id='customer', ftw_plan_id='plan', year='2025', ftw_seq_no='2',
            update_xml_schedule_a='<ftwLink><KeyID>private-test-key</KeyID><DataBatch><DOLScheduleAData><InsContractNum>000123</InsContractNum></DOLScheduleAData></DataBatch></ftwLink>')
        responses = await self.service._send_update_payload(review)
        self.assertEqual(len(responses), 1)

    async def test_completed_summary_uses_verified_outcome_not_remaining_changes(self):
        review = FTWilliamsReview(filing_id='filing', status='UPDATE_SENT',
            update_verification_attempted=True, update_verification_success=True, update_confirmed_count=5, update_remaining_count=0,
            update_receipt=FTWilliamsUpdateReceipt(receipt_id='receipt', action='SCHEDULE_A_UPDATED',
                verified_at='2026-10-24T00:00:00', year='2025', ftw_seq_no='2'))
        summary = self.service.verified_outcome_summary(review)
        self.assertEqual(summary['verified_update_count'], 5)
        review.update_verification_success = False
        self.assertIsNone(self.service.verified_outcome_summary(review)['verified_update_count'])

    async def test_created_record_literal_value_uses_assigned_sequence(self):
        review = FTWilliamsReview(filing_id='filing',ftw_seq_no='3',update_readback_observations=[
            {'form_type':'SCHEDULE_A','expected_sequence':'2','actual_sequence':'2','values':{'Premium':'148982'}},
            {'form_type':'SCHEDULE_A','expected_sequence':None,'actual_sequence':'3','values':{'Premium':'577'}}])
        self.assertEqual(self.service.literal_readback_value(review,{'form_type':'SCHEDULE_A','tag':'Premium'}),'577')
        for observations in [
            [review.update_readback_observations[1]]*2,
            [{'form_type':'SCHEDULE_A','expected_sequence':'2','actual_sequence':'3','values':{'Premium':'wrong'}}],
            [{'form_type':'SCHEDULE_A','expected_sequence':'3','actual_sequence':'4','values':{'Premium':'wrong'}}],
        ]:
            with self.subTest(observations=observations):
                review.update_readback_observations=observations
                self.assertIsNone(self.service.literal_readback_value(review,{'form_type':'SCHEDULE_A','tag':'Premium'}))

    async def test_filing_get_derives_missing_literal_value_without_rewriting_receipt(self):
        from app.models import Filing
        from app.api.filings import get_filing
        repo=repositories.get_repository();filing=await repo.create_filing(Filing(file_name='created.pdf',content_type='application/pdf',file_size=1,s3_key='original'))
        review=FTWilliamsReview(filing_id=filing.id,ftw_seq_no='3',year='2025',status='UPDATE_SENT',
            update_verification_attempted=True,update_verification_success=True,
            update_results=[{'form_type':'SCHEDULE_A','tag':'Premium','status':'VERIFIED','sent_value':'577','returned_value':None,'returned_value_source':'NOT_RETURNED'}],
            update_readback_observations=[{'form_type':'SCHEDULE_A','expected_sequence':None,'actual_sequence':'3','values':{'Premium':'577'}}],
            update_receipt=FTWilliamsUpdateReceipt(receipt_id='original-receipt',action='SCHEDULE_A_CREATED',verified_at='2026-12-07T15:48:22',year='2025',ftw_seq_no='3'))
        await repo.upsert_ftwilliams_review(review)
        before=(await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')
        detail=await get_filing(filing.id)
        self.assertEqual(detail.ftw_review.update_results[0]['returned_value'],'577')
        self.assertEqual(detail.ftw_review.update_results[0]['returned_value_source'],'VENDOR_READBACK')
        self.assertEqual(detail.ftw_review.update_receipt,review.update_receipt)
        self.assertEqual((await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json'),before)

    async def test_projection_preserves_existing_values_and_ambiguous_or_unbound_evidence(self):
        review=FTWilliamsReview(filing_id='filing',ftw_seq_no='3',year='2025',update_verification_attempted=True,update_verification_success=True,
            update_results=[{'form_type':'SCHEDULE_A','tag':'Premium','status':'VERIFIED','returned_value':None}],
            update_readback_observations=[{'form_type':'SCHEDULE_A','expected_sequence':None,'actual_sequence':'3','values':{'Premium':'577'}}],
            update_receipt=FTWilliamsUpdateReceipt(receipt_id='original',action='SCHEDULE_A_CREATED',verified_at='2026-12-07T15:48:22',year='2025',ftw_seq_no='3'))
        for value in ['', '100']:
            case=review.model_copy(deep=True);case.update_results[0]['returned_value']=value
            self.assertEqual(self.service.with_literal_readback_results(case).update_results[0]['returned_value'],value)
        for changes in [
            {'year':'2026'}, {'ftw_seq_no':'2'}, {'update_verification_success':False}, {'update_receipt':None},
            {'update_readback_observations':review.update_readback_observations*2},
            {'update_receipt':review.update_receipt.model_copy(update={'ftw_seq_no':None})},
        ]:
            case=review.model_copy(deep=True,update=changes)
            self.assertIsNone(self.service.with_literal_readback_results(case).update_results[0]['returned_value'])
