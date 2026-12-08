"""Decision acknowledgement is independent of the external vendor's response time."""
import asyncio,json,unittest
from datetime import datetime,timedelta
from unittest.mock import AsyncMock,patch
from types import SimpleNamespace
from app.api.filings import update_field
from app.models import FieldEditRequest
import test_ftw_update_preservation_integration as integration
import os

class AsyncDecisionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):await integration.UpdatePreservationIntegrationTests.asyncSetUp(self)
    async def asyncTearDown(self):await integration.UpdatePreservationIntegrationTests.asyncTearDown(self)

    def request(self):
        return SimpleNamespace(headers={'prefer':'respond-async'},state=SimpleNamespace(user={'sub':'test-reviewer'}))

    async def test_keep_current_acknowledges_before_fresh_vendor_query_and_retries_same_request_once(self):
        await self.service.prepare_review(self.filing.id,send_queries=True)
        field=self.fields['form_5500_part_ii_14_active_participants_at_end']
        original=self.vendor.run_query;gate=asyncio.Event()
        async def delayed(payload):
            await gate.wait();return await original(payload)
        self.vendor.run_query=delayed
        payload=FieldEditRequest(proposed_value='100',decision='KEEP_CURRENT',request_id='same-request',expected_revision=0)
        response=await asyncio.wait_for(update_field(self.filing.id,field.id,payload,self.request()),.2)
        self.assertEqual(response.status_code,202)
        data=json.loads(response.body);self.assertEqual(data['state'],'QUEUED')
        again=await update_field(self.filing.id,field.id,payload,self.request())
        self.assertEqual(json.loads(again.body)['operation_id'],data['operation_id'])
        # Another service instance sees the durable request; the external boundary can finish later.
        from app.services.field_decisions import FieldDecisionService
        gate.set();worker=FieldDecisionService(self.repo)
        await worker.process_once()
        result=await worker.status(self.filing.id,data['operation_id'])
        self.assertEqual(result['state'],'SAVED',result)
        self.assertEqual(result['field'].value,'101')
        self.assertEqual(result['comparison'].decision,'KEEP_CURRENT')

    async def submit(self,field,payload):
        response=await update_field(self.filing.id,field.id,payload,self.request())
        return json.loads(response.body)

    async def test_simultaneous_retry_reserves_only_one_operation(self):
        field=self.fields['form_5500_part_ii_14_active_participants_at_end']
        payload=FieldEditRequest(proposed_value='105',request_id='concurrent-retry',expected_revision=0)
        a,b=await asyncio.gather(self.submit(field,payload),self.submit(field,payload))
        self.assertEqual(a['operation_id'],b['operation_id'])
        from app.services.field_decisions import FieldDecisionService
        worker=FieldDecisionService(self.repo);await worker.process_once()
        result=await worker.status(self.filing.id,a['operation_id'])
        self.assertEqual(result['state'],'SAVED');self.assertEqual(result['field'].proposed_value,'105')
        self.assertEqual(result['field'].decision_revision,1)

    async def test_stale_field_and_target_do_not_apply_a_queued_choice(self):
        await self.service.prepare_review(self.filing.id,send_queries=True)
        field=self.fields['form_5500_part_ii_14_active_participants_at_end']
        ack=await self.submit(field,FieldEditRequest(proposed_value='105',request_id='stale-target',expected_revision=0))
        review=await self.repo.get_ftwilliams_review(self.filing.id)
        await self.repo.upsert_ftwilliams_review(review.model_copy(update={'ftw_plan_id':'another-plan'}))
        from app.services.field_decisions import FieldDecisionService
        worker=FieldDecisionService(self.repo);await worker.process_once()
        result=await worker.status(self.filing.id,ack['operation_id'])
        self.assertEqual(result['state'],'FAILED')
        current=await worker.field(self.filing.id,field.id)
        self.assertEqual(current.proposed_value,'101');self.assertIsNone(current.pending_decision_id)
        self.assertEqual(self.vendor.sent,[])


    async def test_pending_decision_prevents_vendor_send(self):
        field=self.fields['form_5500_part_ii_14_active_participants_at_end']
        await self.submit(field,FieldEditRequest(proposed_value='105',request_id='pending-send',expected_revision=0))
        with self.assertRaisesRegex(ValueError,'still being verified'):
            await self.service.approve_and_update(self.filing.id,send_to_ftw=True)
        self.assertEqual(self.vendor.sent,[])


        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as conflict:
            await update_field(self.filing.id,field.id,FieldEditRequest(proposed_value='999'))
        self.assertEqual(conflict.exception.status_code,409)

    async def test_restart_after_field_write_finishes_same_decision_without_vendor_write(self):
        field=self.fields['form_5500_part_ii_14_active_participants_at_end']
        ack=await self.submit(field,FieldEditRequest(proposed_value='105',request_id='restart-after-write',expected_revision=0))
        from app.services.field_decisions import FieldDecisionService
        with patch.object(self.repo,'add_event',AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):await FieldDecisionService(self.repo).process_once()
        later=datetime.utcnow()+timedelta(minutes=3)
        class LaterClock:
            @staticmethod
            def utcnow():return later
        with patch('app.services.field_decisions.datetime',LaterClock):
            restarted=FieldDecisionService(self.repo);await restarted.process_once()
        result=await restarted.status(self.filing.id,ack['operation_id'])
        self.assertEqual(result['state'],'SAVED',result)
        self.assertEqual(result['field'].proposed_value,'105')
        self.assertEqual(result['field'].decision_revision,1)
        self.assertEqual(self.vendor.sent,[])

    async def test_lost_worker_lease_stops_verification_without_killing_the_consumer(self):
        await self.service.prepare_review(self.filing.id,send_queries=True)
        field=self.fields['form_5500_part_ii_14_active_participants_at_end']
        await self.submit(field,FieldEditRequest(proposed_value='100',decision='KEEP_CURRENT',request_id='lease-lost',expected_revision=0))
        entered=asyncio.Event();gate=asyncio.Event()
        async def delayed(payload):entered.set();await gate.wait()
        self.vendor.run_query=delayed
        from app.services.field_decisions import FieldDecisionService
        worker=FieldDecisionService(self.repo)
        with patch('app.services.field_decisions.HEARTBEAT_SECONDS',.001,create=True):
            task=asyncio.create_task(worker.process_once());await asyncio.wait_for(entered.wait(),1)
            await worker.leases.update(self.filing.id,{'owner':'replacement-worker'})
            self.assertTrue(await asyncio.wait_for(task,1))
        self.assertEqual(self.vendor.sent,[])
