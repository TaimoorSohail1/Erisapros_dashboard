"""Evaluation runs must not reach either FTW mutation transport."""
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import app.repositories as repositories
from app.models import Filing, FTWilliamsReview, FTWAutomationDecision, FTWAutomationStatus
from app.repositories import MemoryRepository, MongoRepository
from app.services.automation_validation import AutomationValidationService, ValidationWriteBlocked
from app.services.ftwilliams import FTWilliamsService
from app.services.ftwilliams_automation import FTWAutomationService
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.ftwilliams_local_agent_jobs import FTWLocalAgentService


class AutomationValidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = repositories._repository
        self.repo = MemoryRepository()
        repositories._repository = self.repo
        self.filing = await self.repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',
            file_size=1,s3_key='source',dashboard_client_name='Client',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'source.pdf','source_sha256':'a'*64}]))
        self.review = FTWilliamsReview(filing_id=self.filing.id,ftw_customer_id='100',ftw_plan_id='200',
            customer_id='external-client',plan_id='external-plan',year='2025')
        await self.repo.upsert_ftwilliams_review(self.review)
        self.service = AutomationValidationService(self.repo)

    async def asyncTearDown(self):
        repositories._repository = self.previous

    async def start(self):
        return await self.service.create_run('validation-test',[self.filing.id],created_by='admin')

    async def test_scope_is_frozen_and_create_is_idempotent(self):
        run = await self.start()
        self.assertEqual(run.filing_ids,[self.filing.id])
        self.assertTrue(run.suppress_writes)
        self.assertEqual((await self.start()).source_bindings,run.source_bindings)
        stored = await self.repo.get_filing(self.filing.id)
        self.assertEqual(stored.automation_validation_run_id,run.run_id)
        with self.assertRaises(ValueError):
            await self.service.create_run(run.run_id,['different'],created_by='admin')

    async def test_partial_reservation_remains_suppressed_and_retryable(self):
        with patch.object(self.repo, 'bind_validation_filing', new=AsyncMock(return_value=None)):
            with self.assertRaises(ValueError):
                await self.start()
        self.assertEqual((await self.repo.get_validation_run('validation-test')).state,'PREPARING')
        self.assertEqual(await self.repo.validation_hold_for_filing(self.filing.id),'validation-test')
        self.assertEqual((await self.start()).state,'ACTIVE')

    async def test_reservation_uses_post_lease_primary_preimage_for_compare_and_swap(self):
        acquire=self.repo.try_acquire_automation_lease
        async def mongo_lease(*args):
            result=await acquire(*args)
            self.repo.filings[args[0]].updated_at=datetime.utcnow()
            return result
        stale=self.filing.model_copy(deep=True)
        with patch.object(self.repo,'try_acquire_automation_lease',side_effect=mongo_lease), \
                patch.object(self.repo,'get_filing',new=AsyncMock(return_value=stale)):
            self.assertEqual((await self.start()).state,'ACTIVE')

    async def test_binding_ignores_counter_timestamp_changes_but_rejects_source_change(self):
        await self.repo.try_acquire_automation_lease(self.filing.id,'lease',3600)
        captured=await self.repo.get_validation_filing(self.filing.id)
        self.repo.filings[self.filing.id].updated_at=datetime.utcnow()
        self.assertIsNotNone(await self.repo.bind_validation_filing(captured,'run','lease'))
        self.repo.filings[self.filing.id].package_documents[0]['source_sha256']='c'*64
        self.assertIsNone(await self.repo.bind_validation_filing(captured,'run','lease'))

    async def test_mongo_guard_authorization_reads_always_use_primary(self):
        from pymongo.read_preferences import ReadPreference
        repo=MongoRepository.__new__(MongoRepository)
        repo.db=MagicMock()
        collection=repo.db.automation_validation_runs.with_options.return_value
        collection.find_one=AsyncMock(return_value={'run_id':'held'})
        self.assertEqual(await repo.validation_hold_for_filing(self.filing.id),'held')
        self.assertEqual(await repo.validation_hold_for_targets([]),'held')
        for call in repo.db.automation_validation_runs.with_options.call_args_list:
            self.assertEqual(call.kwargs['read_preference'],ReadPreference.PRIMARY)

    async def test_transport_blocks_selected_plan_without_a_context_callback(self):
        await self.start()
        client = FTWilliamsService()
        client._get_client = AsyncMock()
        xml = '<ftwLink><DataBatch><DOLScheduleA><TransactionType>R</TransactionType><FTWCustomerID>100</FTWCustomerID><FTWPlanID>200</FTWPlanID><Year>2025</Year></DOLScheduleA></DataBatch></ftwLink>'
        with self.assertRaises(ValidationWriteBlocked):
            await client._post_xml('https://vendor.invalid',xml)
        client._get_client.assert_not_awaited()

    async def test_query_and_other_target_continue(self):
        await self.start()
        from app.services.automation_validation import assert_xml_mutations_allowed
        for xml in [
            '<ftwLink><DOLScheduleA><TransactionType>Q</TransactionType><FTWCustomerID>100</FTWCustomerID><FTWPlanID>200</FTWPlanID><Year>2025</Year></DOLScheduleA></ftwLink>',
            '<ftwLink><DOLScheduleA><TransactionType>R</TransactionType><FTWCustomerID>100</FTWCustomerID><FTWPlanID>201</FTWPlanID><Year>2025</Year></DOLScheduleA></ftwLink>',
        ]:
            await assert_xml_mutations_allowed(xml,self.repo)

    async def test_guard_rechecked_after_connect_failure_before_retry(self):
        import httpx
        client=FTWilliamsService()
        transport=AsyncMock()
        async def fail_once(*args,**kwargs):
            await self.start()
            raise httpx.ConnectError('connection failed')
        transport.post.side_effect=fail_once
        client._get_client=AsyncMock(return_value=transport)
        xml='<ftwLink><DOLScheduleA><TransactionType>R</TransactionType><FTWCustomerID>100</FTWCustomerID><FTWPlanID>200</FTWPlanID><Year>2025</Year></DOLScheduleA></ftwLink>'
        with self.assertRaises(ValidationWriteBlocked):
            await client._post_xml('https://vendor.invalid',xml)
        self.assertEqual(transport.post.await_count,1)

    async def test_approval_is_denied_before_refresh_or_status_change(self):
        await self.start()
        service=FTWilliamsReviewService()
        service._approve_and_update_unlocked=AsyncMock()
        for send in [False,True]:
            with self.assertRaises(ValidationWriteBlocked):
                await service.approve_and_update(self.filing.id,send_to_ftw=send)
        service._approve_and_update_unlocked.assert_not_awaited()

    async def test_automation_evaluates_but_never_enqueues_or_sends(self):
        await self.start()
        review_service=AsyncMock()
        worker=FTWAutomationService(repo=self.repo,review_service=review_service,local_agent_service=AsyncMock())
        allowed=FTWAutomationDecision(status=FTWAutomationStatus.SAFE_TO_SEND,eligible=True,next_action='AUTO_SEND',policy_version='test')
        with patch.object(worker.policy,'evaluate',return_value=allowed):
            result=await worker.run(self.filing.id,review=self.review)
        self.assertEqual(result.status,FTWAutomationStatus.SAFE_TO_SEND)
        self.assertEqual(result.next_action,'VALIDATION_ONLY')
        review_service.approve_and_update.assert_not_awaited()
        worker.local_agent_service.enqueue_bring_forward.assert_not_awaited()

    async def test_source_change_keeps_guard_and_refuses_stale_evaluation(self):
        run=await self.start()
        changed=await self.repo.get_filing(self.filing.id)
        changed.package_documents[0]['source_sha256']='b'*64
        with self.assertRaises(ValueError):
            await self.service.evaluate(run.run_id,self.filing.id)
        self.assertEqual(await self.repo.validation_hold_for_filing(self.filing.id),run.run_id)

    async def test_local_agent_enqueue_and_dispatched_preflight_are_denied(self):
        await self.start()
        local=FTWLocalAgentService(repo=self.repo)
        with self.assertRaises(ValidationWriteBlocked):
            await local.enqueue_bring_forward(self.filing,self.review,run_id='normal',before_record_ids=[])
        job=type('Claim',(),{'filing_id':self.filing.id,'id':'queued'})()
        local._hold_preflight=AsyncMock(return_value=False)
        self.assertFalse(await local._authorize_fresh_bring_forward(job,self.review))
        self.assertEqual(local._hold_preflight.await_args.args[1],'VALIDATION_ONLY')

    async def test_completed_validation_does_not_release_its_send_hold(self):
        run=await self.start()
        await self.repo.update_validation_run(run.run_id,{'state':'COMPLETE'})
        from app.services.automation_validation import assert_filing_mutations_allowed
        with self.assertRaises(ValidationWriteBlocked):
            await assert_filing_mutations_allowed(self.filing.id,self.repo)

    async def test_missing_run_record_does_not_release_bound_filing(self):
        await self.start()
        self.repo.automation_validation_runs.clear()
        from app.services.automation_validation import assert_filing_mutations_allowed
        with self.assertRaises(ValidationWriteBlocked):
            await assert_filing_mutations_allowed(self.filing.id,self.repo)

    async def test_external_identifiers_and_unknown_mutation_target_are_held(self):
        await self.start()
        from app.services.automation_validation import assert_xml_mutations_allowed
        for body in [
            '<CustomerID>external-client</CustomerID><PlanID>external-plan</PlanID><Year>2025</Year>',
            '<PlanName>Unbound mutation</PlanName>',
        ]:
            with self.assertRaises(ValidationWriteBlocked):
                await assert_xml_mutations_allowed('<ftwLink><DOL5500Data><TransactionType>R</TransactionType>'+body+'</DOL5500Data></ftwLink>',self.repo)

    async def test_evaluation_does_not_modify_completed_receipt_or_protected_fields(self):
        run=await self.start()
        review_service=AsyncMock()
        review_service.prepare_review.return_value=self.review
        with patch('app.services.automation_validation.FTWilliamsReviewService',return_value=review_service):
            result=await self.service.evaluate(run.run_id,self.filing.id)
        self.assertTrue(result['writes_suppressed'])
        review_service.prepare_review.assert_awaited_once_with(self.filing.id,send_queries=False)
        self.assertEqual((await self.repo.get_validation_run(run.run_id)).results[self.filing.id]['filing_id'],self.filing.id)

    async def test_completed_filing_receipt_is_unchanged_during_validation(self):
        await self.start()
        stamp=datetime(2026,1,1)
        await self.repo.update_filing(self.filing.id,{'automation_status':FTWAutomationStatus.COMPLETED,
            'automation_completed_at':stamp,'verified_update_at':stamp,'verified_update_count':9,
            'verified_receipt_id':'receipt','verified_update_action':'UPDATE'})
        before=(await self.repo.get_filing(self.filing.id)).model_dump()
        worker=FTWAutomationService(repo=self.repo,review_service=AsyncMock(),local_agent_service=AsyncMock())
        await worker.run(self.filing.id,review=self.review)
        self.assertEqual((await self.repo.get_filing(self.filing.id)).model_dump(),before)
