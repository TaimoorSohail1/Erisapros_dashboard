"""A busy plan queues a send; the real writer verifies exactly one update."""
import json
import unittest
import asyncio
from datetime import datetime,timedelta
from types import SimpleNamespace
from unittest.mock import patch
from app.api.filings import send_approved_ftwilliams_update
from app.config import get_settings
from app.models import FTWilliamsSendUpdateRequest
from app.services.ftw_send_operations import FTWSendOperations
from app.services.ftw_attachment_count import AttachmentCountService
import test_global_broker_send_integration as integration


class QueuedFTWSendTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = integration.AutomaticBrokerSendTests.asyncSetUp
    asyncTearDown = integration.AutomaticBrokerSendTests.asyncTearDown

    async def test_busy_plan_is_queued_then_sent_once_without_changing_other_fields(self):
        payload = FTWilliamsSendUpdateRequest(request_id='queued-send-001', selected_field_ids=[], include_broker_updates=True)
        request = SimpleNamespace(headers={'prefer':'respond-async'},state=SimpleNamespace(user={'sub':'reviewer'}))
        key = AttachmentCountService.plan_key(self.review)
        await self.repo.try_acquire_ftw_plan_lease(key, 'existing-worker', 600)
        with patch.object(get_settings(), 'ftw_attachment_count_sync_enabled', True):
            response = await send_approved_ftwilliams_update(self.filing.id, payload, request)
            self.assertEqual(response.status_code, 202)
            ack = json.loads(response.body)
            duplicate = await send_approved_ftwilliams_update(self.filing.id, payload, request)
            self.assertEqual(json.loads(duplicate.body)['operation_id'], ack['operation_id'])
            worker = FTWSendOperations(self.repo, self.service)
            await worker.process_once()
            self.assertEqual((await worker.status(self.filing.id, ack['operation_id']))['state'], 'QUEUED')
            self.assertEqual(self.vendor.sent, [])
            await self.repo.release_ftw_plan_lease(key, 'existing-worker')
            await worker.process_once(ignore_backoff=True)
        result = await worker.status(self.filing.id, ack['operation_id'])
        self.assertEqual(result['state'], 'SUCCEEDED', result)
        self.assertTrue(result['ftw_review'].update_verification_success)
        self.assertEqual(self.vendor.brokers['2']['Broker'][0]['CommPdAmtXX'], '100')
        count = len(self.vendor.sent)
        await worker.process_once(ignore_backoff=True)
        self.assertEqual(len(self.vendor.sent), count)

    async def test_changed_source_is_not_sent_from_an_old_queued_request(self):
        worker=FTWSendOperations(self.repo,self.service)
        ack=await worker.submit(self.filing.id,FTWilliamsSendUpdateRequest(
            request_id='stale-queued-source',selected_field_ids=[],include_broker_updates=True))
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':[self.row.model_copy(update={'commission_total':'999'})]})
        await worker.process_once()
        self.assertEqual((await worker.status(self.filing.id,ack['operation_id']))['state'],'STALE')
        self.assertEqual(self.vendor.sent,[])

    async def test_worker_restart_after_vendor_save_verifies_before_resuming_without_duplicate_write(self):
        worker=FTWSendOperations(self.repo,self.service)
        ack=await worker.submit(self.filing.id,FTWilliamsSendUpdateRequest(
            request_id='lost-response-worker',selected_field_ids=[],include_broker_updates=True))
        original=self.vendor.send_xml
        async def saved_before_worker_stops(operation,xml):
            await original(operation,xml)
            raise asyncio.CancelledError()
        self.vendor.send_xml=saved_before_worker_stops
        with self.assertRaises(asyncio.CancelledError):
            await worker.process_once()
        await worker.jobs.update(ack['operation_id'],{'lease_until':datetime.utcnow()-timedelta(seconds=1)})
        self.vendor.send_xml=original
        count=len(self.vendor.sent)
        await worker.process_once(ignore_backoff=True)
        result=await worker.status(self.filing.id,ack['operation_id'])
        self.assertEqual(result['state'],'SUCCEEDED',result)
        self.assertEqual(len(self.vendor.sent),count)

    async def test_parallel_workers_claim_one_intent_once(self):
        worker=FTWSendOperations(self.repo,self.service)
        ack=await worker.submit(self.filing.id,FTWilliamsSendUpdateRequest(
            request_id='parallel-workers',selected_field_ids=[],include_broker_updates=True))
        await asyncio.gather(worker.process_once(),worker.process_once())
        self.assertEqual((await worker.status(self.filing.id,ack['operation_id']))['state'],'SUCCEEDED')
        self.assertEqual(sum(op=='update_schedule_a' for op,_ in self.vendor.sent),1)

    async def test_older_delayed_jobs_cannot_starve_ready_send(self):
        worker=FTWSendOperations(self.repo,self.service)
        for i in range(101):
            await worker.jobs.insert('delayed-'+str(i),{'state':'QUEUED','owner':None,'lease_until':None,
                'retry_at':datetime.utcnow()+timedelta(hours=1),'created_at':datetime.utcnow()-timedelta(days=1)})
        ack=await worker.submit(self.filing.id,FTWilliamsSendUpdateRequest(
            request_id='ready-after-delayed',selected_field_ids=[],include_broker_updates=True))
        await worker.process_once()
        self.assertEqual((await worker.status(self.filing.id,ack['operation_id']))['state'],'SUCCEEDED')

    async def test_unknown_write_without_confirmed_readback_never_replays(self):
        worker=FTWSendOperations(self.repo,self.service)
        ack=await worker.submit(self.filing.id,FTWilliamsSendUpdateRequest(
            request_id='unknown-not-replayed',selected_field_ids=[],include_broker_updates=True))
        original=self.vendor.send_xml
        async def saved_then_stopped(op,xml):
            await original(op,xml)
            raise asyncio.CancelledError()
        self.vendor.send_xml=saved_then_stopped
        with self.assertRaises(asyncio.CancelledError):await worker.process_once()
        await worker.jobs.update(ack['operation_id'],{'lease_until':datetime.utcnow()-timedelta(seconds=1)})
        count=len(self.vendor.sent)
        from unittest.mock import AsyncMock
        with patch.object(self.service,'_verify_update_readback',AsyncMock(return_value={'success':False})):
            await worker.process_once(ignore_backoff=True)
        self.assertEqual((await worker.status(self.filing.id,ack['operation_id']))['state'],'UNKNOWN')
        self.assertEqual(len(self.vendor.sent),count)

